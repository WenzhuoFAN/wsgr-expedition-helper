"""远征自动收取 / 再派遣主流程（按 2026 年 12 月的游戏界面编写）。

  实测流程：
  港口「出征」→ 顶部「远征」标签 → 左侧点「第N章」（选中章节自动滚到中间，跨章时逐级滚动）
  行状态 idle：  需耗时 + 「派遣舰队」
         running：远征中… + 倒计时 + 「远征取消」（绝不点击）
         done：   已完成 + 00:00:00 + 黄色「收获奖励」按钮
  收取：「收获奖励」→「远征完成」结算页（核对第X舰队）→ 点右下角「点击继续...」
        →「继续远征」弹窗（「是否使用该编队继续远征」），仅当舰队与配置一致且复核弹窗正文及唯一「确认」后点击「确认」直接续派。
  派遣：「派遣舰队」→「远征准备」页 → 点「N队」标签（选中后变蓝）→「开始远征」
        「自动补给」默认勾选，无补给弹窗。

安全原则：
  * 只点白名单按钮（章节、远征标签、出征、派遣舰队、N队、开始远征、返回箭头、完成类按钮）。
  * 含「取消/返航/购买/钻石…」的按钮一律不点；出现危险对话框立即停止。
  * 每次点击前用最新截图重新核对按钮仍在原位、文字未变。
  * 后台点击（默认）：不动光标、不切窗口，用户正在操作游戏时才让开；关掉后把游戏切到最前面点，用户在用电脑时就让开。
  * 运行时段结束后不再点击。
"""
from __future__ import annotations

import logging
import math
import random
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
import Quartz

from . import human, inputs, permissions
from .inputs import ClickCancelled
from .ocr import TextBox, recognize
from .parse import (
    DEFAULT_DONE_WORDS,
    PAGE_NAMES,
    Row,
    Screen,
    chapter_number,
    classify,
    find,
    find_continue_confirm,
    find_result_continue,
    find_result_continue_candidates,
    is_danger,
    norm,
    parse_result_fleet,
    parse_result_fleets,
    parse_result_summary,
    parse_rows,
    parse_timer,
    resolve_result_summary,
    row_panel,
)
from .retention import DEFAULT_RETENTION_HOURS, parse_retention_hours, prune_shots
from .stats import format_daily_summary
from .window import CaptureError, capture, find_game_window, on_screen, verify_target

log = logging.getLogger("wsgr")
DEFAULT_BUNDLE_ID = "com.moefantasy.zhanjianshaonv"
SHOT_PRUNE_INTERVAL = 60.0  # 秒
RELAUNCH_COOLDOWN_SECONDS = 300.0
HANDS_OFF_SECONDS = 5.0  # 鼠标键盘静止这么久，才算用户停手
IDLE_CLOCK_LAG_SECONDS = 0.6  # 实测：系统的空闲时间每半秒才更新一次，刚动的那一下要过一会儿才看得到
PRESENT_SECONDS = 60.0  # 这么久以内动过，就算用户还在电脑前
NEEDS_USER_RETRY_SECONDS = 1800  # 有舰队派不出去、收不了，要用户处理时，隔这么久再试
COVERED_RETRY_SECONDS = 600  # 只是这支舰队的按钮被别的窗口挡住，隔这么久再试
NO_TIMER_RETRY_SECONDS = 1200  # 看得出在远征、但倒计时一直读不出来，隔这么久再看
SETTLEMENT_PATIENCE_SECONDS = 20.0  # 一轮里最多这样等多久；还不行就留到下一轮，退出时也不会等太久
ANSWER_LOOKS = 10  # 点了「确认」「开始远征」之后最多看几次结果，每次隔 1.5 秒；网络慢时要等一会儿
CHAPTER_LOOKS = 4  # 点了章节之后最多看几次列表有没有切过去
CHAPTER_TEXT_WIDTH = 0.055  # 实测：「第X章」这几个字占整图宽度的多少（远近不同，0.049～0.065）
ZOOMED_WIDTH = 3150.0  # 认港口的右下角、舰船大破的标记时，放大到相当于整图这么宽
ROW_ZOOM = 2.0  # 整图认不出一行的状态时，把这一行右侧放大这么多倍再认
SECOND_LOOK_SECONDS = 0.8  # 偶尔有一帧认不出或认错（画面正在切换、漏字），隔这么久再看一眼才下结论
RECONNECT_LOOKS = 8  # 游戏正在重新连接时最多再看几次，每次隔 1.5 秒；多半几秒就连上了
ANSWERED_CELLS = 50  # 实测：同一个画面缩小后只差 0～15 格（共 6912 格），换个章节就差 115 格以上
IGNORED_ROUNDS = 2  # 连着这么多轮，后台点的每一下都没反应，就改回把游戏切到最前面再点
BACKGROUND_RETRY_SECONDS = 3600.0  # 改回去这么久之后，再试一轮后台点击：没反应也可能只是有弹窗挡着
NORMAL_PAGES = ("home", "sortie", "expedition", "prepare")
# 界面、通知和日志里会原样显示
DANGER_TEXT = "画面上有返航、购买一类的危险对话框，软件不会替你点，请到游戏里手动关闭。"
DISCONNECTED_TEXT = "游戏提示账号已在其他设备登录或连接断开，等待重新登录后自动恢复。"
RECONNECTING_TEXT = "游戏断线了，正在重新连接服务器，等待连上后自动恢复。一直连不上的话，请重新打开游戏。"
IGNORED_TEXT = "后台点击没有反应，先改回把游戏切到最前面再点，你在用电脑时会等你停手。过一小时会再试后台点击。"
LEFTOVER_TEXT = "游戏停在远征结算或「继续远征」画面，软件不会替你点。"
_ROW_STATE_LABELS = {"running": "远征中", "done": "已回港，等待收取", "idle": "空闲，等待派遣", "unknown": "未识别"}
_OUTCOME_LABELS = {
    "great_success": "大成功",
    "success": "成功",
    "fail": "失败",
    "unknown": "完成",
}


class BotError(RuntimeError):
    """可恢复的错误：下一轮重试。"""


class NeedsUser(BotError):
    """只有这支舰队要用户处理：先搁置它，隔一阵再试；不影响其他舰队。"""
    state = action = ""  # 写进这支舰队的状态；日志里怎么说

    def __init__(self, message: str, retry: int = NEEDS_USER_RETRY_SECONDS):
        super().__init__(message)
        self.retry = retry


class CannotDispatch(NeedsUser):
    state, action = "stuck", "派不出"


class CannotCollect(NeedsUser):
    state, action = "uncollected", "收不了"


class SafetyStop(RuntimeError):
    """遇到危险或无法理解的状态：停止运行，等待人工处理。"""


class PageChanged(SafetyStop):
    """结算途中，点击前核对时发现画面变了，点击没有发出。先重新看画面，一直不对才停下来。"""


class TransientBlock(RuntimeError):
    """临时受阻（窗口被遮挡、游戏未运行、顶号断线、用户在其他界面等）：只读等待恢复，不计入连续失败。

    reason：occluded / unknown_screen / disconnected / reconnecting / game_not_running / window_missing / off_screen / wrong_fleet
    """

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


def _unknown_screen(text: str) -> TransientBlock:
    """画面认不出来，但没有危险：只看不点，等回到正常画面再继续。"""
    return TransientBlock("unknown_screen", f"{text}请到游戏里看一眼，回到正常画面后会自动继续。")


def _is_occluded_error(exc: BaseException) -> bool:
    return isinstance(exc, CaptureError) and "遮挡" in str(exc)


@contextmanager
def _only_this_fleet(error: type[NeedsUser]):
    """要点的按钮被别的窗口挡住，点击没有发出：只搁置这支舰队，其他舰队照常处理。"""
    try:
        yield
    except TransientBlock as exc:
        if exc.reason != "occluded":
            raise
        raise error(str(exc), COVERED_RETRY_SECONDS) from exc


def _without_red_dot(box, width: float):
    """有舰队回港的章节左边有红点，认出来的文字框把它也包了进去。点在红点和字之间的空白处，游戏不响应：只留文字那一段。"""
    text_width = min(box.w, CHAPTER_TEXT_WIDTH * width)
    if norm(box.text).startswith("第") or text_width == box.w:
        return box
    return TextBox(box.text, box.conf, box.x + (box.w - text_width) / 2, box.y, text_width, box.h)


def read_screen(img) -> tuple[list[TextBox], Screen]:
    """认一张截图。整图认不出是什么画面时，把右下角放大再认一次，只用来认出港口：

    普通（非 Retina）屏幕上字小，港口的「出征」「船坞」又叠在插画上，整图常常漏读其中一个。
    """
    boxes = recognize(img)
    h, w = img.shape[:2]
    screen = classify(boxes, float(w))
    if screen.page != "unknown":
        return boxes, screen
    x0, y0, zoom = w // 2, int(h * 0.8), max(1.0, ZOOMED_WIDTH / w)
    corner = cv2.resize(img[y0:h, x0:w], (0, 0), fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    again = [b for b in boxes if b.x < x0 or b.y < y0] + [
        TextBox(b.text, b.conf, x0 + b.x / zoom, y0 + b.y / zoom, b.w / zoom, b.h / zoom) for b in recognize(corner)]
    home = classify(again, float(w))
    return (again, home) if home.page == "home" else (boxes, screen)


class UserBusy(RuntimeError):
    """用户正在使用电脑（后台点击时：正在操作游戏）：本轮推迟。"""


@dataclass
class Expedition:
    chapter: str
    name: str
    fleet: int


@dataclass
class Settlement:
    """点开「收获奖励」后还没走完的一次收取。"""
    exp: Expedition
    event_id: str  # 统计按它去重，重试不会重复入账
    summary: dict | None = None
    seen_fleet: int | None = None
    opened: bool = False  # 看到过结算页或续派弹窗，奖励确实领到了


def user_idle_seconds() -> float:
    return float(Quartz.CGEventSourceSecondsSinceLastEventType(
        Quartz.kCGEventSourceStateHIDSystemState, Quartz.kCGAnyInputEventType))


class GameUse:
    """用户有没有在操作游戏。后台值守时，只要他不碰游戏，用电脑做别的事都不用让开。

    游戏在最前面时动了鼠标键盘就算；刚切进、切出也算，免得他只离开一会儿，画面就被点走了。
    切换应用的通知要靠图形界面的主线程来收，所以命令行里没有后台点击。
    """

    def __init__(self, bundle_id: str):
        self.bundle_id = bundle_id
        self.ours = False  # 现在是本程序在切换窗口，不算用户的
        self._in_front = inputs.frontmost_bundle_id() == bundle_id
        self._switched = -math.inf
        self._observer = None

    def open(self):
        import AppKit
        self._observer = AppKit.NSWorkspace.sharedWorkspace().notificationCenter() \
            .addObserverForName_object_queue_usingBlock_(
                AppKit.NSWorkspaceDidActivateApplicationNotification, None, None,
                lambda note: self.activated(note.userInfo()[AppKit.NSWorkspaceApplicationKey].bundleIdentifier()))

    def close(self):
        import AppKit
        observer, self._observer = self._observer, None
        if observer is not None:
            AppKit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(observer)

    def activated(self, bundle_id: str | None):
        """有应用到了最前面。"""
        before, self._in_front = self._in_front, bundle_id == self.bundle_id
        if (before or self._in_front) and not self.ours:
            self._switched = time.monotonic()

    def forget(self):
        """用户自己点了「开始值守」：不用再等他离开游戏多久。"""
        self._switched = -math.inf

    def idle(self) -> float:
        """用户上次操作游戏是多少秒前。"""
        away = time.monotonic() - self._switched
        return min(away, user_idle_seconds()) if inputs.frontmost_bundle_id() == self.bundle_id else away


class Controller:
    def __init__(self, bundle_id: str, dry_run: bool, shots_dir: Path,
                 can_act: Callable[[], bool] = lambda: True,
                 retention_hours: float = DEFAULT_RETENTION_HOURS,
                 auto_relaunch_game: bool = False,
                 relaunch_cooldown: float = RELAUNCH_COOLDOWN_SECONDS,
                 clock: Callable[[], float] = time.monotonic,
                 game_use: GameUse | None = None):
        """给出 game_use 就在后台点击：不动光标，不把游戏切到最前面。"""
        self.bundle_id = bundle_id
        self.dry_run = dry_run
        self.auto_relaunch_game = bool(auto_relaunch_game)
        self.relaunch_cooldown = float(relaunch_cooldown)
        self._clock = clock
        self._last_relaunch: float | None = None
        self.shots_dir = shots_dir
        self.can_act = can_act
        self.retention_hours = retention_hours
        self._last_shot_prune: float | None = None
        self.win = None
        self.scale = 2.0
        self.img = None
        self.boxes: list = []
        self.screen: Screen | None = None
        # 点下「收获奖励」后为 True：要走完结算和续派，停在结算页的话，下次启动只能等用户自己点完
        self.sequence_active = False
        self.yield_to_user = True  # 用户在用电脑时先让开；设置为不等空闲，或用户要求立即检查时关掉
        self._round_began = time.monotonic()
        self._prev_pid: int | None = None
        self._prev_cursor = None
        self.game_use = game_use
        self.background = game_use is not None
        self.present_seconds = PRESENT_SECONDS  # 这么久没碰鼠标键盘，才当作人不在电脑前
        self._raised = False  # 后台点击时，这一轮为了还原窗口，把游戏切到过最前面
        self._asked: tuple | None = None  # 后台点的上一下：（当时的页面, 当时的画面）；有反应了就清掉
        self._answered: bool | None = None  # 这一轮在后台点的，有没有哪一下有反应；None 是还不知道
        self._ignored = 0  # 连着几轮一下反应都没有
        self._gave_up = 0.0  # 什么时候改回前台点击的

    # ----- 窗口 -----
    def _game_pid(self) -> int | None:
        import AppKit
        apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(self.bundle_id)
        return int(apps[0].processIdentifier()) if apps else None

    def maybe_relaunch_game(self) -> bool:
        """游戏进程不存在时按冷却间隔尝试用 open -b 拉起游戏（只拉起，绝不输入密码或验证码）。

        仅当开启 auto_relaunch_game、非演练、进程确实不存在且距上次尝试 >= 冷却时间时执行；
        无论成功失败都更新冷却时间戳，避免反复拉起。返回是否成功发出拉起命令。
        """
        if not self.auto_relaunch_game or self.dry_run:
            return False
        if self._game_pid() is not None:
            return False
        now = self._clock()
        if self._last_relaunch is not None and now - self._last_relaunch < self.relaunch_cooldown:
            return False
        self._last_relaunch = now
        try:
            # 在后台点击时，用户可能正在打字：打开了也不切到最前面
            r = subprocess.run(["/usr/bin/open", *(["-g"] if self.background else []), "-b", self.bundle_id],
                               capture_output=True, timeout=30)
        except Exception as exc:
            log.warning("尝试拉起游戏失败：%s", exc)
            return False
        ok = getattr(r, "returncode", 1) == 0
        if ok:
            log.info("游戏未运行，已尝试拉起游戏（%s）", self.bundle_id)
        else:
            log.warning("尝试拉起游戏失败（退出码 %s）", getattr(r, "returncode", None))
        return ok

    def probe(self) -> tuple[str, Screen | None, str]:
        """纯只读探测：不激活窗口、不取消最小化、不点击、不拉起游戏。

        返回 (status, screen, detail)；status 为 game_not_running / window_missing / occluded / error
        或识别出的 screen.page。
        """
        try:
            if self._game_pid() is None:
                return "game_not_running", None, "游戏没有运行。"
            win = find_game_window(self.bundle_id)
            if win is None:
                return "window_missing", None, "当前桌面找不到游戏窗口（可能被最小化或在其他桌面）。"
            try:
                img, scale = capture(win)
            except CaptureError as exc:
                if _is_occluded_error(exc):
                    return "occluded", None, str(exc)
                return "error", None, str(exc)
            boxes, screen = read_screen(img)
        except Exception as exc:
            return "error", None, str(exc)
        self.win, self.img, self.scale, self.boxes, self.screen = win, img, scale, boxes, screen
        return screen.page, screen, ""

    def _ensure_window(self):
        self.win = find_game_window(self.bundle_id)
        if self.win is not None or self.dry_run:
            return
        self._give_way()  # 可能是用户刚把游戏最小化，不和他抢
        pid = self._game_pid()
        if pid is None:
            if self.can_act():  # 用户已经要求停止时，不再打开游戏
                self.maybe_relaunch_game()
            raise TransientBlock("game_not_running", "游戏没有运行，等待游戏启动。")
        if self.background and self.yield_to_user and user_idle_seconds() < self.present_seconds:
            raise TransientBlock("window_missing", "看不到游戏窗口，可能最小化了，或者在别的桌面。"
                                 "你在用电脑，先不去动它；窗口回来，或者你离开电脑之后，会自动继续。")
        # 被最小化：用辅助功能把窗口还原，再切到前台
        with self._switching():
            try:
                subprocess.run(["osascript", "-e",
                                'tell application "System Events" to set value of attribute "AXMinimized" '
                                f'of windows of (first process whose unix id is {pid}) to false'],
                               capture_output=True, timeout=10)
            except subprocess.TimeoutExpired:
                log.warning("还原游戏窗口超时，系统可能在等你允许「自动化（控制 System Events）」。")
            self._raised = True
            inputs.activate_pid(pid)
            time.sleep(1.5)
        self.win = find_game_window(self.bundle_id)
        if self.win is None:
            raise TransientBlock("window_missing", "找不到游戏窗口：请确认游戏窗口在当前桌面上。")

    @contextmanager
    def _switching(self):
        """这段时间里切换窗口的是本程序，不算用户在操作游戏。"""
        if self.game_use is not None:
            self.game_use.ours = True
        try:
            yield
        finally:
            if self.game_use is not None:
                self.game_use.ours = False

    def look(self, tag: str | None = None) -> Screen:
        self._look_once()
        if self.screen.page == "unknown":
            time.sleep(SECOND_LOOK_SECONDS)
            self._look_once()
        for _ in range(RECONNECT_LOOKS):
            if self.screen.page != "reconnecting":
                break
            time.sleep(1.5)
            self._look_once()
        if tag:
            self.save(tag)
        return self.screen

    def _look_once(self):
        self._ensure_window()
        if self.win is None:
            raise BotError("找不到游戏窗口（演练模式不会自动还原窗口）。")
        try:
            self.img, self.scale = capture(self.win)
        except CaptureError as exc:
            if _is_occluded_error(exc):
                raise TransientBlock("occluded", str(exc)) from exc
            raise
        self.boxes, self.screen = read_screen(self.img)
        if self._asked is not None:
            self._check_answer()

    def check_page(self, when: str = "") -> Screen:
        """看一眼画面。危险对话框和断线提示在哪一步都一样：截图，绝不去点。"""
        self.look()
        s = self.screen
        if s.page == "danger":
            self.save("danger")
            raise self.unexpected(f"{when}{DANGER_TEXT}")
        if s.page == "disconnected":  # 点「确定」会顶掉用户在其他设备上的登录
            self.save("disconnected")
            raise TransientBlock("disconnected", f"{when}{DISCONNECTED_TEXT}")
        if s.page == "reconnecting":
            self.save("reconnecting")
            raise TransientBlock("reconnecting", f"{when}{RECONNECTING_TEXT}")
        return s

    @property
    def width(self) -> float:
        return float(self.img.shape[1])

    def save(self, tag: str):
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(self.shots_dir / f"{time.strftime('%m%d-%H%M%S')}-{tag}.png"), self.img)
        # 连拍多张时不重复扫描目录：最多每 60 秒清理一次过期截图
        mono = time.monotonic()
        if self._last_shot_prune is None or mono - self._last_shot_prune >= SHOT_PRUNE_INTERVAL:
            self._last_shot_prune = mono
            try:
                prune_shots(self.shots_dir, self.retention_hours)
            except Exception:
                log.debug("清理过期截图失败", exc_info=True)

    # ----- 会话：开始时记住前台 App 和光标，结束时恢复 -----
    def begin(self):
        self._round_began = time.monotonic()
        inputs.mark_cursor()
        if self.dry_run:
            return
        self._raised, self._asked, self._answered = False, None, None
        self._prev_pid = inputs.frontmost_pid()
        self._prev_cursor = inputs.cursor_pos()

    def end(self):
        if self.dry_run or self._prev_pid is None:
            return
        try:
            background = self.background
            if background:
                self._judge_background()
            if background and not self._raised:  # 什么都没动过；游戏在最前面的话，是用户自己切过去的
                return
            if not background and self._prev_cursor and not self.user_active():  # 用户正拿着鼠标时不挪光标
                try:
                    inputs.move(*self._prev_cursor)
                except ClickCancelled:
                    log.debug("光标没有回到原处，用户刚好拿起了鼠标")
            pid = self._game_pid()
            if self._prev_pid != pid and inputs.frontmost_pid() == pid:
                with self._switching():
                    inputs.activate_pid(self._prev_pid)
        except Exception as e:  # 恢复失败不影响主流程
            log.warning("未能恢复前台应用或光标：%s", e)
        finally:
            self._prev_pid = None

    def follow_user(self):
        """用户停手了，接着做。中途他换到了别的应用时，结束后回到那里，而不是这一轮开始时的应用。"""
        try:
            inputs.mark_cursor()
            pid = inputs.frontmost_pid()
            if pid != self._game_pid():
                self._prev_pid, self._prev_cursor = pid, inputs.cursor_pos()
        except RuntimeError as e:
            log.debug("读不到当前的前台应用：%s", e)

    # ----- 分清是用户在操作，还是画面真的出了问题 -----
    @property
    def doing(self) -> str:
        """用户在做什么时要让开。"""
        return "操作游戏" if self.background else "使用电脑"

    def idle_seconds(self) -> float:
        """用户停手多久了：后台点击时只看他有没有操作游戏，否则动一下鼠标键盘都算。"""
        return self.game_use.idle() if self.background else user_idle_seconds()

    def user_touched(self) -> bool:
        """我们上次动鼠标（或这一轮开始）之后，用户碰过鼠标键盘（后台点击时：操作过游戏）没有。

        动鼠标马上就能从光标位置看出来。只按键盘或原地点击时要看系统的空闲时间：
        自己的点击也会刷新它，所以要和自己最后一次动鼠标的时刻比较，留半秒余量。
        """
        ours = min(inputs.seconds_since_post(), time.monotonic() - self._round_began)
        return self._cursor_moved() or self.idle_seconds() < ours - 0.5

    def _cursor_moved(self) -> bool:
        return not self.background and inputs.cursor_moved()

    def user_active(self) -> bool:
        """用户此刻正在用电脑（后台点击时：正在操作游戏）。"""
        if self.idle_seconds() >= HANDS_OFF_SECONDS and self._cursor_moved():
            time.sleep(IDLE_CLOCK_LAG_SECONDS)  # 可能是刚刚才动的，空闲时间还没更新
        return self.idle_seconds() < HANDS_OFF_SECONDS and self.user_touched()

    def _give_way(self):
        if self.yield_to_user and self.user_active():
            raise UserBusy(f"你正在{self.doing}，先不操作。")

    def unexpected(self, message: str, stop: Callable[[str], RuntimeError] = SafetyStop) -> RuntimeError:
        """画面和预期不符时该抛出的异常。

        没人碰过电脑才是真的异常；用户刚动过，就是他自己在操作游戏，推迟到他停手之后再看。
        """
        if not self.user_touched():
            if self.background and stop is SafetyStop and user_idle_seconds() < self.present_seconds:
                # 用户在用别的应用，这多半是他自己打开的：请他去关掉，不结束值守
                return TransientBlock("unknown_screen", message)
            return stop(message)
        log.info("画面和预期不符，但你刚动过鼠标或键盘，当作你在操作：%s", message)
        return UserBusy("你正在操作游戏，稍后再看。")

    # ----- 点击 -----
    def _find_again(self, box, expected_page: str | None, recheck_fn: Callable[[], object] | None):
        """用新截图重新找到要点的按钮，返回（按钮，找不到时的说明）。"""
        self.check_page()
        if expected_page is not None and self.screen.page != expected_page:
            return None, (f"正要点「{box.text}」时，画面从{PAGE_NAMES[expected_page]}"
                          f"变成了{PAGE_NAMES[self.screen.page]}，没有点。")
        if recheck_fn is not None:
            return recheck_fn(), f"正要点「{box.text}」时画面变了，没有点。"
        tol = 0.012 * self.width
        same = [b for b in self.boxes
                if norm(b.text) == norm(box.text) and abs(b.x - box.x) < tol and abs(b.y - box.y) < tol]
        return (same[0] if len(same) == 1 else None), f"正要点「{box.text}」时，它不在原来的位置，或者不止一个，没有点。"

    def tap_box(self, box, why: str, settle: float = 1.5, *,
                recheck: bool = True, expected_page: str | None = None,
                recheck_fn: Callable[[], object] | None = None):
        """点击一个 OCR 框。点击前用新截图确认目标仍合法、仍在原位。"""
        if is_danger(box.text):
            raise SafetyStop(f"拒绝点击危险按钮「{box.text}」。")
        if not self.sequence_active and not self.can_act():
            raise UserBusy("运行时段已经结束，或者你按了停止。")
        if self.dry_run:
            log.info("[演练] 将点击 %s「%s」@ (%.0f,%.0f)", why, box.text, box.x, box.y)
            return
        self._give_way()
        human.think()  # 点击前随机停顿（放在核对截图之前，核对后立即点击）
        pid = self.win.pid
        if not self.background and inputs.frontmost_pid() != pid:
            inputs.activate_pid(pid)
            time.sleep(0.4)
        if recheck or recheck_fn is not None:
            fresh, problem = self._find_again(box, expected_page, recheck_fn)
            if fresh is None and not self.user_touched():
                time.sleep(SECOND_LOOK_SECONDS)
                fresh, problem = self._find_again(box, expected_page, recheck_fn)
            if fresh is None:
                # 不在结算途中时什么都还没点开，画面不对就当这一轮没做完，过几分钟重来
                raise self.unexpected(problem, PageChanged if self.sequence_active else BotError)
            if is_danger(fresh.text):
                raise SafetyStop(f"复核后拒绝点击危险按钮「{fresh.text}」。")
            box = fresh
        win = self.win
        # 在按钮文字区域内随机取点，避免每次点同一坐标
        px, py = human.point_in_box(box.x, box.y, getattr(box, "w", 40), getattr(box, "h", 30))
        if self.background:
            self._press_in_background(px / self.scale, py / self.scale, f"{why}「{box.text}」")
        else:
            self._click_in_front(win.x + px / self.scale, win.y + py / self.scale, box, why)
        time.sleep(settle * random.uniform(0.9, 1.4))

    def _press_in_background(self, left: float, top: float, what: str):
        """left、top 是离窗口左上角多远。窗口挪了、被盖住都不要紧。"""
        from . import background
        self._give_way()  # 停顿和核对画面的这几秒里，用户可能已经点进了游戏
        seen, win = self.win, find_game_window(self.bundle_id)
        if win is None:
            raise TransientBlock("window_missing", "游戏窗口刚刚不见了，可能最小化了，或者在别的桌面，没有点。")
        if (win.window_id, win.width, win.height) != (seen.window_id, seen.width, seen.height):
            raise CaptureError("窗口大小已变化，请重新截图。")
        x, y = win.x + left, win.y + top
        if not on_screen(x, y):
            raise TransientBlock("off_screen", "要点的按钮在屏幕外面，请把整个游戏窗口移到屏幕里。")
        log.info("点击 %s", what)
        background.press(win, [(0.0, x, y)], random.uniform(0.06, 0.12))
        self._asked = self.screen.page, background.shrink(self.img)

    def _check_answer(self):
        """后台点的上一下有没有反应。港口的画面自己会动，要离开了才算。"""
        from . import background
        page, before = self._asked
        if self.screen.page != page or \
                page != "home" and background.changed(before, background.shrink(self.img)) > ANSWERED_CELLS:
            self._asked, self._answered = None, True
        elif self._answered is None:
            self._answered = False

    def _judge_background(self):
        """一轮做完了。连着几轮一下反应都没有，下一轮改回把游戏切到最前面再点。

        不按一下一下算：网络慢时，反应可能晚好几秒。也不在一轮中途改，免得结算点到一半突然抢鼠标。
        """
        if self._answered:
            self._ignored = 0
        elif self._answered is False and not self.user_touched():
            self._ignored += 1
            if self._ignored >= IGNORED_ROUNDS:
                log.warning("%s", IGNORED_TEXT)
                self.background, self._gave_up = False, time.monotonic()
                self._ignored = IGNORED_ROUNDS - 1  # 下次再试时，一轮没反应就够了

    def retry_background(self):
        """改回前台点击有一阵子了，再试试后台。"""
        if self.game_use is not None and not self.background and \
                time.monotonic() - self._gave_up >= BACKGROUND_RETRY_SECONDS:
            self.background = True

    def _click_in_front(self, x: float, y: float, box, why: str):
        win = self.win
        log.info("点击 %s「%s」", why, box.text)

        def check():
            if inputs.frontmost_pid() != win.pid:
                raise UserBusy("游戏不在最前面，可能是你切走了，没有点击。")
            verify_target(win, x, y)

        try:
            self._give_way()  # 停顿和核对画面的这几秒里，用户可能已经拿起了鼠标
            check()
            start = inputs.cursor_pos()
            human.glide(start, (x, y))  # 沿随机弧线移动鼠标
            inputs.click(x, y, jitter=0, before_down=check)
        except ClickCancelled:
            if inputs.near(inputs.cursor_pos(), start):  # 光标一点没动：是我们的操作没起作用，不是用户动了鼠标
                inputs.mark_cursor()
            raise
        except CaptureError as exc:
            if _is_occluded_error(exc):
                log.info("没有点：%s", exc)
                raise TransientBlock("occluded", f"「{box.text}」被{exc.blocker or '别的窗口'}挡住了") from exc
            raise

    def find_result_continue_box(self):
        """在结算页找右下角唯一「点击继续」；仅在全图零候选时裁剪右下角放大重识一次。"""
        cands = find_result_continue_candidates(self.boxes, self.width)
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1 or self.img is None:
            return None
        h, w = self.img.shape[:2]
        x0, y0 = int(w * 0.72), int(h * 0.72)
        crop = self.img[y0:h, x0:w]
        if crop.size == 0:
            return None
        enlarged = cv2.resize(crop, (0, 0), fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        mapped = [
            TextBox(b.text, b.conf, x0 + b.x / 2.0, y0 + b.y / 2.0, b.w / 2.0, b.h / 2.0)
            for b in recognize(enlarged)
        ]
        return find_result_continue(mapped, self.width)

    def reread_row(self, name_box) -> list[TextBox]:
        """把一行的右侧放大再认一次，返回换掉这一块之后的全部文字。

        普通（非 Retina）屏幕上字小，整图会漏读按钮、认错倒计时；画面不变，重看多少次都一样。
        """
        left, top, bottom = (int(v) for v in row_panel(name_box, self.width))
        enlarged = cv2.resize(self.img[top:bottom, left:], (0, 0), fx=ROW_ZOOM, fy=ROW_ZOOM, interpolation=cv2.INTER_CUBIC)
        return [b for b in self.boxes if b.x <= left or not top <= b.y <= bottom] + [
            TextBox(b.text, b.conf, left + b.x / ROW_ZOOM, top + b.y / ROW_ZOOM, b.w / ROW_ZOOM, b.h / ROW_ZOOM)
            for b in recognize(enlarged)]

    def reread_left(self, share: float) -> list[str]:
        """把左边这么宽（占整图的几成）放大再认一次，返回认出来的字。"""
        if self.img is None:
            return []
        w = self.img.shape[1]
        zoom = max(1.0, ZOOMED_WIDTH / w)
        return [norm(b.text) for b in recognize(cv2.resize(
            self.img[:, :int(share * w)], (0, 0), fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC))]

    def extract_result_summary(self, exp_name: str | None = None) -> dict:
        """提取结算页结果与资源；已知远征按结果查表确保零误差，未知远征在整图漏读时裁切纯数字列放大重识。"""
        raw = parse_result_summary(self.boxes, self.width)
        resolved = resolve_result_summary(raw, exp_name)
        if resolved["resources"] is not None or self.img is None:
            return resolved
        anchors = [b for b in self.boxes if "获得资源" in norm(b.text)]
        if len(anchors) != 1:
            return resolved
        anchor = anchors[0]
        h, w = self.img.shape[:2]
        x0 = max(0, int(anchor.x + 0.022 * self.width))
        x1 = min(w, int(anchor.x + 0.135 * self.width))
        y0 = max(0, int(anchor.y + 0.015 * self.width))
        y1 = min(h, int(anchor.y + 0.155 * self.width))
        crop = self.img[y0:y1, x0:x1]
        if crop.size == 0:
            return resolved
        try:
            enlarged = cv2.resize(crop, (0, 0), fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
            mapped = [
                TextBox(b.text, b.conf, x0 + b.x / 3.0, y0 + b.y / 3.0, b.w / 3.0, b.h / 3.0)
                for b in recognize(enlarged)
            ]
            reparsed = parse_result_summary([anchor, *mapped], self.width)
            if reparsed["resources"] is not None:
                return {"outcome": resolved["outcome"], "resources": reparsed["resources"]}
        except Exception:
            log.debug("结算数字列裁切重识失败", exc_info=True)
        return resolved

    def tap_word(self, word: str, why: str, *, exact=True, region=None, settle=1.5) -> bool:
        cands = [b for b in self.boxes if (norm(b.text) == norm(word) if exact else norm(word) in norm(b.text))]
        if region:
            x0, y0, x1, y1 = (v * self.width for v in region)
            cands = [b for b in cands if x0 <= b.x <= x1 and y0 <= b.y <= y1]
        if len(cands) != 1:
            return False
        self.tap_box(cands[0], why, settle)
        return True

    def chapter_selected_color(self, box) -> bool | None:
        """被选中的左侧章节背景为亮黄色横条。取文字正上方与正下方条带，避开左侧红点与右侧插画。"""
        if self.img is None:
            return None
        h, w = self.img.shape[:2]
        x0 = max(0, int(box.x - 0.018 * self.width))
        x1 = min(w, int(box.x + 0.018 * self.width))
        if x1 <= x0:
            return None
        bands = (
            self.img[max(0, int(box.y - 0.020 * self.width)):min(h, int(box.y - 0.011 * self.width)), x0:x1],
            self.img[max(0, int(box.y + 0.011 * self.width)):min(h, int(box.y + 0.020 * self.width)), x0:x1],
        )
        ratios = []
        for patch in bands:
            if patch.size == 0:
                continue
            hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
            yellow = (hsv[..., 0] >= 15) & (hsv[..., 0] <= 38) & (hsv[..., 1] >= 100) & (hsv[..., 2] >= 150)
            ratios.append(float(np.mean(yellow)))
        if not ratios:
            return None
        return min(ratios) >= 0.5

    def tab_selected(self, box) -> bool:
        """「N队」标签被选中时背景是亮蓝色。取文字左右两侧的背景像素判断。"""
        h, w = self.img.shape[:2]
        y0, y1 = int(box.y - 15), int(box.y + 15)
        xs = [int(box.x - 0.045 * self.width), int(box.x + 0.045 * self.width)]
        hsv = cv2.cvtColor(self.img, cv2.COLOR_BGR2HSV)
        votes = 0
        for x in xs:
            patch = hsv[max(0, y0):min(h, y1), max(0, x - 6):min(w, x + 6)]
            if patch.size == 0:
                continue
            hue, sat, val = (float(np.median(patch[..., i])) for i in range(3))
            if 95 <= hue <= 125 and sat > 110 and val > 150:
                votes += 1
        return votes == 2


class ExpeditionBot:
    def __init__(self, cfg: dict, dry_run: bool = False,
                 can_act: Callable[[], bool] = lambda: True,
                 stats_store=None,
                 on_stats: Callable[[dict, str], None] | None = None,
                 game_use: GameUse | None = None):
        base = Path(cfg.get("_base_dir", "."))
        self.stats_store = stats_store
        self.on_stats = on_stats
        self.ui = cfg.get("ui", {})
        self.exps = [Expedition(e["chapter"], e["name"], int(e["fleet"])) for e in cfg["expeditions"]]
        if not self.exps:
            raise ValueError("config.json 里没有配置远征。")
        self.idle_needed = float(cfg.get("require_user_idle_seconds", 60))
        self.lent = False  # 这一轮是执行录好的操作时让出来的：不用先等用户停手
        self.ctl = Controller(cfg.get("bundle_id", DEFAULT_BUNDLE_ID),
                              dry_run, base / "logs" / "shots",
                              can_act=lambda: can_act() and self._user_idle(),
                              retention_hours=parse_retention_hours(cfg.get("retention_hours")),
                              auto_relaunch_game=bool(cfg.get("auto_relaunch_game", False)),
                              game_use=game_use if cfg.get("background_clicks", True) else None)
        self.ctl.present_seconds = max(PRESENT_SECONDS, self.idle_needed)
        self.done_words = tuple(self.ui.get("done_words", DEFAULT_DONE_WORDS))
        self.status: list[dict] = [  # state 为 None 表示还没看过这支舰队
            {"chapter": e.chapter, "name": e.name, "fleet": e.fleet,
             "state": None, "remaining": None, "due_at": None, "reason": ""} for e in self.exps]
        self.settlement: Settlement | None = None  # 没走完的结算，下一轮从结算页接着做
        self.confirmed = ""  # 点过续派「确认」、还没看到弹窗关掉的任务：不再点，等它关掉
        self.former: dict[tuple[str, str], tuple[int, float | None]] = {}  # 改设置之前就派出去的任务：哪支舰队、几点回港
        self.unresolved = 0  # 最近一轮有几支舰队没认出来

    def take_over(self, old: ExpeditionBot):
        """换上新设置时，接过旧设置留下的状态。没点完的结算接着点；这个任务不再配置时就不碰它。"""
        missions = {(e.chapter, e.name): e for e in self.exps}
        for status in old.status:
            key = status["chapter"], status["name"]
            exp = missions.get(key)
            if exp is None:
                continue
            out = (status["fleet"], status["due_at"]) if status["state"] in ("running", "done", "uncollected") else None
            out = old.former.get(key, out)
            if out is not None and out[0] != exp.fleet:
                self.former[key] = out
            if status["fleet"] == exp.fleet:
                self.status = [status if s["fleet"] == exp.fleet else s for s in self.status]
        settlement = old.settlement
        if settlement is not None and (settlement.exp.chapter, settlement.exp.name) in missions:
            settlement.exp = missions[settlement.exp.chapter, settlement.exp.name]
            settlement.seen_fleet = None  # 舰队可能换了，重新核对
            self.settlement, old.settlement = settlement, None
        self.confirmed = old.confirmed

    def _user_idle(self) -> bool:
        if self.ctl.dry_run:
            return True
        # 本程序自己的点击也会刷新空闲时间，因此只在本轮开始时检查
        return getattr(self, "_round_started", False) or self.ctl.idle_seconds() >= self.idle_needed

    # ---------- 受阻恢复（只读） ----------
    def probe_screen(self) -> tuple[str, Screen | None, str]:
        """纯只读探测当前游戏状态，用于受阻退避期间判断是否已恢复。

        停在本程序自己点开、还没走完的结算页时返回 own_settlement；不是自己点开的，等用户点完。
        用户自己打图、逛商店时也会出现返航、购买：他还在电脑前就继续等，不当成异常；人在用别的应用时，请他去关掉。
        """
        try:
            status, screen, detail = self.ctl.probe()
        except Exception as exc:
            return "error", None, str(exc)
        if status in NORMAL_PAGES:
            self.confirmed = ""
        settling = status in ("result", "continue_dialog")
        present = max(PRESENT_SECONDS, self.idle_needed)
        if settling and self.settlement is not None:
            status = "own_settlement"
        elif settling and self.confirmed:
            status, detail = "unknown", str(_unknown_screen(self._still_open()))
        elif (settling or status == "danger") and self.ctl.idle_seconds() < present:
            status, detail = "unknown", "你正在操作游戏，停手后再继续。"
        elif settling:
            status, detail = "unknown", str(_unknown_screen(LEFTOVER_TEXT))
        elif status == "danger" and user_idle_seconds() < present:
            status, detail = "unknown", DANGER_TEXT
        return status, screen, detail

    def user_away(self) -> bool:
        """用户不在电脑前，可以动手还原最小化的窗口。"""
        return not self.ctl.dry_run and self.ctl.can_act() and \
            user_idle_seconds() >= max(PRESENT_SECONDS, self.idle_needed)

    def maybe_relaunch_game(self) -> bool:
        """游戏进程不存在且开启 auto_relaunch_game 时按 5 分钟冷却尝试拉起游戏。"""
        try:
            return bool(self.ctl.maybe_relaunch_game())
        except Exception as exc:
            log.warning("尝试拉起游戏出错：%s", exc)
            return False

    # ---------- 统计 ----------
    def _publish_stats(self, snap: dict):
        if self.on_stats is None:
            return
        self.on_stats(snap, format_daily_summary(snap))

    def _record_collect(self, summary: dict | None, event_id: str):
        summary = summary or {}
        outcome = summary.get("outcome", "unknown")
        resources = summary.get("resources")
        label = _OUTCOME_LABELS.get(outcome, "完成")
        if self.stats_store is None:
            if isinstance(resources, dict):
                log.info(
                    "📊 结算（%s）：油 +%d 弹 +%d 钢 +%d 铝 +%d",
                    label,
                    resources.get("fuel", 0),
                    resources.get("ammo", 0),
                    resources.get("steel", 0),
                    resources.get("bauxite", 0),
                )
            return
        try:
            snap = self.stats_store.record_collect(
                outcome=outcome,
                resources=resources,
                event_id=event_id)
            daily_text = format_daily_summary(snap)
            if isinstance(resources, dict):
                log.info(
                    "📊 结算（%s）：油 +%d 弹 +%d 钢 +%d 铝 +%d｜%s",
                    label,
                    resources.get("fuel", 0),
                    resources.get("ammo", 0),
                    resources.get("steel", 0),
                    resources.get("bauxite", 0),
                    daily_text,
                )
            else:
                log.info("📊 结算（%s）：未识别到资源数字｜%s", label, daily_text)
            self._publish_stats(snap)
        except Exception:
            log.warning("记录收取统计失败（不影响收取）", exc_info=True)

    def _record_dispatch(self):
        if self.stats_store is None:
            return
        try:
            snap = self.stats_store.record_dispatch()
            self._publish_stats(snap)
        except Exception:
            log.warning("记录出征统计失败（不影响派遣）", exc_info=True)

    # ---------- 导航 ----------
    def _still_open(self) -> str:
        """「确认」绝不点第二次：网络慢时弹窗会自己关掉，也可能要用户来点；关掉之前只看不点。"""
        return f"「{self.confirmed}」点了续派的「确认」却没有反应，软件不会再点。"

    def goto_expedition(self) -> Screen:
        c = self.ctl
        port_clicks = 0
        for _ in range(6):
            s = c.check_page()
            if s.page == "expedition":
                self.confirmed = ""
                if self.settlement is not None:
                    self._settled_by_user(self.settlement)
                return s
            if s.page in ("result", "continue_dialog"):
                if self.settlement is not None and not c.dry_run:
                    log.info("接着走完上次被打断的结算：%s（第 %d 舰队）", self.settlement.exp.name, self.settlement.exp.fleet)
                    self._finish_collect(self.settlement)
                    continue
                c.save(f"unexpected-{s.page}")
                raise c.unexpected(self._still_open() if self.confirmed else LEFTOVER_TEXT, _unknown_screen)
            if s.page == "prepare":
                self.back_from_prepare()
                continue
            if s.page == "home":
                outs = [b for b in c.boxes if norm(b.text) == "出征" and b.y > 0.6 * c.width]
                if len(outs) == 1 and port_clicks < 3:
                    port_clicks += 1
                    c.tap_box(outs[0], "港口·出征", settle=2.0)
                    continue
                if port_clicks:
                    break
            if s.page in ("sortie", "unknown"):
                if c.tap_word("远征", "远征标签", region=(0.3, 0, 0.6, 0.1)):
                    continue
            c.save("unknown-page")
            raise TransientBlock(
                "unknown_screen", "游戏停在认不出的画面（可能你正在操作），已截图，等待回到港口或远征页后自动恢复。")
        c.save("no-response")
        raise TransientBlock("unknown_screen", "点了几次都没能进入远征页，可能有弹窗挡着，已截图。请到游戏里看一眼，关掉之后会自动继续。")

    def _settled_by_user(self, st: Settlement):
        """上次没走完的结算，用户自己点完了，照样记账。没看到过结算页的，要看这支舰队是不是真的领过了。"""
        collected = st.opened
        if not collected:
            self.select_chapter(st.exp.chapter)
            row = self.current_row(st.exp)
            collected = row is not None and row.state in ("idle", "running")
        self.settlement = None
        if collected:
            self._record_collect(st.summary, st.event_id)

    def back_from_prepare(self):
        """从「远征准备」页点左上角返回箭头。"""
        c = self.ctl
        title = find(c.boxes, "远征准备", exact=True)
        if title is None:
            raise BotError("不在远征准备页。")

        class _Arrow:  # 返回箭头没有文字，位置在标题左侧
            text = "返回"
            conf = 1.0
            x = 0.031 * c.width
            y = title.y
            w = h = 40
        c.tap_box(_Arrow, "返回箭头", recheck=False, settle=2.0)

    def _is_chapter_selected(self, chapter: str, names: list[str]) -> bool:
        """确认当前处于远征页且目标章节明确处于选中状态（亮黄背景或列表正中位置 + 目标任务行可见）。"""
        c = self.ctl
        if c.screen is None or c.screen.page != "expedition":
            return False
        chapters = c.screen.chapters
        target_box = chapters.get(chapter)
        if target_box is None:
            return False
        # 优先用实测亮黄色横条判定（不受红点导致的 x 偏移干扰）
        by_color = getattr(c, "chapter_selected_color", lambda _b: None)(target_box)
        if by_color is False:
            return False
        if by_color is None:
            # 无图像（纯 OCR / 离线测试）时：对比不带红点前缀的其他章节，选中章必须严格更靠左；
            # 若存在带红点章节拉偏了 x，结合实测中轴 y≈0.433W 排除非居中红点章。
            others = [b for ch, b in chapters.items() if ch != chapter]
            plain_others = [b for b in others if norm(b.text).startswith("第")]
            ref = plain_others or others
            if not ref or target_box.x >= min(b.x for b in ref) - 0.008 * c.width:
                return False
            center_y = 0.433 * c.width
            if any(abs(b.y - center_y) <= 0.025 * c.width for b in others) and \
                    abs(target_box.y - center_y) > 0.035 * c.width:
                return False
        if not names:
            return True
        found = parse_rows(c.boxes, names, c.width, self.done_words)
        return len(found) == len(names)

    def _tap_chapter(self, chapter: str, box, why: str):
        """点击章节按钮；点击前按章节名重新定位，避免红点字符（如「• 第四章」vs「第四章」）抖动导致核对失败。"""
        c = self.ctl

        def recheck_chapter():
            if c.screen is None or c.screen.page != "expedition":
                return None
            fresh = c.screen.chapters.get(chapter)
            if fresh is None:
                return None
            # y 坐标应保持稳定（x 允许红点导致的小幅左右偏移）
            if abs(fresh.y - box.y) >= 0.02 * c.width:
                return None
            return _without_red_dot(fresh, c.width)

        c.tap_box(box, why, settle=1.5, expected_page="expedition", recheck_fn=recheck_chapter)

    def _list_ready(self, ready: Callable[[], bool]) -> bool:
        """点了章节之后等列表切过去：慢几秒、有一眼没认出来，都不急着当成失败。"""
        for look in range(CHAPTER_LOOKS):
            if look:
                time.sleep(1.5)
            self.ctl.look()
            if ready():
                return True
        return False

    def select_chapter(self, chapter: str) -> bool:
        """切换到目标章节。返回 True 表示当前画面已处于目标章节；dry_run 未实际切换时返回 False。"""
        c = self.ctl
        names = [e.name for e in self.exps if e.chapter == chapter]
        if self._is_chapter_selected(chapter, names):
            return True
        target_num = chapter_number(chapter)
        best_dist: int | None = None
        clicked_target = 0
        clicked_steps: set[int] = set()
        for _ in range(6):
            if c.screen is None or c.screen.page != "expedition":
                break
            chapters = c.screen.chapters
            b = chapters.get(chapter)
            if b is not None:
                if clicked_target >= 2:
                    break
                clicked_target += 1
                self._tap_chapter(chapter, b, f"章节 {chapter}")
                if c.dry_run:
                    return False
                if self._list_ready(lambda: self._is_chapter_selected(chapter, names)):
                    return True
                continue
            if target_num is None:
                break
            numbered = [(chapter_number(ch), ch, box) for ch, box in chapters.items()]
            numbered = [(n, ch, box) for n, ch, box in numbered if n is not None]
            if not numbered:
                break
            step_num, step_ch, step_box = min(numbered, key=lambda item: abs(item[0] - target_num))
            dist = abs(step_num - target_num)
            if step_num in clicked_steps or (best_dist is not None and dist >= best_dist):
                break  # 可见范围没有向目标推进或重复点同一跳板章，避免死循环
            best_dist = dist
            clicked_steps.add(step_num)
            self._tap_chapter(step_ch, step_box, f"滚动章节 {step_ch}→{chapter}")
            if c.dry_run:
                return False
            self._list_ready(lambda: c.screen.page == "expedition" and (
                chapter in c.screen.chapters or self._is_chapter_selected(step_ch, [])))
        c.save("chapter-fail")
        raise BotError(f"切换到 {chapter} 失败（章节不在可见列表或任务名识别失败）。")

    def current_row(self, exp: Expedition) -> Row | None:
        """列表里这支舰队的那一行。整图认不出它的状态时，放大这一行再认一次。"""
        c = self.ctl

        def read(boxes):
            return parse_rows(boxes, [exp.name], c.width, self.done_words).get(exp.name)

        row = read(c.boxes)
        return read(c.reread_row(row.name_box)) if row is not None and row.state == "unknown" else row

    def _check_fleets(self, exp: Expedition, seen_fleet: int | None, tag_prefix: str) -> int | None:
        """校验当前帧里的舰队号集合：唯一且与设置一致才返回舰队号，冲突或不符就不能继续点。"""
        c = self.ctl
        fleets = parse_result_fleets(c.boxes)
        if len(fleets) > 1:
            c.save(f"{tag_prefix}-fleet-conflict")
            raise c.unexpected(f"结算画面上同时有几个舰队号（{'、'.join(map(str, sorted(fleets)))}），分不清是哪一支，已截图。",
                               PageChanged)
        if len(fleets) == 1:
            fleet = next(iter(fleets))
            if seen_fleet is not None and fleet != seen_fleet:
                c.save(f"{tag_prefix}-fleet-conflict")
                raise c.unexpected(f"结算中途舰队号从 {seen_fleet} 变成了 {fleet}，已截图。", PageChanged)
            if fleet != exp.fleet:
                c.save(f"{tag_prefix}-fleet-mismatch")
                raise c.unexpected(f"结算画面上是第 {fleet} 舰队，但设置里「{exp.name}」用的是第 {exp.fleet} 舰队，软件不会续派。"
                                   "请到游戏里点完这次结算，之后会自动继续。", lambda text: TransientBlock("wrong_fleet", text))
            return fleet
        return seen_fleet

    # ---------- 收取 ----------
    def collect(self, exp: Expedition, row: Row):
        c = self.ctl
        c.save(f"done-{exp.name}")
        target_btn = row.button

        def recheck_done_row():
            if not self._is_chapter_selected(exp.chapter, [exp.name]):
                return None
            fresh = self.current_row(exp)
            if fresh is None or fresh.state != "done" or fresh.button is None:
                return None
            tol = 0.012 * c.width
            if abs(fresh.button.x - target_btn.x) >= tol or abs(fresh.button.y - target_btn.y) >= tol:
                return None
            return fresh.button

        with _only_this_fleet(CannotCollect):
            c.tap_box(target_btn, f"收取 {exp.name}", settle=2.5,
                      expected_page="expedition", recheck_fn=recheck_done_row)
        if c.dry_run:
            return
        self._finish_collect(Settlement(exp, f"collect-{exp.fleet}-{time.time_ns()}-{uuid.uuid4().hex[:8]}"))

    def _finish_collect(self, st: Settlement):
        """从点下「收获奖励」走到续派确认（或回到远征页）。

        即使此刻要求停止或时段刚好结束也走完：停在结算页的话，下次启动只能等用户自己点完。
        没走完就抛异常时保留 self.settlement，下一轮从结算页接着做。
        """
        c = self.ctl
        self.settlement = st
        c.sequence_active = True
        try:
            if self._settle_patiently(st):
                self.settlement, self.confirmed = None, st.exp.name  # 「确认」只点一次：之后再被打断，也不回到这个弹窗
                self._wait_after_continue_confirm(st.exp)
        except RuntimeError:
            if self.settlement is None:  # 已经确认续派，只是没核对到倒计时
                self._record_collect(st.summary, st.event_id)
            raise
        finally:
            c.sequence_active = False
        self.settlement = None
        self._record_collect(st.summary, st.event_id)

    def _settle_patiently(self, st: Settlement) -> bool:
        """走完结算，返回值同 _settle。

        用户动了鼠标、切走或盖住游戏、自己点了继续，或者画面没认出来，都会在我们的点击发出之前发现：
        等几秒，重新看画面接着做；等得太久就抛出异常。
        """
        waited, told = 0.0, None
        while True:
            try:
                return self._settle(st)
            except (UserBusy, TransientBlock, PageChanged, CaptureError, ClickCancelled) as exc:
                lasting = isinstance(exc, TransientBlock) and exc.reason in ("disconnected", "game_not_running")
                if lasting or waited >= SETTLEMENT_PATIENCE_SECONDS:
                    raise
                if str(exc) != told:
                    told = str(exc)
                    log.warning("结算还没点完，过几秒重新看画面：%s", told)
            while True:
                if waited >= SETTLEMENT_PATIENCE_SECONDS:
                    raise UserBusy(f"你正在{self.ctl.doing}，结算还没点完。")
                time.sleep(HANDS_OFF_SECONDS)
                waited += HANDS_OFF_SECONDS
                if not self.ctl.user_active():
                    break
            self.ctl.follow_user()

    def _settle(self, st: Settlement) -> bool:
        """按当前画面一步步走完结算。返回 True 表示点了「确认」，False 表示结算已经关掉了。"""
        c, exp = self.ctl, st.exp
        idle_looks = clicks = 0
        for attempt in range(6):
            s = c.check_page("收取之后，")
            if s.page == "expedition":
                r = self.current_row(exp)
                if r is None and st.opened:
                    return False  # 结算页已经关掉，列表停在别的章节
                if r is None and c.user_touched():  # 还没看到结算页，列表就被切走了
                    raise UserBusy("你正在操作游戏，稍后再看。")
                if r is not None and r.state == "running" and (r.remaining or 0) > 0:
                    return False
                if r is not None and r.state == "idle":
                    idle_looks += 1  # 结算页可能慢一步才弹出来：没看到过它时多看几眼，别去派遣
                    if st.opened or idle_looks >= 3 or c.user_touched():
                        return False
                # 点击「收获奖励」后网络可能短暂 loading 尚未切入结算页：只读等待，绝不重复点收获
                if attempt < 5:
                    time.sleep(1.5)
                continue
            if s.page == "result":
                st.opened = True
                if clicks >= 2:  # 可能游戏卡住了：等几秒再接着点，还不行就留到下一轮
                    c.save("result-stuck")
                    raise c.unexpected("结算画面点了几次「点击继续」都没有离开，已截图。", _unknown_screen)
                st.seen_fleet = self._check_fleets(exp, st.seen_fleet, "result")
                extract_fn = getattr(c, "extract_result_summary", None)
                if callable(extract_fn):
                    frame_summary = extract_fn(exp.name)
                else:
                    frame_summary = resolve_result_summary(
                        parse_result_summary(c.boxes, c.width), exp.name)
                st.summary = _better_summary(st.summary, frame_summary)
                cont = c.find_result_continue_box()
                if cont is None:
                    c.save("result-no-continue")
                    raise c.unexpected("结算画面上没认出右下角的「点击继续」，已截图。", PageChanged)

                def recheck_continue():
                    if c.screen is None or c.screen.page != "result":
                        return None
                    return c.find_result_continue_box()

                c.tap_box(cont, "结算画面·点击继续", settle=2.0,
                          expected_page="result", recheck_fn=recheck_continue)
                clicks += 1
                continue
            if s.page == "continue_dialog":
                st.opened = True
                st.seen_fleet = self._check_fleets(exp, st.seen_fleet, "continue")
                if st.seen_fleet is None:
                    c.save("continue-no-fleet")
                    raise c.unexpected("「继续远征」弹窗上没认出舰队号，已截图。", PageChanged)
                confirm = find_continue_confirm(c.boxes, c.width)
                if confirm is None:
                    c.save("continue-no-confirm")
                    raise c.unexpected("「继续远征」弹窗上没认出「确认」按钮，已截图。", PageChanged)

                def recheck_confirm():
                    if c.screen is None or c.screen.page != "continue_dialog":
                        return None
                    fleets = parse_result_fleets(c.boxes)
                    if fleets != {exp.fleet}:
                        return None
                    fresh_confirm = find_continue_confirm(c.boxes, c.width)
                    if fresh_confirm is None:
                        return None
                    tol = 0.012 * c.width
                    if abs(fresh_confirm.x - confirm.x) >= tol or abs(fresh_confirm.y - confirm.y) >= tol:
                        return None
                    return fresh_confirm

                # 确认动作严格只发出一次，点击后进入只读轮询验计时，绝不重复点击
                c.tap_box(confirm, f"继续远征·确认(第{exp.fleet}队)", settle=2.5,
                          expected_page="continue_dialog", recheck_fn=recheck_confirm)
                return True
            if s.page in NORMAL_PAGES and st.opened:
                return False  # 结算已经关掉，停在别的页面：下一轮再走过去
            break
        if s.page in NORMAL_PAGES:
            c.save("collect-no-result")
            raise c.unexpected("点了「收获奖励」，但一直没有打开结算画面，已截图。", BotError)  # 下一轮再看，不接着点
        c.save("collect-unknown")
        raise c.unexpected("收取之后出现了认不出的画面，已截图。", _unknown_screen)

    def _wait_after_continue_confirm(self, exp: Expedition):
        """发出「继续远征·确认」后的核验：绝不再发任何确认点击；若游戏因另有完成远征而自动跳章，切回原章核验正计时。

        一直是空闲说明游戏没让续派（多半是资源不够），直接返回，由后面的普通派遣再试并说明原因。
        """
        c = self.ctl
        last_err: Exception | None = None
        returned_to_other_chapter = False
        idle_seen = 0
        for attempt in range(ANSWER_LOOKS):
            try:
                s = c.check_page("确认续派之后，")  # 断线时也不会再点一次确认：重新登录后从远征列表看结果
            except (SafetyStop, TransientBlock, UserBusy):
                raise
            except (BotError, RuntimeError, OSError) as exc:
                last_err = exc
                log.warning("确认继续远征后取帧失败（第 %d/%d 次）：%s", attempt + 1, ANSWER_LOOKS, exc)
                time.sleep(1.5)
                continue
            last_err = None
            if s.page in NORMAL_PAGES:
                self.confirmed = ""
            if s.page == "expedition":
                if not returned_to_other_chapter and not self._is_chapter_selected(exp.chapter, []):
                    # 多支远征同时完成时，游戏点完确认后会把列表自动切到另一已完成章节；仅切回原章核验，绝不重发确认
                    returned_to_other_chapter = True
                    log.info("确认继续远征后游戏跳转至其他章节，切回 %s 核验 %s 正计时", exp.chapter, exp.name)
                    try:
                        self.select_chapter(exp.chapter)
                    except PageChanged as exc:  # 章节没点下去；弹窗已经关掉，画面不对也不危险，重新看
                        last_err, returned_to_other_chapter = exc, False
                        time.sleep(1.5)
                        continue
                    except (SafetyStop, UserBusy, TransientBlock):
                        raise
                    except (CaptureError, ClickCancelled) as exc:
                        # 弹窗已经关掉，只差核对倒计时：下一轮会照常看到它
                        raise UserBusy(f"续派后还没核对倒计时就被打断：{exc}") from exc
                    except (BotError, RuntimeError, OSError) as exc:
                        last_err = exc
                        log.warning("切回 %s 核验正计时失败：%s", exp.chapter, exc)
                        break
                if self._is_chapter_selected(exp.chapter, [exp.name]):
                    r = self.current_row(exp)
                    if r is not None and r.state == "running" and (r.remaining or 0) > 0:
                        log.info("✅ 已通过「继续远征」续派 %s（第 %d 舰队），%s 后回港",
                                 exp.name, exp.fleet, _fmt(r.remaining))
                        return
                    if r is not None and r.state == "idle":
                        idle_seen += 1
            time.sleep(1.5)
        if idle_seen >= 4 and c.screen.page == "expedition":  # 等足了再说：答复晚到时，「派遣舰队」的位置会变成「远征取消」
            log.warning("「%s」点了续派但没有出发，改从远征列表派遣", exp.name)
            return
        try:
            c.save("continue-unconfirmed")
        except Exception:
            pass
        done = f"「{exp.name}」已经点了续派的「确认」，但"
        if last_err is not None:
            raise c.unexpected(f"{done}没能核对倒计时：{last_err}", BotError)
        if c.screen.page in ("result", "continue_dialog"):
            raise c.unexpected(self._still_open(), _unknown_screen)
        # 弹窗已经关掉的，之后从远征列表重新看
        raise c.unexpected(f"{done}没看到新的倒计时，已截图。", _unknown_screen if c.screen.page == "unknown" else BotError)

    # ---------- 派遣 ----------
    def dispatch(self, exp: Expedition, row: Row):
        c = self.ctl
        target_btn = row.button

        def recheck_idle_row():
            if not self._is_chapter_selected(exp.chapter, [exp.name]):
                return None
            fresh = self.current_row(exp)
            if fresh is None or fresh.state != "idle" or fresh.button is None:
                return None
            tol = 0.012 * c.width
            if abs(fresh.button.x - target_btn.x) >= tol or abs(fresh.button.y - target_btn.y) >= tol:
                return None
            return fresh.button

        with _only_this_fleet(CannotDispatch):
            c.tap_box(target_btn, f"派遣 {exp.name}", settle=2.0,
                      expected_page="expedition", recheck_fn=recheck_idle_row)
        if c.dry_run:
            return
        for look in range(ANSWER_LOOKS):
            if look:
                time.sleep(1.5)
            if c.check_page("点了「派遣舰队」之后，").page == "prepare":
                break
        else:
            c.save("prepare-missing")
            raise BotError("点「派遣舰队」后没有进入远征准备页。")
        tab = find(c.boxes, f"{exp.fleet}队", exact=True)
        if tab is None or tab.y > 0.35 * c.width:
            c.save("fleet-tab-missing")
            self.back_from_prepare()
            raise BotError(f"远征准备页找不到「{exp.fleet}队」标签。")
        if not c.tab_selected(tab):
            with _only_this_fleet(CannotDispatch):
                c.tap_box(tab, f"{exp.fleet}队", settle=1.2)
            c.look()
            tab = find(c.boxes, f"{exp.fleet}队", exact=True)
        if tab is None or not c.tab_selected(tab):
            c.save("fleet-not-selected")
            self.back_from_prepare()
            raise BotError(f"未能确认已选中第 {exp.fleet} 舰队，已返回。")
        busy = [b for b in c.boxes if norm(b.text) == "远征中" and 0.3 * c.width < b.y < 0.55 * c.width]
        if busy:
            c.save("fleet-busy")
            self.back_from_prepare()
            raise CannotDispatch("还在执行别的远征，收取之后才能派")
        start = [b for b in c.boxes if norm(b.text) == "开始远征" and b.y > 0.6 * c.width]
        if len(start) != 1:
            c.save("start-missing")
            self.back_from_prepare()
            raise BotError("找不到「开始远征」按钮。")

        def recheck_start():
            fresh = [b for b in c.boxes if norm(b.text) == "开始远征" and b.y > 0.6 * c.width]
            selected = find(c.boxes, f"{exp.fleet}队", exact=True)
            return fresh[0] if len(fresh) == 1 and selected is not None and c.tab_selected(selected) else None

        with _only_this_fleet(CannotDispatch):
            c.tap_box(start[0], "开始远征", settle=2.5, expected_page="prepare", recheck_fn=recheck_start)
        switched_back = False
        for _ in range(ANSWER_LOOKS):
            s = c.check_page("点了「开始远征」之后，")
            if s.page == "expedition" and not switched_back and not self._is_chapter_selected(exp.chapter, []):
                switched_back = True  # 有别的舰队已经回港时，游戏会自动把列表切到那一章
                log.info("出发后游戏跳到了其他章节，切回 %s 核对 %s", exp.chapter, exp.name)
                self.select_chapter(exp.chapter)
                s = c.screen
            r = self.current_row(exp) if s.page == "expedition" else None
            if r is not None and r.state == "running":
                self._dispatched(exp, r)
                return
            time.sleep(1.5)
        if s.page == "prepare":
            c.save("start-rejected")
            self.back_from_prepare()
            raise CannotDispatch("没能出发，请检查大破、补给和舰队条件")
        c.save("dispatch-unconfirmed")
        if s.page in NORMAL_PAGES:
            raise c.unexpected(f"「{exp.name}」点了「开始远征」，但没看到倒计时，已截图。", BotError)
        raise c.unexpected("点了「开始远征」之后出现了认不出的画面，已截图。", _unknown_screen)

    def _dispatched(self, exp: Expedition, row: Row):
        log.info("✅ 已派遣 %s（第 %d 舰队），%s 后回港", exp.name, exp.fleet, _fmt(row.remaining))
        self._record_dispatch()

    def _set_status(self, exp: Expedition, state: str, *, remaining=None, due_at=None, reason: str = ""):
        status = next(s for s in self.status if s["fleet"] == exp.fleet)
        status.update(state=state, remaining=remaining, due_at=due_at, reason=reason)

    def _set_aside(self, exp: Expedition, problem: NeedsUser) -> int:
        """搁置这支舰队，返回多少秒后再试。"""
        log.warning("第 %d 舰队%s「%s」：%s。%d 分钟后再试，其他舰队照常处理。",
                    exp.fleet, problem.action, exp.name, problem, problem.retry // 60)
        self._set_status(exp, problem.state, reason=str(problem))
        return problem.retry

    def _former_fleet(self, exp: Expedition, row: Row, now: float) -> int | None:
        """换舰队之前派出去的那一趟还没收时，返回是第几舰队去的。"""
        key = exp.chapter, exp.name
        fleet, due_at = self.former.get(key, (None, None))
        another = row.state == "running" and row.remaining and due_at and abs(now + row.remaining - due_at) > 60
        if row.state == "idle" or another:  # 那一趟已经收过了
            self.former.pop(key, None)
            return None
        return fleet

    # ---------- 一轮 ----------
    def _next_chapter(self, chapters: list[str]) -> str:
        """接下来看哪一章：有舰队回港的最先，说不准的其次，确定还在外面的最后；一样急的先看眼前这一章，少切一次。

        倒计时走完了，或者章节旁有红点（认出来的字前面多一个符号），就是有舰队回港。
        """
        now, listed = time.time(), self.ctl.screen.chapters

        def order(chapter: str):
            due = [s["due_at"] for s in self.status if s["chapter"] == chapter]
            red_dot = chapter in listed and not norm(listed[chapter].text).startswith("第")
            returned = red_dot or any(at is not None and at <= now for at in due)
            return 0 if returned else 1 if None in due else 2, not self._is_chapter_selected(chapter, [])

        return min(chapters, key=order)

    def run_once(self) -> int | None:
        """处理全部目标远征。返回距离下次需要处理的秒数；None 表示未知。"""
        c = self.ctl
        if self.settlement is None:  # 续派的「确认」只点一次，不能拿它来试
            c.retry_background()
        if not c.dry_run:
            permissions.require(permissions.screen_status() | permissions.input_status())
            idle = c.idle_seconds()
            if idle < self.idle_needed and not self.lent:
                raise UserBusy(f"你正在{c.doing}（{idle:.0f}s 前有操作），稍后再试。")
        self._round_started = True
        c.yield_to_user = self.idle_needed > 0
        c.begin()
        try:
            return self._round()
        except (SafetyStop, TransientBlock, UserBusy):
            raise
        except RuntimeError as exc:  # 点击没发出、窗口挪了位置、没走到该去的页面：先分清是不是用户在用电脑
            if c.dry_run:
                raise
            time.sleep(max(0.0, 1.0 - inputs.seconds_since_post()))  # 离自己的动作太近，看不出是谁动的
            if not c.user_touched():
                raise
            log.info("这一轮没做完，但你刚动过鼠标或键盘，当作你在%s：%s", c.doing, exc)
            raise UserBusy(f"你正在{c.doing}，先不操作。") from exc
        finally:
            self._round_started = False
            c.end()

    def _round(self) -> int | None:
        c = self.ctl
        self.goto_expedition()
        due: list[int] = []
        self.unresolved = 0
        chapters = list(dict.fromkeys(e.chapter for e in self.exps))
        while chapters:
            ch = self._next_chapter(chapters)  # 每看完一章重新挑：途中也会有舰队回港
            chapters.remove(ch)
            if not self.select_chapter(ch):
                # dry_run 下未实际切换章节，不把旧章节画面误解析为目标章
                continue
            for exp in (e for e in self.exps if e.chapter == ch):
                t0 = time.time()
                row = self.current_row(exp)
                if row is None:
                    log.warning("%s 里没识别到「%s」", ch, exp.name)
                    self.unresolved += 1
                    continue
                log.info("%s / %s：%s %s", ch, exp.name, _ROW_STATE_LABELS.get(row.state, row.state),
                         _fmt(row.remaining))
                if row.state == "running" and row.remaining is None:  # 可能只是这一眼漏了倒计时
                    time.sleep(1.5)
                    c.look()
                    t0 = time.time()
                    row = self.current_row(exp) or row
                if row.state == "running" and row.remaining == 0:
                    row.state = "unknown"
                former = self._former_fleet(exp, row, t0)
                if row.state == "done":
                    try:
                        if former is not None:
                            raise CannotCollect(f"这次是第 {former} 舰队去的，和设置不同，请在游戏里手动收取")
                        self.collect(exp, row)
                    except CannotCollect as e:
                        due.append(self._set_aside(exp, e))
                        continue
                    t0 = time.time()  # 倒计时是收取之后才读到的
                    row = self.current_row(exp)
                    if row is None:
                        self.select_chapter(ch)
                        t0 = time.time()
                        row = self.current_row(exp)
                if row is not None and row.state == "idle":
                    try:
                        self.dispatch(exp, row)
                    except CannotDispatch as e:
                        self.goto_expedition()
                        self.select_chapter(ch)
                        row = self.current_row(exp)
                        if row is None or row.state != "running":
                            due.append(self._set_aside(exp, e))
                            continue
                        self._dispatched(exp, row)  # 刚才只是网络慢，其实已经出发了
                    t0 = time.time()
                    row = self.current_row(exp)
                self._set_status(exp, row.state if row is not None else "unknown",
                                 remaining=row.remaining if row is not None else None,
                                 due_at=(t0 + row.remaining) if row is not None and row.remaining else None,
                                 reason=f"这次还是第 {former} 舰队" if former is not None else "")
                if row is not None and row.state == "running":
                    due.append(int(row.remaining - (time.time() - t0)) if row.remaining else NO_TIMER_RETRY_SECONDS)
                elif row is None or row.state == "unknown":
                    c.save(f"unknown-{exp.name}")
                    log.warning("「%s」状态无法识别，已截图（可能是没见过的『完成』界面）。", exp.name)
                    self.unresolved += 1
        if self.unresolved:
            return 120  # 有没处理好的，2 分钟后再看
        return min(due) if due else None


_NUMS = "一二三四五六七八九十"


def _summary_score(summary: dict | None) -> int:
    if not summary:
        return -1
    return (2 if summary.get("resources") else 0) + (1 if summary.get("outcome", "unknown") != "unknown" else 0)


def _better_summary(old: dict | None, new: dict | None) -> dict | None:
    """多帧结算页里保留信息最完整的一份（读到资源优先，其次结果明确）。"""
    return new if _summary_score(new) > _summary_score(old) else old


def _fmt(sec: int | None) -> str:
    if sec is None:
        return ""
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"
