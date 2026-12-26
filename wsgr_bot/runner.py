"""主循环：命令行（run.py）和图形界面（gui.py）共用。

    runner = Runner(cfg, schedule, dry_run=False, on_event=callback)
    runner.start()      # 后台线程运行
    runner.stop()       # 请求停止（当前点击序列结束后、或睡眠中立即停止）
    runner.run()        # 前台运行（阻塞），返回退出码

运行中控制（线程安全；都在两轮之间生效，不打断正在进行的点击序列）：
    runner.check_now()              # 不等倒计时，马上处理一轮
    runner.pause(3600) / resume()   # 暂停一段时间；pause() 不带参数表示直到手动恢复
    runner.update_config(cfg, schedule, dry_run=False)   # 换上新配置，不必先停止

on_event(kind, data) 在后台线程中调用，kind：
    "state"   {"state": "running"|"sleeping"|"waiting_window"|"blocked"|"paused"|"stopped"|"error",
               "message": str, "next_check": float|None (unix 时间；paused 时是自动恢复的时间)}
    "status"  {"expeditions": [{"chapter","name","fleet","state","remaining","due_at"}...], "at": float}
    "stats"   {"today": dict, "summary": str}
    "log"     {"level": "INFO"|"WARNING"|"ERROR", "message": str}

临时受阻（TransientBlock：窗口遮挡、游戏未运行、顶号断线、用户在其他界面…）不计入连续失败，
按阶梯退避；唤醒后只做只读探测（probe_screen），确认回到港口/出征/远征/准备页、
或者停在自己还没点完的结算页之后，才恢复正常处理。
"""
from __future__ import annotations

import logging
import os
import random
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import human, inputs
from .bot import DANGER_TEXT, IGNORED_TEXT, NORMAL_PAGES, ExpeditionBot, GameUse, SafetyStop, TransientBlock, UserBusy
from .notify import Notifier, validate_webhook_url
from .parse import PAGE_NAMES
from .retention import cleanup_logs, parse_retention_hours
from .schedule import Schedule
from .stats import DAILY_SUMMARY_FILENAME, StatsStore, format_daily_summary

log = logging.getLogger("wsgr")

EXIT_OK, EXIT_ERROR, EXIT_CONFIG, EXIT_SAFETY = 0, 1, 2, 3
CLEANUP_INTERVAL_SECONDS = 15 * 60
DEFAULT_TRANSIENT_BACKOFF = (180.0, 300.0, 600.0)
BOOL_CONFIG_KEYS = ("auto_start_on_launch", "auto_relaunch_game", "minimize_to_menubar", "menubar_countdown",
                    "background_clicks")
# 只读探测到这些页面说明已恢复，可以回到正常流程
RECOVERED_PAGES = (*NORMAL_PAGES, "own_settlement")
_PROBE_REASONS = {"unknown": "unknown_screen"}
_STILL_BLOCKED = {  # 只读探测没有给出说明时，告诉用户在等什么
    "disconnected": "账号还没有重新登录，登录后会自动继续。",
    "reconnecting": "游戏还在重新连接服务器，连上后会自动继续。一直连不上的话，请重新打开游戏。",
    "unknown": "游戏停在认不出的画面，回到港口或远征页后会自动继续。",
}
UNFINISHED_TEXT = "可能还有一次结算没点完，开始之前先到游戏里看一眼"
MIN_WAIT_SECONDS = 60.0  # 两轮之间至少隔这么久


def parse_backoff(value) -> tuple[float, ...]:
    """解析退避阶梯（秒）；无效时回退为默认 (180, 300, 600)。"""
    if value is None or isinstance(value, (str, bytes, bool)):
        return DEFAULT_TRANSIENT_BACKOFF
    try:
        steps = tuple(float(v) for v in value if not isinstance(v, bool))
    except (TypeError, ValueError):
        return DEFAULT_TRANSIENT_BACKOFF
    if not steps or any(not (s >= 0) or s == float("inf") for s in steps):
        return DEFAULT_TRANSIENT_BACKOFF
    return steps


def load_config(path: str | Path) -> dict:
    import json
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    return active_config(cfg)


def active_config(cfg: dict) -> dict:
    """返回只包含已启用远征（enabled 缺省为 True）的配置副本，并校验。"""
    out = dict(cfg)
    out["expeditions"] = [e for e in cfg.get("expeditions", []) if e.get("enabled", True)]
    validate_config(out)
    return out


def validate_config(cfg: dict) -> None:
    exps = cfg.get("expeditions")
    if not isinstance(exps, list) or not exps:
        raise ValueError("至少要配置一支远征（expeditions 为空）")
    fleets = set()
    for i, e in enumerate(exps):
        if not (isinstance(e.get("chapter"), str) and e["chapter"].startswith("第")):
            raise ValueError(f"第 {i + 1} 条远征的章节无效")
        if not (isinstance(e.get("name"), str) and e["name"].strip()):
            raise ValueError(f"第 {i + 1} 条远征缺少任务名")
        fleet = int(e.get("fleet", 0))
        if fleet not in (5, 6, 7, 8):
            raise ValueError(f"第 {i + 1} 条远征的舰队必须是 5～8")
        if fleet in fleets:
            raise ValueError(f"第 {fleet} 舰队被配置了两次")
        fleets.add(fleet)
    try:
        lo, hi = (float(minutes) for minutes in cfg.get("collect_delay_minutes", [2, 12]))
        valid = 0 <= lo <= hi < float("inf")
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("回港后延迟收取的分钟数应满足 0 ≤ 最小 ≤ 最大")
    for key, kind in (("retry_after_error_minutes", float), ("max_sleep_minutes", float),
                      ("max_consecutive_errors", int)):
        try:
            valid = key not in cfg or 0 <= kind(cfg[key]) < float("inf")
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            raise ValueError(f"{key} 必须是不小于 0 的数字")
    if "retention_hours" in cfg:
        parse_retention_hours(cfg["retention_hours"])
    notifications = cfg.get("notifications")
    if notifications is not None:
        if not isinstance(notifications, dict):
            raise ValueError("notifications 必须是字典")
        ok, why = validate_webhook_url(notifications.get("webhook_url"))
        if not ok:
            raise ValueError(f"通知 Webhook 地址无效：{why}")
    for key in BOOL_CONFIG_KEYS:
        if key in cfg and not isinstance(cfg[key], bool):
            raise ValueError(f"{key} 必须是 true 或 false")


class _EventLogHandler(logging.Handler):
    def __init__(self, emit_fn):
        super().__init__(logging.INFO)
        self.emit_fn = emit_fn

    def emit(self, record):
        try:
            self.emit_fn("log", {"level": record.levelname, "message": record.getMessage(),
                                 "time": record.created})
        except Exception:
            pass


class Runner:
    def __init__(self, cfg: dict, schedule: Schedule, *, dry_run: bool = False, once: bool = False,
                 on_event: Callable[[str, dict], None] | None = None,
                 notifier: Notifier | None = None,
                 stats_store: StatsStore | None = None,
                 game_use: GameUse | None = None):
        """给出 game_use（要靠图形界面）、设置里也没有关掉时，在后台点击。"""
        validate_config(cfg)
        self.game_use = game_use
        self.cfg = cfg
        self.schedule = schedule
        self.dry_run = dry_run
        self.once = once
        self.on_event = on_event or (lambda kind, data: None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.exit_code: int | None = None
        self.retention_hours = parse_retention_hours(cfg.get("retention_hours"))
        # 只有明确给出项目目录（run.py / gui.py 都会设置）时才清理，避免误清当前目录
        base_dir = cfg.get("_base_dir")
        self.base_dir: Path | None = Path(base_dir) if base_dir else None
        self._last_cleanup: float | None = None
        self._stuck: set[tuple] = set()  # 已经提醒过要用户处理的舰队
        self.notifier = notifier if notifier is not None else Notifier.from_config(cfg, logger=log)
        if stats_store is None and self.base_dir is not None:
            stats_store = StatsStore(
                self.base_dir / "logs" / "stats.json",
                summary_log_path=self.base_dir / "logs" / DAILY_SUMMARY_FILENAME,
            )
        self.stats_store = stats_store
        self.backoff = parse_backoff(cfg.get("transient_backoff_seconds"))
        self._backoff_idx = 0
        self._control = threading.Lock()  # 保护下面三项：界面线程写，运行线程读
        self._pause_until: float | None = None  # unix 时间；inf 表示直到手动恢复
        self._check_requested = False
        self._check_postponed = False  # 要求立即检查时正在执行录好的操作，等它让出来再查；只有运行线程用
        self._pending_config: tuple[dict, Schedule, bool] | None = None
        self._last_state: dict = {"state": "running", "message": "", "next_check": None}
        self._awake: subprocess.Popen | None = None
        self.bot = self._make_bot()

    def _make_bot(self) -> ExpeditionBot:
        bot = ExpeditionBot(self.cfg, dry_run=self.dry_run, can_act=self._can_act,
                            stats_store=self.stats_store, on_stats=self._on_stats, game_use=self.game_use)
        if self.once:
            # 「只检查一次」是用户主动发起的，不需要等用户空闲
            bot.idle_needed = 0
        return bot

    # ----- 控制 -----
    def _can_act(self) -> bool:
        return not self._stop.is_set() and self.schedule.is_active(datetime.now())

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self.run, name="wsgr-runner", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    @property
    def background(self) -> bool:
        """现在是不是在后台点击。"""
        return self.bot.ctl.background

    @property
    def paused(self) -> bool:
        with self._control:
            return self._pause_until is not None

    def pause(self, seconds: float | None = None):
        """暂停；正在处理的一轮会先做完。seconds 为 None 表示直到 resume()。"""
        with self._control:
            self._pause_until = float("inf") if seconds is None else time.time() + max(0.0, seconds)
            self._check_requested = False

    def resume(self):
        with self._control:
            self._pause_until = None

    def check_now(self) -> bool:
        """马上处理一轮（用户主动发起，不等空闲）。暂停中、正在停止或不在运行时段时返回 False。"""
        if self._stop.is_set() or not self.schedule.is_active(datetime.now()):
            return False
        with self._control:
            if self._pause_until is not None:
                return False
            self._check_requested = True
        return True

    def update_config(self, cfg: dict, schedule: Schedule, *, dry_run: bool | None = None):
        """校验后排队，在两轮之间换上新配置；配置无效时抛 ValueError，不影响当前运行。"""
        validate_config(cfg)
        self.retention_hours = parse_retention_hours(cfg.get("retention_hours"))  # 暂停时也在清理，不能等到恢复
        with self._control:
            self._pending_config = (cfg, schedule, self.dry_run if dry_run is None else dry_run)

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def join(self, timeout: float | None = None):
        if self._thread:
            self._thread.join(timeout)

    # ----- 内部 -----
    def _emit(self, kind: str, data: dict):
        try:
            self.on_event(kind, data)
        except Exception:
            log.debug("on_event 回调出错", exc_info=True)

    def _emit_status(self):
        self._emit("status", {"expeditions": self.bot.status, "at": time.time()})

    def _state(self, state: str, message: str = "", next_check: float | None = None):
        self._last_state = {"state": state, "message": message, "next_check": next_check}
        self._emit("state", dict(self._last_state))

    def _take_check_request(self) -> bool:
        with self._control:
            requested, self._check_requested = self._check_requested, False
        return requested

    def _apply_pending_config(self) -> str | None:
        """换上排队的配置。返回 None=没有更新 / "kept"=远征没变 / "changed"=远征变了，需要重新检查。"""
        with self._control:
            pending, self._pending_config = self._pending_config, None
        if pending is None:
            return None
        old_cfg, old_bot, old_dry_run = self.cfg, self.bot, self.dry_run
        self.cfg, self.schedule, self.dry_run = pending
        self.backoff = parse_backoff(self.cfg.get("transient_backoff_seconds"))
        if self.cfg.get("notifications") != old_cfg.get("notifications"):
            self.notifier = Notifier.from_config(self.cfg, logger=log)
        self.bot = self._make_bot()
        self.bot.ctl._last_relaunch = old_bot.ctl._last_relaunch  # 改设置不重置拉起游戏的冷却
        self.bot.take_over(old_bot)
        self._drop_settlement(old_bot)
        self._sync_awake()
        self._emit_status()
        log.info("新设置已生效：%s%s", self.schedule.describe(), "（演练模式）" if self.dry_run else "")
        unchanged = old_dry_run == self.dry_run and old_bot.exps == self.bot.exps
        return "kept" if unchanged else "changed"

    def _hold_while_paused(self) -> bool:
        """暂停期间停在这里；返回是否真的停过。恢复后重新显示暂停前的状态。"""
        shown: float | None = None
        wanted = inputs.hands.wanted.is_set()
        while not self._stop.is_set():
            now = time.time()
            with self._control:
                if self._pause_until is not None and self._pause_until <= now:
                    self._pause_until = None
                until = self._pause_until
            if until is None:
                break
            if until != shown:
                shown = until
                inputs.hands.wanted.clear()
                self._check_postponed = False
                forever = until == float("inf")
                log.info("已暂停，%s", "等待手动恢复" if forever else
                         f"{datetime.fromtimestamp(until):%m-%d %H:%M} 自动恢复")
                self._emit("state", {"state": "paused", "message": "", "next_check": None if forever else until})
            self._maybe_cleanup()
            self._stop.wait(min(until - now, 1.0))
        if shown is None:
            return False
        if not self._stop.is_set():
            log.info("已恢复运行")
            if wanted:
                inputs.hands.wanted.set()
            self._emit("state", dict(self._last_state))
        return True

    def _on_stats(self, snap: dict, summary: str | None = None):
        if summary is None:
            summary = format_daily_summary(snap)
        self._emit("stats", {"today": snap, "summary": summary})

    def _notify(self, title: str, message: str, **kwargs):
        if self.notifier is None:
            return
        try:
            self.notifier.notify(title, message, **kwargs)
        except Exception:
            log.debug("发送通知失败", exc_info=True)

    def _notify_stuck(self):
        """有舰队派不出去、收不了，要用户处理时提醒；同一支舰队恢复之前只提醒一次。"""
        problems = {"stuck": "派不出去", "uncollected": "的远征收不了"}
        stuck = {(s["fleet"], s["name"], s["state"]): s for s in self.bot.status if s["state"] in problems}
        for key, status in stuck.items():
            if key not in self._stuck:
                self._notify(f"第 {status['fleet']} 舰队{problems[status['state']]}",
                             f"{status['reason']}（任务：{status['name']}）", level="warning")
        self._stuck = set(stuck)

    def _block_over(self):
        """真的恢复了，或者换了一种受阻：等待间隔重新从最短的开始，通知也重新算。"""
        self._backoff_idx = 0
        if self.notifier is not None:
            try:
                self.notifier.clear_dedup("block:")
            except Exception:
                log.debug("清除通知去重记录失败", exc_info=True)

    def _wait_blocked(self, reason: str, message: str) -> bool:
        """临时受阻：去重通知 + 阶梯退避睡眠。被 stop() 打断返回 False。"""
        self._notify("远征助手等待恢复", message, level="warning", dedup_key=f"block:{reason}")
        wait = self.backoff[min(self._backoff_idx, len(self.backoff) - 1)]
        self._backoff_idx += 1
        log.info("%.0f 秒后再看有没有恢复（只看，不点击）", wait)
        self._state("blocked", message, time.time() + wait)
        return self._sleep(wait)

    def _probe(self) -> tuple[str, object, str]:
        try:
            status, screen, detail = self.bot.probe_screen()
        except Exception as exc:
            return "error", None, str(exc)
        return status, screen, detail or ""

    def _maybe_cleanup(self, force: bool = False):
        """按保留期清理旧截图/日志；最多每 CLEANUP_INTERVAL_SECONDS 秒一次。"""
        if self.base_dir is None:
            return
        mono = time.monotonic()
        if not force and self._last_cleanup is not None \
                and mono - self._last_cleanup < CLEANUP_INTERVAL_SECONDS:
            return
        self._last_cleanup = mono
        try:
            stats = cleanup_logs(self.base_dir, self.retention_hours)
        except Exception:
            log.debug("清理旧日志/截图失败", exc_info=True)
            return
        if stats.get("errors"):
            log.debug("清理旧日志/截图时出错：%s", stats["errors"])

    def _sleep(self, seconds: float, respect_window: bool = True) -> bool:
        """可被 stop() 打断的睡眠，被打断返回 False。暂停、立即检查、换配置，以及执行录好的操作时让出来，也在这里响应。"""
        target = time.time() + max(0.0, seconds)
        deadline = self._clip_to_window(target) if respect_window else target
        while not self._stop.is_set():
            self._maybe_cleanup()  # 长睡期间也按间隔清理
            if self._hold_while_paused():
                continue
            applied = self._apply_pending_config()
            if applied is not None:
                if applied == "changed" or not respect_window:
                    return True
                deadline = self._clip_to_window(target)
            with self._control:
                if self._check_requested:
                    return True
            hands = inputs.hands
            if hands.wanted.is_set() and hands.offered.is_set() and not hands.locked():
                return True
            left = deadline - time.time()
            if left <= 0:
                return True
            self._stop.wait(min(left, 1.0))
        return False

    def _clip_to_window(self, deadline: float) -> float:
        """睡眠不跨过当前运行时段的结束时间；已经不在时段里时马上醒来。"""
        left = self.schedule.seconds_until_inactive(datetime.now())
        return deadline if left is None else min(deadline, time.time() + left + 1)

    def _shown_check_time(self, wanted: float) -> float:
        """时段会先结束时，真正的下一次检查要等下一个时段开始。"""
        left = self.schedule.seconds_until_inactive(datetime.now())
        if left is None or wanted <= time.time() + left:
            return wanted
        start = self.schedule.next_start(datetime.fromtimestamp(time.time() + left + 1))
        return wanted if start is None else start.timestamp()

    @staticmethod
    def _drop_settlement(bot: ExpeditionBot):
        """不再接着点这次结算。看到过结算页就说明奖励领到了，照样记账。"""
        settlement, bot.settlement = bot.settlement, None
        if settlement is not None and settlement.opened:
            bot._record_collect(settlement.summary, settlement.event_id)

    def _run_round(self, forced: bool) -> int | None:
        """处理一轮；用户主动要求立即检查时不等空闲。

        正在录制或执行录好的操作时让开，过几分钟再来。重复执行的，做完一次会让出来，那时马上去收：
        游戏本来就正在后台点着，后台收取也就不用先等用户停手；收到一半用户来操作游戏，照样让开。
        """
        bot, hands = self.bot, inputs.hands
        offered = hands.offered.is_set()
        if not hands.acquire(blocking=False):
            hands.wanted.set()
            self._check_postponed = self._check_postponed or forced
            raise UserBusy("正在执行录好的操作，做完这一次就去收远征。" if hands.lends and not self.once else
                           "正在录制或执行录好的操作，先不收远征。")
        idle_needed, background = bot.idle_needed, bot.ctl.background
        if forced or (offered and self._check_postponed):
            bot.idle_needed = 0
        self._check_postponed = False
        bot.lent = offered and background
        try:
            return bot.run_once()
        except Exception:
            if any(status["state"] for status in bot.status):  # 中断之前可能已经处理过几支舰队
                self._emit_status()
            raise
        finally:
            bot.idle_needed, bot.lent = idle_needed, False
            hands.finish_round()
            if background and not bot.ctl.background:
                self._notify("远征助手改回前台点击", IGNORED_TEXT, level="warning",
                             dedup_key="ignored", cooldown_sec=86400)  # 每过一小时会再试，不用每次都说

    def _next_wait(self, remaining: int | None) -> float:
        lo, hi = (float(v) * 60 for v in self.cfg.get("collect_delay_minutes", [2, 12]))
        max_sleep = float(self.cfg.get("max_sleep_minutes", 30)) * 60
        if remaining is None:
            return max_sleep * random.uniform(0.7, 1.0)
        if self.bot.unresolved:  # 有没认出来的，和回港时间无关，过几分钟再看
            return remaining + random.uniform(60, 150)
        # 回港时刻 + 随机延迟，不卡着时间点收取
        return max(MIN_WAIT_SECONDS, remaining + human.return_delay(lo, hi))

    def _once_failed(self, error: Exception) -> int:
        """「只检查一次」没做完。之后不会自己再试，去掉「等待……后自动恢复」「稍后再试」这样的话。"""
        fact = re.split("，(?:等待|稍后)|。请到游戏里", str(error))[0].rstrip("。")
        todo = UNFINISHED_TEXT if self.bot.settlement is not None else "这次没有检查完，处理好后可以再点「只检查一次」"
        self._state("error", f"{fact}。{todo}")
        return EXIT_ERROR

    def run(self) -> int:
        handler = _EventLogHandler(self._emit)
        log.addHandler(handler)
        try:
            self.exit_code = self._loop_with_awake()
        except Exception as e:  # 兜底：后台不能悄悄结束
            log.exception("值守意外中断：%s", e)
            self._notify("远征助手已停止", f"值守意外中断：{e}", level="error")
            self._state("error", f"值守意外中断：{e}")
            self.exit_code = EXIT_ERROR
        finally:
            log.removeHandler(handler)
            inputs.hands.wanted.clear()
            self._check_postponed = False
        return self.exit_code

    def _loop_with_awake(self) -> int:
        try:
            self._sync_awake()
            return self._loop()
        finally:
            self._drop_settlement(self.bot)
            self._sync_awake(running=False)

    def _sync_awake(self, running: bool = True):
        """按当前配置开关防休眠；演练和单次检查不需要。换配置后也要重新核对。"""
        wanted = running and self.cfg.get("keep_awake", True) and not self.once and not self.dry_run
        if wanted and self._awake is None:
            self._awake = subprocess.Popen(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])
        elif not wanted and self._awake is not None:
            self._awake.terminate()
            self._awake = None

    def _loop(self) -> int:
        lo, hi = self.cfg.get("collect_delay_minutes", [2, 12])
        log.info("启动：%s%s；回港后随机延迟 %s～%s 分钟再收取", self.schedule.describe(),
                 "（演练模式）" if self.dry_run else "", lo, hi)
        self._maybe_cleanup(force=True)
        if self.stats_store is not None:
            try:
                self.stats_store.sync_summary_log()
                snap = self.stats_store.today()
                self._on_stats(snap, format_daily_summary(snap))
            except Exception:
                log.debug("读取今日统计失败", exc_info=True)
        errors = 0
        blocked = False
        blocked_by: str | None = None  # 上次受阻的原因；有一轮真正做完才清掉
        self._backoff_idx = 0
        while not self._stop.is_set():
            self._maybe_cleanup()
            inputs.hands.wanted.clear()
            forced = self._take_check_request()
            now = datetime.now()
            if not self.schedule.is_active(now):
                if self.once:
                    log.info("不在运行时段。")
                    self._state("stopped", "现在不在运行时段，没有检查")
                    return EXIT_OK
                nxt = self.schedule.next_start(now)
                start = (nxt.timestamp() if nxt else time.time() + 600) + random.uniform(30, 300)
                log.info("不在运行时段，约 %s 开始", datetime.fromtimestamp(start).strftime("%m-%d %H:%M"))
                self._state("waiting_window", "等待运行时段", start)
                if not self._sleep(start - time.time(), respect_window=False):
                    break
                continue
            if blocked and not inputs.hands.locked():  # 正在录制或执行时，画面是用户自己点出来的，不能拿来判断
                if forced:
                    self._backoff_idx = 0  # 用户刚处理过，重新从较短的间隔开始等
                # 受阻恢复期：只读探测，绝不激活窗口、取消最小化或点击
                status, _screen, detail = self._probe()
                if self._stop.is_set():
                    break
                if self.paused:  # 就在看画面的这一两秒里点了「暂停」
                    self._sleep(0)
                    continue
                if status == "danger":
                    log.error("⛔ 安全停止：%s", DANGER_TEXT)
                    self._notify("远征助手安全停止", DANGER_TEXT, level="error")
                    self._state("error", f"安全停止：{DANGER_TEXT}")
                    return EXIT_SAFETY
                if status in RECOVERED_PAGES:
                    log.info("✅ 已从临时受阻中恢复（当前画面：%s），继续处理远征", PAGE_NAMES[status])
                    blocked = False  # 按钮还被盖着时只读探测看不出来，等真正做完一轮再当作恢复
                elif status == "window_missing" and (forced or self.bot.user_away()):
                    log.info("看不到游戏窗口，试着还原窗口后继续处理远征")
                    blocked = False
                else:
                    if status == "game_not_running":
                        self.bot.maybe_relaunch_game()
                    reason = _PROBE_REASONS.get(status, status)
                    message = detail or _STILL_BLOCKED.get(status, "游戏还没有恢复，过一会儿再看。")
                    log.info("还没有恢复：%s", message)
                    if not self._wait_blocked(reason, message):
                        break
                    continue
            self._state("running", "正在处理远征")
            try:
                remaining = self._run_round(forced)
                errors = 0
                if blocked_by is not None:
                    blocked_by = None
                    self._block_over()
                self._emit_status()
                self._notify_stuck()
            except TransientBlock as e:
                log.warning("临时受阻：%s", e)
                if self._stop.is_set():
                    break
                if self.once:
                    return self._once_failed(e)
                blocked = True
                if blocked_by not in (None, e.reason):
                    self._block_over()
                blocked_by = e.reason
                if not self._wait_blocked(e.reason, str(e)):
                    break
                continue
            except UserBusy as e:
                log.info("推迟：%s", e)
                if self._stop.is_set():
                    break
                if self.once:
                    return self._once_failed(e)
                wait = random.uniform(90, 300)
                self._state("sleeping", f"推迟：{e}", time.time() + wait)
                if not self._sleep(wait):
                    break
                continue
            except SafetyStop as e:
                log.error("⛔ 安全停止：%s", e)
                self._notify("远征助手安全停止", str(e), level="error")
                self._state("error", f"安全停止：{e}")
                return EXIT_SAFETY
            except Exception as e:
                errors += 1
                log.error("本轮失败（连续第 %d 次）：%s", errors, e)
                if self.once:
                    return self._once_failed(e)
                if errors >= int(self.cfg.get("max_consecutive_errors", 5)):
                    log.error("连续失败 %d 次，已停止。请查看 logs/ 里的日志和截图。", errors)
                    self._notify("远征助手已停止",
                                 f"连续失败 {errors} 次，已停止：{e}", level="error")
                    self._state("error", f"连续失败 {errors} 次：{e}")
                    return EXIT_ERROR
                wait = float(self.cfg.get("retry_after_error_minutes", 5)) * 60 * random.uniform(0.8, 1.5)
                self._state("sleeping", f"失败后重试：{e}", time.time() + wait)
                if not self._sleep(wait):
                    break
                continue
            if self.once:
                self._state("stopped", "已完成一轮")
                return EXIT_OK
            wait = self._next_wait(remaining)
            nxt = self._shown_check_time(time.time() + wait)
            log.info("下次检查：%s", datetime.fromtimestamp(nxt).strftime("%m-%d %H:%M:%S"))
            self._state("sleeping", "等待舰队回港", nxt)
            if not self._sleep(wait):
                break
        # 用户可能已经自己点完了：看到正常画面就不再提醒
        unfinished = (self.bot.settlement is not None or self.bot.confirmed) and self._probe()[0] not in NORMAL_PAGES
        if unfinished:
            log.warning("%s。", UNFINISHED_TEXT)
        log.info("已停止。")
        self._state("stopped", UNFINISHED_TEXT if unfinished else "已停止")
        return EXIT_OK
