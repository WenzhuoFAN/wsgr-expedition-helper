"""运行时段调度：决定机器人当前是否允许运行。

仅依赖 Python 标准库，不导入 wsgr_bot 的其他模块。
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta

_DAY_SECONDS = 86400.0
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


class ScheduleError(ValueError):
    """运行时段配置无效。"""


def _time_seconds(value: time) -> float:
    """返回 time 对象在当天内的秒数（含微秒）。"""
    return value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1_000_000


def _parse_clock(text: str, spec: str, *, is_end: bool) -> time:
    """解析 H:MM 或 HH:MM；24:00 只允许作为结束时间并归一化为 time(0, 0)。"""
    match = _TIME_RE.match(text)
    if not match:
        raise ScheduleError(f"运行时段中的时间格式无效：{spec}")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if minute > 59:
        raise ScheduleError(f"运行时段中的分钟无效：{spec}")
    if hour == 24:
        if not is_end or minute != 0:
            raise ScheduleError(f"24:00 只能作为结束时间：{spec}")
        return time(0, 0)
    if hour > 23:
        raise ScheduleError(f"运行时段中的小时无效：{spec}")
    return time(hour, minute)


def parse_windows(specs: list[str]) -> list[tuple[time, time]]:
    """解析形如 "08:00-23:30"、"22:00-02:00"（跨午夜）、"00:00-24:00"（全天）的时段字符串。

    - 接受 H:MM 或 HH:MM，'-' 两侧可有空格。
    - "24:00" 只允许作为结束时间，表示当天结束。
    - 开始时间等于结束时间（如 "08:00-08:00"）视为错误。
    - 格式错误时抛出 ScheduleError，错误信息为中文并包含原始字符串。
    - 空列表返回 []（表示始终允许运行）。
    """
    if isinstance(specs, (str, bytes)) or not isinstance(specs, (list, tuple)):
        raise ScheduleError(f"运行时段列表无效：{specs!r}")
    windows: list[tuple[time, time]] = []
    for spec in specs:
        if not isinstance(spec, str):
            raise ScheduleError(f"运行时段必须是字符串：{spec!r}")
        raw = spec.strip()
        if not raw:
            raise ScheduleError(f"运行时段不能为空：{spec!r}")
        parts = raw.split("-")
        if len(parts) != 2:
            raise ScheduleError(f"运行时段格式无效（应为 HH:MM-HH:MM）：{spec!r}")
        left = parts[0].strip()
        right = parts[1].strip()
        if not left or not right:
            raise ScheduleError(f"运行时段缺少开始或结束时间：{spec!r}")
        start = _parse_clock(left, spec, is_end=False)
        end = _parse_clock(right, spec, is_end=True)
        # 结束为 24:00 时内部归一化为 time(0, 0)，此时与 00:00 开始相等是合法的全天时段。
        if start == end and right != "24:00":
            raise ScheduleError(f"运行时段开始和结束时间不能相同：{spec}")
        windows.append((start, end))
    return windows


def _format_clock(value: time, *, is_end: bool) -> str:
    """格式化输出；结束时间为 time(0, 0) 时显示为 24:00。"""
    if is_end and value == time(0, 0):
        return "24:00"
    if value.second == 0 and value.microsecond == 0:
        return f"{value.hour:02d}:{value.minute:02d}"
    return f"{value.hour:02d}:{value.minute:02d}:{value.second:02d}"


class Schedule:
    """一组每日运行时段；无时段表示永久运行。"""

    def __init__(self, windows: list[tuple[time, time]] | None):
        """None 或 [] 表示永久运行（始终允许）。

        元组中的结束时间若为 time(0, 0)，表示 24:00（当天结束），
        与 parse_windows("00:00-24:00") 的结果一致。
        """
        self._raw: list[tuple[time, time]] = []
        self._spans: list[tuple[float, float]] = []
        if windows is None:
            self._always = True
            return
        if isinstance(windows, (str, bytes)) or not isinstance(windows, (list, tuple)):
            raise ScheduleError(f"运行时段列表无效：{windows!r}")
        for item in windows:
            if (
                not isinstance(item, (tuple, list))
                or len(item) != 2
                or not isinstance(item[0], time)
                or not isinstance(item[1], time)
            ):
                raise ScheduleError(f"运行时段必须是 (time, time)：{item!r}")
            start_t, end_t = item
            if start_t == end_t and start_t != time(0, 0):
                raise ScheduleError(
                    "运行时段开始和结束时间不能相同："
                    f"{_format_clock(start_t, is_end=False)}-{_format_clock(end_t, is_end=True)}"
                )
            start_s = _time_seconds(start_t)
            if end_t == time(0, 0):
                end_s = _DAY_SECONDS
            else:
                end_s = _time_seconds(end_t)
            self._raw.append((start_t, end_t))
            self._spans.append((start_s, end_s))
        self._always = not self._spans

    @classmethod
    def from_config(cls, cfg: dict) -> "Schedule":
        """从配置构造：{"mode": "always"} 或 {"mode": "windows", "windows": [...]}。

        mode 缺失时默认为 "always"；windows 模式必须有非空时段列表；
        未知 mode 或无效配置抛出 ScheduleError。
        """
        if not isinstance(cfg, dict):
            raise ScheduleError(f"运行时段配置必须是字典：{cfg!r}")
        mode = cfg["mode"] if "mode" in cfg else "always"
        if mode == "always":
            return cls(None)
        if mode == "windows":
            windows = cfg.get("windows")
            if windows is None:
                raise ScheduleError("windows 模式必须配置至少一个运行时段")
            if isinstance(windows, (str, bytes)) or not isinstance(windows, (list, tuple)):
                raise ScheduleError(f"运行时段列表无效：{windows!r}")
            if not windows:
                raise ScheduleError("windows 模式必须配置至少一个运行时段")
            return cls(parse_windows(list(windows)))
        raise ScheduleError(f"未知的运行时段模式：{mode!r}")

    @property
    def always(self) -> bool:
        return self._always

    def is_active(self, now: datetime) -> bool:
        """now 落在任一时段内即为 True；开始含、结束不含，支持跨午夜。"""
        if self._always:
            return True
        current = _time_seconds(now.time())
        for start_s, end_s in self._spans:
            if start_s < end_s:
                if start_s <= current < end_s:
                    return True
            else:
                # 跨午夜：[start, 24:00) ∪ [00:00, end)
                if current >= start_s or current < end_s:
                    return True
        return False

    def next_start(self, now: datetime) -> datetime | None:
        """当前激活则返回 now；否则返回今天或明天最早的下一次开始时间。

        永久运行时返回 None（调用方按始终激活处理）。
        """
        if self._always:
            return None
        if self.is_active(now):
            return now
        best: datetime | None = None
        for start_t, _end_t in self._raw:
            candidate = now.replace(
                hour=start_t.hour,
                minute=start_t.minute,
                second=start_t.second,
                microsecond=start_t.microsecond,
            )
            if candidate <= now:
                candidate = candidate + timedelta(days=1)
            if best is None or candidate < best:
                best = candidate
        return best

    def seconds_until_inactive(self, now: datetime) -> float | None:
        """当前激活且非永久运行时，距离当前活动周期结束的秒数。

        - 重叠或相邻的时段会合并（如 08:00-12:00 + 12:00-13:00 在 13:00 结束）。
        - 跨午夜的活动周期在次日结束时间结束。
        - 未激活返回 0.0；永久运行返回 None。
        - 若每日时段首尾相接覆盖全天（活动周期永不结束），同样返回 None。
        """
        if self._always:
            return None
        if not self.is_active(now):
            return 0.0
        current = _time_seconds(now.time())
        intervals: list[tuple[float, float]] = []
        for start_s, end_s in self._spans:
            # 跨午夜的活动区间相对于开始日会延伸 end_s + 1 天。
            base_end = end_s + _DAY_SECONDS if end_s < start_s else end_s
            for shift in (-_DAY_SECONDS, 0.0, _DAY_SECONDS):
                intervals.append((start_s + shift, base_end + shift))
        intervals.sort()
        merged: list[tuple[float, float]] = []
        for lo, hi in intervals:
            if merged and lo <= merged[-1][1]:
                if hi > merged[-1][1]:
                    merged[-1] = (merged[-1][0], hi)
            else:
                merged.append((lo, hi))
        for lo, hi in merged:
            if lo <= current < hi:
                # 时段按天重复；合并后的连续覆盖达到一天即永不结束。
                if hi - lo >= _DAY_SECONDS:
                    return None
                return hi - current
        return 0.0

    def describe(self) -> str:
        """中文可读描述，如 "永久运行" 或 "运行时段：08:00-12:00、13:00-23:30"。"""
        if self._always:
            return "永久运行"
        rendered = [
            f"{_format_clock(start_t, is_end=False)}-{_format_clock(end_t, is_end=True)}"
            for start_t, end_t in self._raw
        ]
        return "运行时段：" + "、".join(rendered)
