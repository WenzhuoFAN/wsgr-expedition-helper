"""配置表单与状态文本，可独立于图形界面使用。"""
from __future__ import annotations

import math
import re
import time
from copy import deepcopy
from datetime import datetime, timedelta

from . import notify
from .parse import CHAPTER_EXPEDITIONS, EXPEDITION_REWARDS, norm
from .retention import DEFAULT_RETENTION_HOURS, parse_retention_hours
from .schedule import Schedule, ScheduleError

CHAPTERS = [f"第{number}章" for number in "一二三四五六七八九十"]
FLEETS = [5, 6, 7, 8]
STATE_LABELS = {
    "running": "运行中",
    "sleeping": "等待中",
    "waiting_window": "等待运行时段",
    "blocked": "等待恢复",
    "paused": "已暂停",
    "stopped": "已停止",
    "error": "出错",
}
TIME_OPTIONS = [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]
DEFAULT_START_TIME = "08:00"
DEFAULT_END_TIME = "23:30"
DEFAULT_IDLE_SECONDS = 60
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_NEXT_DAY_PREFIXES = ("次日", "明天")


def _normalize_clock_text(text) -> str:
    return "".join(str(text or "").split()).replace("：", ":")


def _parse_minutes(text: str, *, allow_24: bool = False) -> int | None:
    """把 H:MM / HH:MM 解析为当天分钟数；24:00 仅在 allow_24 时返回 1440。"""
    match = _CLOCK_RE.match(text)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute > 59:
        return None
    if hour == 24 and minute == 0 and allow_24:
        return 24 * 60
    if hour > 23:
        return None
    return hour * 60 + minute


def _fmt_minutes(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def split_window_spec(spec) -> tuple[str, str, bool] | None:
    """把 "08:00-24:00" 之类的时段拆成（开始, 结束, 是否次日）；无法解析返回 None。"""
    if not isinstance(spec, str):
        return None
    parts = spec.replace("：", ":").split("-")
    if len(parts) != 2:
        return None
    start = _parse_minutes(parts[0].strip())
    end = _parse_minutes(parts[1].strip(), allow_24=True)
    if start is None or end is None:
        return None
    if end == 24 * 60:
        return _fmt_minutes(start), "00:00", True
    if end == start:
        return None
    return _fmt_minutes(start), _fmt_minutes(end), end < start


def build_window_spec(start_text: str, end_text: str, next_day: bool) -> str:
    """把开始、结束时间和「次日」选项转换为 schedule 使用的 "HH:MM-HH:MM"。"""
    start_raw = _normalize_clock_text(start_text)
    end_raw = _normalize_clock_text(end_text)
    next_day = bool(next_day)
    for prefix in _NEXT_DAY_PREFIXES:
        if end_raw.startswith(prefix):
            end_raw = end_raw[len(prefix):]
            next_day = True
            break
    if not start_raw:
        raise ValueError("请填写开始时间")
    if not end_raw:
        raise ValueError("请填写结束时间")
    start = _parse_minutes(start_raw)
    if start is None:
        raise ValueError(f"开始时间格式无效：{start_text}（应为 00:00～23:59，如 08:00）")
    end = _parse_minutes(end_raw, allow_24=True)
    if end is None:
        raise ValueError(f"结束时间格式无效：{end_text}（应为 00:00～24:00，如 23:30）")
    start_hhmm = _fmt_minutes(start)
    if next_day:
        if end == 24 * 60:
            raise ValueError("选择次日时结束时间不能为 24:00；如需运行到当天午夜，请填 00:00 并勾选「次日」")
        if end == 0:
            return f"{start_hhmm}-24:00"
        if end >= start:
            raise ValueError("跨日时段的结束时间应早于开始时间，例如 22:00 至次日 02:00")
        return f"{start_hhmm}-{_fmt_minutes(end)}"
    if end == 24 * 60:
        return f"{start_hhmm}-24:00"
    if end <= start:
        raise ValueError("结束时间必须晚于开始时间；如需跨午夜请勾选「次日」")
    return f"{start_hhmm}-{_fmt_minutes(end)}"


def auto_window_spec(start_text: str, end_text: str) -> str:
    """由开始、结束两个时间生成时段；结束不晚于开始时自动算作次日。"""
    start = _parse_minutes(_normalize_clock_text(start_text))
    end = _parse_minutes(_normalize_clock_text(end_text), allow_24=True)
    if start is not None and start == end and start != 0:
        raise ValueError("开始和结束时间不能相同")
    return build_window_spec(start_text, end_text, None not in (start, end) and end <= start)


def fmt_span(minutes: int) -> str:
    hours, minutes = divmod(int(minutes), 60)
    parts = ([f"{hours} 小时"] if hours else []) + ([f"{minutes} 分钟"] if minutes or not hours else [])
    return " ".join(parts)


def describe_window(spec: str) -> str:
    """时段旁的说明，如「共 7 小时」「到次日 02:00，共 4 小时」。"""
    parsed = split_window_spec(spec)
    if parsed is None:
        return ""
    start, end, next_day = parsed
    span = fmt_span((_parse_minutes(end) - _parse_minutes(start)) % (24 * 60) or 24 * 60)
    if not next_day:
        return f"共 {span}"
    return f"到{'当天午夜' if end == '00:00' else f'次日 {end}'}，共 {span}"


def window_pairs(form: dict) -> list[tuple[str, str]]:
    """表单里的全部时段，每段一对（开始, 结束），供界面逐行编辑。认不出的原样列出来，让用户看到并改正。"""
    extra = ((split_window_spec(spec) or (str(spec), ""))[:2] for spec in form["extra_windows"])
    return [(form["start_time"], form["end_time"]), *extra]


def window_fields(pairs: list[tuple[str, str]], *, required: bool) -> dict:
    """把逐行编辑的时段转回表单字段。required=False（全天运行）时，输入无效就返回空，沿用原配置。"""
    try:
        if not pairs:
            raise ValueError("请至少添加一个运行时段")
        specs = [auto_window_spec(start, end) for start, end in pairs]
    except ValueError:
        if required:
            raise
        return {}
    start, end, next_day = split_window_spec(specs[0])
    return {"start_time": start, "end_time": end, "end_next_day": next_day, "extra_windows": specs[1:]}


def known_missions(chapter: str) -> list[str]:
    return list(CHAPTER_EXPEDITIONS.get(chapter, ()))


def mission_hint(chapter: str, name: str) -> tuple[str, bool]:
    """任务名旁的提示：（文字, 是否需要用户核对）。"""
    name = norm(name or "")
    if not name:
        return "请选择或输入任务名", True
    home = next((ch for ch, names in CHAPTER_EXPEDITIONS.items() if name in names), None)
    if home is not None and home != chapter:
        return f"这个任务在{home}", True
    if home is None and chapter in CHAPTER_EXPEDITIONS:
        matches = [mission for mission in CHAPTER_EXPEDITIONS[chapter] if name in norm(mission)]
        if len(matches) == 1:  # 识别时只写任务名的一部分也认得出
            return f"会按「{matches[0]}」识别", False
        return f"{chapter}没有这个任务，请核对", True
    reward = EXPEDITION_REWARDS.get(name)
    if reward is None:
        return "收益以结算画面为准", False
    return "  ".join(f"{label} {amount}" for label, amount in zip("油弹钢铝", reward) if amount), False


def _config_windows(cfg: dict) -> list:
    schedule = cfg.get("schedule")
    windows = schedule.get("windows") if isinstance(schedule, dict) else None
    return list(windows) if isinstance(windows, (list, tuple)) else []


def form_from_config(cfg: dict) -> dict:
    """把配置转成表单。手工改错、又猜不出原意的项目抛出 ValueError，并说明是哪一项。"""
    if not isinstance(cfg, dict):
        raise ValueError("最外层应该是一对花括号 { }")
    try:
        expeditions = {int(expedition["fleet"]): expedition for expedition in cfg.get("expeditions", [])}
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("expeditions 的每一项都要写明 fleet（5～8）") from exc
    rows = []
    for fleet in FLEETS:
        expedition = expeditions.get(fleet, {})
        rows.append({
            "fleet": fleet,
            "enabled": bool(expedition.get("enabled", fleet in expeditions)),
            "chapter": str(expedition.get("chapter") or CHAPTERS[0]),
            "name": str(expedition.get("name") or ""),
        })
    schedule = cfg.get("schedule")
    mode = schedule.get("mode", "always") if isinstance(schedule, dict) else "always"
    if mode not in ("always", "windows"):
        raise ValueError(f"schedule.mode 应为 always 或 windows，现在是 {mode}")
    try:
        delay_min, delay_max = (float(value) for value in cfg.get("collect_delay_minutes", [2, 12]))
    except (TypeError, ValueError) as exc:
        raise ValueError("collect_delay_minutes 应为两个数字，例如 [1, 5]") from exc
    windows = _config_windows(cfg)
    if windows:
        start_time, end_time, end_next_day = split_window_spec(windows[0]) or (str(windows[0]), "", False)
    else:
        start_time, end_time, end_next_day = DEFAULT_START_TIME, DEFAULT_END_TIME, False
    notifications = cfg.get("notifications")
    if not isinstance(notifications, dict):
        notifications = {}
    try:
        retention_hours = parse_retention_hours(cfg.get("retention_hours"))
    except ValueError:
        retention_hours = DEFAULT_RETENTION_HOURS
    try:
        idle_seconds = float(cfg.get("require_user_idle_seconds", DEFAULT_IDLE_SECONDS))
    except (TypeError, ValueError):
        idle_seconds = DEFAULT_IDLE_SECONDS
    return {
        "rows": rows,
        "mode": mode,
        "start_time": start_time,
        "end_time": end_time,
        "end_next_day": end_next_day,
        "extra_windows": list(windows[1:]),
        "delay_min": delay_min,
        "delay_max": delay_max,
        "auto_start_on_launch": bool(cfg.get("auto_start_on_launch", False)),
        "auto_relaunch_game": bool(cfg.get("auto_relaunch_game", False)),
        "background_clicks": bool(cfg.get("background_clicks", True)),
        "minimize_to_menubar": bool(cfg.get("minimize_to_menubar", True)),
        "macos_notify": bool(notifications.get("macos_enabled", True)),
        "webhook_url": str(notifications.get("webhook_url", "") or ""),
        "idle_seconds": idle_seconds,
        "retention_hours": retention_hours,
        "menubar_countdown": bool(cfg.get("menubar_countdown", False)),
    }


def _store_number(cfg: dict, key: str, value: float, default: float):
    """与默认值相同且原配置没写时不落盘，避免把默认值固化进 config.json。"""
    if key in cfg or value != default:
        cfg[key] = int(value) if value == int(value) else value


def config_from_form(form: dict, base_cfg: dict) -> dict:
    cfg = deepcopy(base_cfg)
    cfg.pop("_base_dir", None)
    original_rows = {int(row["fleet"]): row for row in cfg.get("expeditions", [])}
    expeditions = []
    for row in form["rows"]:
        fleet = row["fleet"]
        enabled = bool(row["enabled"])
        name = row["name"].strip()
        if enabled and not name:
            raise ValueError(f"第{fleet}舰队缺少任务名")
        expedition = original_rows.get(fleet, {})
        expedition.update(fleet=fleet, enabled=enabled, chapter=row["chapter"], name=name)
        expeditions.append(expedition)
    if not any(row["enabled"] for row in expeditions):
        raise ValueError("请至少启用一支远征舰队")

    mode = form["mode"]
    base_windows = _config_windows(base_cfg)
    if "start_time" not in form and "windows_text" in form:
        # 兼容旧表单：逗号等分隔的多段时段文本。
        windows = [part.strip() for part in re.split(r"[,，、;；\r\n]", form["windows_text"])]
        windows = [window for window in windows if window]
    else:
        extra = form.get("extra_windows")
        extra = list(base_windows[1:]) if extra is None else list(extra)
        try:
            first = build_window_spec(form.get("start_time", ""), form.get("end_time", ""),
                                      form.get("end_next_day", False))
        except ValueError:
            if mode == "windows":
                raise
            windows = base_windows  # 永久运行时不因时段输入无效而阻断保存
        else:
            windows = [first, *extra]
    schedule = cfg.get("schedule")
    if not isinstance(schedule, dict):
        schedule = cfg["schedule"] = {}
    schedule.update(mode=mode, windows=windows)
    try:
        build_schedule(cfg)
    except ScheduleError as exc:
        raise ValueError(str(exc)) from exc

    delay_error = "回港后延迟收取的分钟数应满足 0 ≤ 最小 ≤ 最大，且为有限数值"
    try:
        delay_min = float(form["delay_min"])
        delay_max = float(form["delay_max"])
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(delay_error) from exc
    if not (0 <= delay_min <= delay_max and math.isfinite(delay_max)):
        raise ValueError(delay_error)

    cfg["expeditions"] = expeditions
    cfg["collect_delay_minutes"] = [delay_min, delay_max]

    for form_key, cfg_key in (
        ("auto_start_on_launch", "auto_start_on_launch"),
        ("auto_relaunch_game", "auto_relaunch_game"),
        ("background_clicks", "background_clicks"),
        ("minimize_to_menubar", "minimize_to_menubar"),
        ("menubar_countdown", "menubar_countdown"),
    ):
        if form_key in form:
            cfg[cfg_key] = bool(form[form_key])
    if "idle_seconds" in form:
        idle_error = "电脑空闲时间应是不小于 0 的秒数"
        try:
            idle_seconds = float(form["idle_seconds"])
        except (ValueError, TypeError) as exc:
            raise ValueError(idle_error) from exc
        if not (idle_seconds >= 0 and math.isfinite(idle_seconds)):
            raise ValueError(idle_error)
        _store_number(cfg, "require_user_idle_seconds", idle_seconds, DEFAULT_IDLE_SECONDS)
    if "retention_hours" in form:
        try:
            retention_hours = parse_retention_hours(form["retention_hours"])
        except ValueError as exc:
            raise ValueError("日志与截图的保留时间应是大于 0 的小时数") from exc
        _store_number(cfg, "retention_hours", retention_hours, DEFAULT_RETENTION_HOURS)
    if "macos_notify" in form or "webhook_url" in form:
        notifications = cfg.get("notifications")
        if not isinstance(notifications, dict):
            notifications = cfg["notifications"] = {}
        if "macos_notify" in form:
            notifications["macos_enabled"] = bool(form["macos_notify"])
        if "webhook_url" in form:
            url = str(form["webhook_url"] or "").strip()
            ok, err = notify.validate_webhook_url(url)
            if not ok:
                raise ValueError(f"Webhook 地址无效：{err}")
            notifications["webhook_url"] = url
    return cfg


def build_schedule(cfg: dict) -> Schedule:
    return Schedule.from_config(cfg.get("schedule", {}))


def fmt_remaining(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def fmt_clock(unix: float | None, *, now: float | None = None, seconds: bool = False) -> str:
    if unix is None:
        return "—"
    when = datetime.fromtimestamp(unix)
    today = (datetime.now() if now is None else datetime.fromtimestamp(now)).date()
    clock = when.strftime("%H:%M:%S" if seconds else "%H:%M")
    if when.date() == today:
        return clock
    if when.date() == today + timedelta(days=1):
        return f"明天 {clock}"
    return f"{when:%m-%d} {clock}"


def format_status_line(state: str, message: str = "", next_check: float | None = None, *,
                       now: float | None = None, dry_run: bool = False) -> str:
    """菜单栏里的一行运行状态。"""
    now = time.time() if now is None else now
    label = STATE_LABELS.get(state, state)
    title = f"{label}（演练模式）" if dry_run else label
    if message and message != label:
        title += f"　{message}"
    if next_check is not None:
        remaining = max(0, next_check - now)
        duration = f"{math.ceil(remaining / 60)} 分钟" if remaining >= 60 else f"{math.ceil(remaining)} 秒"
        action = "自动恢复" if state == "paused" else "下次检查"
        title += f"　{action} {fmt_clock(next_check, now=now, seconds=True)}（还有 {duration}）"
    return title


def describe_row(status_dict: dict, now: float) -> str:
    state = status_dict.get("state")
    if state == "running":
        due_at = status_dict.get("due_at")
        if due_at is not None and due_at <= now:
            return "已回港，等待收取"
        remaining = due_at - now if due_at is not None else status_dict.get("remaining")
        description = f"远征中，剩 {fmt_remaining(remaining)}"
        if due_at is not None:
            description += f"（约 {fmt_clock(due_at, now=now)} 回港）"
        return description
    return {None: "尚未检查", "idle": "空闲，等待派遣", "done": "已回港，等待收取",
            "stuck": "派不出去，需要处理", "uncollected": "收不了，需要处理"}.get(state, "未识别")
