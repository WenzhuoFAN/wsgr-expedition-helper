"""每日远征统计（收取 / 出征 / 资源），纯标准库实现。

数据以 ``YYYY-MM-DD`` 为键保存为 JSON 字典，每个日期一条记录：

    {
      "collects": 0,
      "great_successes": 0,
      "successes": 0,
      "fails": 0,
      "dispatches": 0,
      "resources": {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0}
    }

- ``StatsStore`` 线程安全（``threading.Lock``），读取时对损坏文件容错；
- 保存时使用同目录临时文件 + ``os.fsync`` + ``os.replace`` 原子替换，
  并自动裁剪早于 ``keep_days`` 天的旧日期记录；
- ``format_daily_summary`` 是不依赖存储的纯函数，可直接格式化收到的统计快照。
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_STATS_DAYS = 365
DAILY_SUMMARY_FILENAME = "daily-summary.log"
RESOURCE_KEYS = ("fuel", "ammo", "steel", "bauxite")

MAX_EVENT_IDS = 64

_DATE_KEY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_RESOURCE_LABELS = (
    ("fuel", "油"),
    ("ammo", "弹"),
    ("steel", "钢"),
    ("bauxite", "铝"),
)


def _nonneg_int(value) -> int:
    """仅接受非负整数（排除 bool），其余视为 0。"""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return int(value)
    return 0


def _positive_int(value) -> int:
    """仅接受正整数（排除 bool），其余视为 0。"""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return int(value)
    return 0


def _empty_day() -> dict:
    return {
        "collects": 0,
        "great_successes": 0,
        "successes": 0,
        "fails": 0,
        "dispatches": 0,
        "resources": {key: 0 for key in RESOURCE_KEYS},
    }


def _clone_day(day_stats: dict) -> dict:
    """返回当日统计的深拷贝，避免调用方修改内部存储。"""
    resources = day_stats.get("resources")
    resources = resources if isinstance(resources, dict) else {}
    return {
        "collects": _nonneg_int(day_stats.get("collects")),
        "great_successes": _nonneg_int(day_stats.get("great_successes")),
        "successes": _nonneg_int(day_stats.get("successes")),
        "fails": _nonneg_int(day_stats.get("fails")),
        "dispatches": _nonneg_int(day_stats.get("dispatches")),
        "resources": {key: _nonneg_int(resources.get(key)) for key in RESOURCE_KEYS},
    }


def _parse_day_key(key) -> date | None:
    if not isinstance(key, str) or not _DATE_KEY_RE.match(key):
        return None
    try:
        return date.fromisoformat(key)
    except ValueError:
        return None


def _coerce_day_key(day) -> str | None:
    """把 date / datetime / ``YYYY-MM-DD`` 字符串统一为日期键。"""
    if isinstance(day, datetime):
        return day.date().isoformat()
    if isinstance(day, date):
        return day.isoformat()
    if isinstance(day, str) and _parse_day_key(day) is not None:
        return day
    return None


def _month_prefix(year, month) -> str | None:
    if isinstance(year, bool) or isinstance(month, bool):
        return None
    if not isinstance(year, int) or not isinstance(month, int):
        return None
    if not 1 <= year <= 9999 or not 1 <= month <= 12:
        return None
    return f"{year:04d}-{month:02d}-"


def format_daily_summary(day_stats: dict) -> str:
    """把单日统计快照格式化为简洁中文战报。

    纯函数：不修改入参，对缺失/异常字段容错；无收取记录时返回「今日：尚未收取」。
    """
    if not isinstance(day_stats, dict):
        return "今日：尚未收取"
    collects = _nonneg_int(day_stats.get("collects"))
    if collects <= 0:
        return "今日：尚未收取"
    text = f"今日：收取 {collects} 次"
    great = _nonneg_int(day_stats.get("great_successes"))
    if great > 0:
        text += f"（大成功 {great} 次）"
    resources = day_stats.get("resources")
    resources = resources if isinstance(resources, dict) else {}
    totals = {key: _nonneg_int(resources.get(key)) for key in RESOURCE_KEYS}
    if any(totals.values()):
        parts = " ".join(f"{label} {totals[key]}" for key, label in _RESOURCE_LABELS)
        text += f"｜{parts}"
    return text


def format_day_log_line(day_key: str, day_stats: dict) -> str:
    """把单日记录格式化为汇总日志中的一行。"""
    safe = _clone_day(day_stats if isinstance(day_stats, dict) else {})
    resources = safe["resources"]
    return (
        f"{day_key} | 收取 {safe['collects']} 次"
        f"（大成功 {safe['great_successes']} / 成功 {safe['successes']} / 失败 {safe['fails']}）"
        f"| 出征 {safe['dispatches']} 次"
        f" | 油 {resources['fuel']} 弹 {resources['ammo']} 钢 {resources['steel']} 铝 {resources['bauxite']}"
    )


def render_summary_log(days: dict[str, dict]) -> str:
    """渲染完整日期汇总日志（带注释头，按日期升序排列）。"""
    header = "# 每日远征统计汇总（自动更新，按日期升序排列）\n"
    if not isinstance(days, dict) or not days:
        return header + "# 暂无远征收取记录\n"
    keys = sorted(key for key in days if isinstance(key, str))
    if not keys:
        return header + "# 暂无远征收取记录\n"
    lines = [format_day_log_line(key, days.get(key)) for key in keys]
    return header + "\n".join(lines) + "\n"


class StatsStore:
    """按天记录远征统计的线程安全存储，JSON 原子落盘。"""

    def __init__(
        self,
        path: Path,
        *,
        keep_days: int = DEFAULT_STATS_DAYS,
        summary_log_path: Path | None = None,
    ):
        if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 1:
            raise ValueError("keep_days 必须是正整数")
        self.path = Path(path)
        self.keep_days = keep_days
        self.summary_log_path = (
            Path(summary_log_path) if summary_log_path is not None else None
        )
        self._lock = threading.Lock()
        self._unread = False  # 文件在，但没有读出来
        self._days: dict[str, dict] = self._load()
        self._event_ids: OrderedDict[str, None] = OrderedDict()

    # ----- 加载 / 保存 -----
    def _load(self) -> dict[str, dict]:
        """安全加载：缺失、空文件、坏 JSON、结构异常均回退为空字典。"""
        self._unread = False
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw) if raw.strip() else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            self._unread = True
            return {}
        # 兼容外层包一层 {"days": {...}} 的写法
        if isinstance(data.get("days"), dict):
            data = data["days"]
        days: dict[str, dict] = {}
        for key, value in data.items():
            if _parse_day_key(key) is None or not isinstance(value, dict):
                continue
            days[key] = _clone_day(value)
        return days

    def _keep_unread_locked(self) -> None:
        """没读出来的文件里可能是几个月的记录，不能直接覆盖：先再读一次，还是不行就改名留着，从头记。"""
        if not self._unread:
            return
        self._days = self._load()
        if self._unread:
            kept = self.path.with_name(f"{self.path.name}.bad-{datetime.now():%Y%m%d-%H%M%S}")
            os.replace(self.path, kept)
            self._unread = False
            logging.getLogger("wsgr").warning("统计文件读不出来，已改名为 %s 留着，从现在起重新记", kept.name)

    def _prune_locked(self, today: date) -> None:
        """删除早于 keep_days 天的旧日期记录（保留今天及之前 keep_days 天）。"""
        cutoff = today - timedelta(days=self.keep_days)
        for key in list(self._days):
            day = _parse_day_key(key)
            if day is None or day < cutoff:
                del self._days[key]

    @staticmethod
    def _atomic_write_text(target: Path, content: str) -> None:
        """同目录临时文件 + fsync + os.replace 原子写入文本。"""
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(content)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _write_summary_log_locked(self, log_path: Path) -> Path:
        target = Path(log_path)
        self._atomic_write_text(target, render_summary_log(self._days))
        return target

    def _save_locked(self, today: date) -> None:
        self._prune_locked(today)
        payload = json.dumps(self._days, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self._atomic_write_text(self.path, payload)
        if self.summary_log_path is not None:
            try:
                self._write_summary_log_locked(self.summary_log_path)
            except Exception:
                # 汇总日志只是附加产物，写入失败不能影响已落盘的 stats.json
                pass

    # ----- 内部辅助 -----
    @staticmethod
    def _day_key(now: datetime) -> str:
        return now.strftime("%Y-%m-%d")

    def _get_day_locked(self, key: str) -> dict:
        day = self._days.get(key)
        if not isinstance(day, dict):
            day = _empty_day()
            self._days[key] = day
        return day

    def _remember_event_locked(self, event_id: str) -> None:
        self._event_ids[event_id] = None
        self._event_ids.move_to_end(event_id)
        while len(self._event_ids) > MAX_EVENT_IDS:
            self._event_ids.popitem(last=False)

    # ----- 记录 -----
    def record_collect(
        self,
        *,
        outcome: str = "unknown",
        resources: dict[str, int] | None = None,
        event_id: str | None = None,
        now: datetime | None = None,
    ) -> dict:
        """记录一次收取结算并原子保存，返回当日统计快照副本。

        ``event_id`` 相同（最近 64 个）视为异常重试，不重复入账。
        """
        current = datetime.now() if now is None else now
        key = self._day_key(current)
        with self._lock:
            if event_id is not None:
                eid = event_id if isinstance(event_id, str) else str(event_id)
                if eid in self._event_ids:
                    self._event_ids.move_to_end(eid)
                    existing = self._days.get(key)
                    return _clone_day(existing if isinstance(existing, dict) else _empty_day())
            self._keep_unread_locked()
            day = self._get_day_locked(key)
            day["collects"] += 1
            if outcome == "great_success":
                day["great_successes"] += 1
            elif outcome == "success":
                day["successes"] += 1
            elif outcome == "fail":
                day["fails"] += 1
            if isinstance(resources, dict):
                for resource_key in RESOURCE_KEYS:
                    amount = _positive_int(resources.get(resource_key))
                    if amount:
                        day["resources"][resource_key] += amount
            if event_id is not None:
                self._remember_event_locked(eid)
            self._save_locked(current.date())
            return _clone_day(day)

    def record_dispatch(self, *, now: datetime | None = None) -> dict:
        """记录一次出征并原子保存，返回当日统计快照副本。"""
        current = datetime.now() if now is None else now
        key = self._day_key(current)
        with self._lock:
            self._keep_unread_locked()
            day = self._get_day_locked(key)
            day["dispatches"] += 1
            self._save_locked(current.date())
            return _clone_day(day)

    # ----- 查询 -----
    def reload(self) -> None:
        """在锁内重新从磁盘加载统计，便于界面看到后台最新写入。"""
        with self._lock:
            self._days = self._load()

    def get_day(self, day: date | str) -> dict:
        """返回指定日期统计的深拷贝，不存在或日期非法时返回全零结构。"""
        key = _coerce_day_key(day)
        if key is None:
            return _empty_day()
        with self._lock:
            existing = self._days.get(key)
            return _clone_day(existing if isinstance(existing, dict) else _empty_day())

    def all_days(self) -> dict[str, dict]:
        """返回按日期升序排列的全部记录深拷贝。"""
        with self._lock:
            return {key: _clone_day(self._days[key]) for key in sorted(self._days)}

    def month_days(self, year: int, month: int) -> dict[str, dict]:
        """返回指定年月内有记录的日期深拷贝（按日期升序）。"""
        prefix = _month_prefix(year, month)
        if prefix is None:
            return {}
        with self._lock:
            keys = sorted(key for key in self._days if key.startswith(prefix))
            return {key: _clone_day(self._days[key]) for key in keys}

    def month_totals(self, year: int, month: int) -> dict:
        """返回指定年月的汇总统计。"""
        totals = {
            "year": year,
            "month": month,
            "active_days": 0,
            "collects": 0,
            "great_successes": 0,
            "successes": 0,
            "fails": 0,
            "dispatches": 0,
            "resources": {key: 0 for key in RESOURCE_KEYS},
        }
        for day_stats in self.month_days(year, month).values():
            if day_stats["collects"] > 0 or day_stats["dispatches"] > 0:
                totals["active_days"] += 1
            for counter in (
                "collects",
                "great_successes",
                "successes",
                "fails",
                "dispatches",
            ):
                totals[counter] += day_stats[counter]
            for resource_key in RESOURCE_KEYS:
                totals["resources"][resource_key] += day_stats["resources"][resource_key]
        return totals

    def sync_summary_log(self, log_path: Path | None = None) -> Path | None:
        """把当前统计显式原子写入汇总日志，未配置路径或统计没读出来时返回 None。"""
        target = log_path if log_path is not None else self.summary_log_path
        if target is None:
            return None
        with self._lock:
            if self._unread:
                return None
            return self._write_summary_log_locked(Path(target))

    def today(self, *, now: datetime | None = None) -> dict:
        """返回当日统计快照副本；修改返回值不影响内部存储。"""
        current = datetime.now() if now is None else now
        key = self._day_key(current)
        with self._lock:
            day = self._days.get(key)
            return _clone_day(day if isinstance(day, dict) else _empty_day())

    def summary_text(self, *, now: datetime | None = None) -> str:
        """返回简洁中文今日战报。"""
        return format_daily_summary(self.today(now=now))
