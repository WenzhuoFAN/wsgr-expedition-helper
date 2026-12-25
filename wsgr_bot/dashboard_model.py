"""总览、收益与日志页面的数据模型（纯 Python，不依赖 AppKit）。"""
from __future__ import annotations

import csv
import io
import math
import re
from collections import deque
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from .gui_model import fmt_clock, fmt_remaining, fmt_span
from .parse import EXPEDITION_SECONDS
from .stats import RESOURCE_KEYS

RESOURCE_LABELS = {"fuel": "油", "ammo": "弹", "steel": "钢", "bauxite": "铝"}
# 收益日历可以按哪一项着色
METRICS = (("collects", "次数"), ("total", "合计"), *RESOURCE_LABELS.items())


# ----- 运行状态 -----
@dataclass(frozen=True)
class StateView:
    title: str
    detail: str
    tone: str  # active / ok / idle / warn / error
    symbol: str  # SF Symbol 名称


def fmt_wait(seconds: float) -> str:
    seconds = max(0, seconds)
    return f"{math.ceil(seconds)} 秒" if seconds < 60 else fmt_span(math.ceil(seconds / 60))


def _when(timestamp: float | None, action: str, now: float) -> str:
    if timestamp is None:
        return ""
    return f"{fmt_clock(timestamp, now=now)} {action} · 还有 {fmt_wait(timestamp - now)}"


def _join(*parts: str) -> str:
    return " · ".join(part for part in parts if part)


def describe_state(state: str, message: str = "", next_check: float | None = None, *, now: float,
                   pausing: bool = False, dry_run: bool = False, background: bool = False) -> StateView:
    """把运行状态翻译成总览页顶部的标题、说明、色调和图标。"""
    view = _describe_state(state, message, next_check, now, pausing, dry_run, background)
    if dry_run and state in ("sleeping", "waiting_window", "blocked", "paused"):
        return replace(view, title=f"{view.title}（演练模式）")  # 免得忘了关，一直没有收取却看不出来
    return view


def _describe_state(state, message, next_check, now, pausing, dry_run, background) -> StateView:
    if state == "running":
        detail = ("这一轮处理完就暂停" if pausing else
                  "演练模式：只识别，不点击" if dry_run else
                  "在后台操作，可以照常用电脑，先别在游戏里点" if background else "正在操作游戏窗口，请先别动鼠标")
        title = "正在处理远征" if message in ("", "运行中") else message
        return StateView(title, detail, "active", "arrow.triangle.2.circlepath")
    if state == "sleeping":
        if message.startswith("推迟："):
            reason = re.sub(r"(，稍后再[试看])?。?$", "", message.removeprefix("推迟："))
            return StateView("稍后再处理", _join(reason, _when(next_check, "再试", now)), "idle", "hourglass")
        if message.startswith("失败后重试："):
            reason = message.removeprefix("失败后重试：").rstrip("。")
            return StateView("这一轮没成功，稍后重试", _join(_when(next_check, "重试", now), reason), "warn",
                             "exclamationmark.triangle.fill")
        return StateView(message or "等待舰队回港", _when(next_check, "检查", now), "ok", "clock.fill")
    if state == "waiting_window":
        return StateView("等待运行时段", _when(next_check, "开始", now), "idle", "moon.zzz.fill")
    if state == "blocked":
        return StateView("暂时受阻，恢复后自动继续", _join(_when(next_check, "再看一次", now), message.rstrip("。")),
                         "warn", "exclamationmark.triangle.fill")
    if state == "paused":
        return StateView("已暂停", _when(next_check, "自动恢复", now) or "点「继续」恢复值守", "idle",
                         "pause.circle.fill")
    if state == "error":
        return StateView("已停止，需要你处理", message.removeprefix("安全停止：") or "请到「日志」页查看原因", "error",
                         "xmark.octagon.fill")
    detail = "" if message in ("", "已停止") else message
    return StateView("未在值守", detail or "点「开始值守」，自动收取远征并再次派遣", "idle", "stop.circle")


def available_actions(state: str, *, running: bool, once: bool = False, pausing: bool = False,
                      stopping: bool = False) -> dict[str, bool]:
    """当前显示哪些操作，值表示能不能点。running 指后台在值守（或正在单次检查），不是 state。"""
    if not running:
        return {"once": True, "start": True}
    if once:
        return {"stop": not stopping}
    if pausing or state == "paused":
        return {"resume": not stopping, "stop": not stopping}
    return {"check": not stopping and state in ("sleeping", "blocked"), "pause": not stopping, "stop": not stopping}


# ----- 舰队卡片 -----
@dataclass(frozen=True)
class FleetView:
    fleet: int
    mission: str
    chapter: str
    tag: str
    tone: str
    time_text: str
    note: str
    progress: float | None


def current_status(row: dict, status: dict | None) -> dict | None:
    """这支舰队最近一轮的识别结果。停用或换了任务之后，之前的结果不再作数。"""
    same = status and row["enabled"] and (status["name"], status["chapter"]) == (row["name"], row["chapter"])
    return status if same else None


def describe_fleet(row: dict, status: dict | None, total_seconds: float | None, *, now: float) -> FleetView:
    """一支舰队的卡片内容。row 是配置里的一行，status 是最近一轮识别结果（可能没有）。"""
    mission = row["name"] or "未设置任务"

    def view(tag, tone, time_text="", note="", progress=None):
        return FleetView(row["fleet"], mission, row["chapter"], tag, tone, time_text, note, progress)

    if not row["enabled"]:
        return view("未启用", "idle", "—", "在「远征设置」里启用")
    status = current_status(row, status) or {}
    state, due_at = status.get("state"), status.get("due_at")
    if state is None:
        return view("尚未检查", "idle", "—", "检查后显示")
    if state == "running" and due_at is not None:
        remaining = due_at - now
        if remaining <= 0:
            return view("已回港", "ok", "等待收取", f"{fmt_clock(due_at, now=now)} 回港", 1.0)
        progress = max(0.0, 1 - remaining / total_seconds) if total_seconds else None
        note = "，".join(filter(None, (f"{fmt_clock(due_at, now=now)} 回港", status.get("reason"))))
        return view("远征中", "active", fmt_remaining(remaining), note, progress)
    if state == "running":
        return view("远征中", "active", fmt_remaining(status.get("remaining")), "没有识别到倒计时")
    if state == "done":
        return view("已回港", "ok", "等待收取", "", 1.0)
    if state == "idle":
        return view("空闲", "warn", "等待派遣")
    if state in ("stuck", "uncollected"):
        return view("派不出去" if state == "stuck" else "收不了", "warn", "需要处理", status.get("reason", ""))
    return view("未识别", "warn", "—", "下一轮会再试")


def next_return_text(statuses, *, now: float) -> str:
    """菜单栏倒计时：最早回港的舰队还要多久。"""
    due = [s["due_at"] for s in statuses if s.get("state") == "running" and s.get("due_at") is not None]
    if not due:
        return ""
    remaining = min(due) - now
    if remaining <= 0:
        return "回港"
    hours, minutes = divmod(math.ceil(remaining / 60), 60)
    return f"{hours}时{minutes:02d}分" if hours else f"{minutes}分"


class MissionDurations:
    """各远征的总耗时，用来算进度。实测表里没有的，用见过的最长倒计时代替。"""

    _DISPATCH_RE = re.compile(r"(?:续派|已派遣) (.+?)（第 \d 舰队），(\d+):(\d{2}):(\d{2}) 后回港")

    def __init__(self, known: dict[str, int] = EXPEDITION_SECONDS):
        self._known = known
        self._seen: dict[str, int] = {}

    def get(self, name: str) -> int | None:
        return self._known.get(name) or self._seen.get(name)

    def learn(self, name: str, remaining: float | None):
        if remaining:
            whole_minutes = math.ceil(remaining / 60) * 60  # 识别时已过去几秒，向上取整到分钟
            self._seen[name] = max(whole_minutes, self._seen.get(name, 0))

    def learn_from_log(self, message: str):
        match = self._DISPATCH_RE.search(message)
        if match:
            hours, minutes, seconds = (int(value) for value in match.groups()[1:])
            self.learn(match.group(1), hours * 3600 + minutes * 60 + seconds)


# ----- 收益 -----
def metric_value(day: dict, metric: str) -> int:
    if metric == "collects":
        return day["collects"]
    resources = day["resources"]
    return sum(resources[key] for key in RESOURCE_KEYS) if metric == "total" else resources[metric]


def great_rate(day: dict) -> str:
    """大成功率。没有收取记录时为「—」。"""
    collects = day["collects"]
    return f"{round(day['great_successes'] * 100 / collects)}%" if collects else "—"


def compact_number(value: int) -> str:
    """放进小格子里的数字：一万以上用「万」。"""
    if value < 10_000:
        return f"{value:,}"
    return f"{value / 10_000:.1f}".removesuffix(".0") + "万"


def earning_texts(stats: dict) -> dict[str, str]:
    """一天或一个月的合计，按界面上的名称给出文字。"""
    resources = {label: compact_number(stats["resources"][key]) for key, label in RESOURCE_LABELS.items()}
    return {"收取次数": f"{stats['collects']:,}", "大成功率": great_rate(stats), **resources}


def earning_details(stats: dict) -> dict[str, str]:
    """鼠标停在合计上时显示的完整数字，项目与 earning_texts 相同。"""
    counts = f"{stats['collects']:,} 次"
    return {
        "收取次数": f"{counts}，{stats['active_days']} 天有远征记录" if "active_days" in stats else counts,
        "大成功率": f"大成功 {stats['great_successes']:,} 次，共收取 {counts}",
        **{label: f"{stats['resources'][key]:,}" for key, label in RESOURCE_LABELS.items()},
    }


@dataclass(frozen=True)
class DayBar:
    day: date
    label: str
    value: int
    tooltip: str


def recent_bars(days: dict[str, dict], today: date, count: int = 7) -> list[DayBar]:
    """最近几天的资源合计，没有记录的日子为 0。"""
    bars = []
    for offset in range(count - 1, -1, -1):
        day = today - timedelta(days=offset)
        stats = days.get(day.isoformat())
        head = f"{day.month} 月 {day.day} 日"
        if stats is None:
            value, tooltip = 0, f"{head}：没有记录"
        else:
            value = metric_value(stats, "total")
            detail = "  ".join(f"{label} {stats['resources'][key]:,}" for key, label in RESOURCE_LABELS.items())
            tooltip = f"{head}：收取 {stats['collects']} 次，合计 {value:,}\n{detail}"
        bars.append(DayBar(day, "今天" if offset == 0 else f"{day.month}/{day.day}", value, tooltip))
    return bars


def stats_csv(days: dict[str, dict]) -> str:
    """全部每日统计，按日期升序，一天一行。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(("日期", "收取", "大成功", "成功", "失败", *RESOURCE_LABELS.values(), "资源合计"))
    for key in sorted(days):
        day = days[key]
        writer.writerow((key, day["collects"], day["great_successes"], day["successes"], day["fails"],
                         *(day["resources"][resource] for resource in RESOURCE_LABELS), metric_value(day, "total")))
    return buffer.getvalue()


# ----- 日志 -----
LOG_FILTERS = (("all", "全部"), ("key", "重要"), ("alert", "警告"))
_KEY_PREFIXES = ("✅", "📊", "⛔", "启动：", "已停止", "已暂停", "已恢复", "新设置已生效", "游戏未运行", "不在运行时段")
_LOG_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (DEBUG|INFO|WARNING|ERROR|CRITICAL) (.*)$")


@dataclass(frozen=True)
class LogEntry:
    time: float
    level: str
    message: str

    @property
    def alert(self) -> bool:
        return self.level in ("WARNING", "ERROR", "CRITICAL")

    def matches(self, mode: str, query: str = "") -> bool:
        if query.casefold() not in self.message.casefold():
            return False
        if mode == "alert":
            return self.alert
        return mode == "all" or self.alert or self.message.startswith(_KEY_PREFIXES)

    def clock(self, today: date) -> str:
        """今天的只写时间，更早的带上日期。"""
        when = datetime.fromtimestamp(self.time)
        return when.strftime("%H:%M:%S" if when.date() == today else "%m-%d %H:%M:%S")


def parse_log_text(text: str, limit: int) -> list[LogEntry]:
    """解析 wsgr.log；没有时间戳的行（如报错堆栈）并入上一条。"""
    entries: deque[LogEntry] = deque(maxlen=limit)
    for line in text.splitlines():
        match = _LOG_LINE_RE.match(line)
        if match:
            when = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
            entries.append(LogEntry(when, match.group(2), match.group(3)))
        elif entries:
            last = entries.pop()
            entries.append(LogEntry(last.time, last.level, f"{last.message}\n{line}"))
    return list(entries)
