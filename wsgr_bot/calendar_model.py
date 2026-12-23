"""纯 Python 日历数据模型（不依赖 AppKit），供界面月历与详情面板复用。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

WEEKDAY_HEADERS = ("一", "二", "三", "四", "五", "六", "日")
RESOURCE_KEYS = ("fuel", "ammo", "steel", "bauxite")
_RESOURCE_LABELS = (
    ("fuel", "油"),
    ("ammo", "弹"),
    ("steel", "钢"),
    ("bauxite", "铝"),
)


def _nonneg_int(value) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return int(value)
    return 0


def _normalize_day_stats(day_stats) -> dict:
    data = day_stats if isinstance(day_stats, dict) else {}
    resources = data.get("resources")
    resources = resources if isinstance(resources, dict) else {}
    return {
        "collects": _nonneg_int(data.get("collects")),
        "great_successes": _nonneg_int(data.get("great_successes")),
        "successes": _nonneg_int(data.get("successes")),
        "fails": _nonneg_int(data.get("fails")),
        "dispatches": _nonneg_int(data.get("dispatches")),
        "resources": {key: _nonneg_int(resources.get(key)) for key in RESOURCE_KEYS},
    }


def _weekday_label(day: date) -> str:
    return WEEKDAY_HEADERS[day.weekday()]


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    """按月偏移，支持跨年加减。"""
    total = year * 12 + (month - 1) + delta
    new_year, remainder = divmod(total, 12)
    return new_year, remainder + 1


@dataclass(frozen=True)
class CalendarCell:
    day_key: str
    day: int
    in_month: bool
    is_today: bool
    is_selected: bool


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def build_month_grid(
    year: int,
    month: int,
    *,
    today: date | None = None,
    selected: date | None = None,
) -> list[list[CalendarCell]]:
    """构建 6 行 × 7 列的月历网格（周一为第一列，前后补齐相邻月份）。"""
    first_day = date(year, month, 1)
    grid_start = first_day - timedelta(days=first_day.weekday())
    today, selected = _as_date(today), _as_date(selected)
    cells = [
        CalendarCell(day.isoformat(), day.day, (day.year, day.month) == (year, month), day == today, day == selected)
        for day in (grid_start + timedelta(days=offset) for offset in range(42))
    ]
    return [cells[start:start + 7] for start in range(0, 42, 7)]


def format_day_detail(day_key: str, day_stats: dict) -> str:
    """格式化选中日期的详情文本（日期星期、次数、资源与合计）。"""
    parsed: date | None = None
    if isinstance(day_key, str):
        try:
            parsed = date.fromisoformat(day_key)
        except ValueError:
            parsed = None
    if parsed is not None:
        header = f"{day_key}（周{_weekday_label(parsed)}）"
    else:
        header = str(day_key)
    stats = _normalize_day_stats(day_stats)
    resources = stats["resources"]
    total_resources = sum(resources[key] for key in RESOURCE_KEYS)
    has_data = (
        stats["collects"] > 0 or stats["dispatches"] > 0 or total_resources > 0
    )
    if not has_data:
        return f"{header}\n当日无远征收取记录"
    counts_line = (
        f"收取 {stats['collects']} 次"
        f"（大成功 {stats['great_successes']} / 成功 {stats['successes']} / 失败 {stats['fails']}）"
    )
    if stats["dispatches"]:  # 续派不算出征，平时都是 0
        counts_line += f"｜出征 {stats['dispatches']} 次"
    resource_parts = "  ".join(
        f"{label} {resources[key]:,}" for key, label in _RESOURCE_LABELS
    )
    resource_line = f"{resource_parts}｜资源合计 {total_resources:,}"
    return "\n".join((header, counts_line, resource_line))
