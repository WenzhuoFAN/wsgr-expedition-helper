"""截图与日志的自动保留策略（默认保留 24 小时）。纯标准库实现。

- prune_shots：删除 logs/shots 下过期的 .png 截图；
- prune_log_file：按行首时间戳裁剪 wsgr.log（多进程间用 flock 互斥，原子替换）；
- prune_stdout_log：原地清空 gui-stdout.log（启动器以 O_APPEND 持有其描述符，不能替换文件）；
- RetentionFileHandler：写日志时按间隔自动裁剪的 FileHandler；
- cleanup_logs：一次性清理以上全部。
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # 非 POSIX 平台：退化为不加锁
    fcntl = None

DEFAULT_RETENTION_HOURS = 24.0
KEEP_ALL_HOURS = 100 * 365 * 24.0  # 一百年，等于不清理
MAX_STDOUT_LOG_BYTES = 1_048_576  # 1 MB
LOCK_FILE_NAME = ".wsgr-log.lock"

_STD_TS = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:,(\d{3}))?")
_LEGACY_TS = re.compile(r"^(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})")


# ----- 配置 -----
def parse_retention_hours(value, default: float = DEFAULT_RETENTION_HOURS) -> float:
    """校验保留小时数：必须是有限正数。None 返回默认值；无效时抛 ValueError。"""
    if value is None:
        return float(default)
    if isinstance(value, bool):
        raise ValueError("retention_hours 必须是正数（小时）")
    try:
        hours = float(value)
    except (TypeError, ValueError):
        raise ValueError("retention_hours 必须是正数（小时）") from None
    if not math.isfinite(hours) or hours <= 0:
        raise ValueError("retention_hours 必须是大于 0 的有限数（小时）")
    return hours


def load_retention_hours(config_path: Path, default: float = DEFAULT_RETENTION_HOURS) -> float:
    """从 config.json 读取 retention_hours；没有这个文件或没写这一项时用默认值。

    文件写坏了就不知道用户想保留多久，先什么都不删，等他改好再说。
    """
    try:
        cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
        return parse_retention_hours(cfg.get("retention_hours"), default)
    except FileNotFoundError:
        return float(default)
    except (OSError, ValueError, AttributeError):
        return KEEP_ALL_HOURS


# ----- 截图 -----
def prune_shots(shots_dir: Path, max_age_hours: float = DEFAULT_RETENTION_HOURS, *,
                now: float | None = None) -> int:
    """删除 shots_dir 下（不递归）修改时间早于保留期的 .png 普通文件，返回删除数量。"""
    current = time.time() if now is None else float(now)
    cutoff = current - float(max_age_hours) * 3600
    try:
        it = os.scandir(shots_dir)
    except OSError:  # 不存在或不是目录
        return 0
    removed = 0
    with it:
        for entry in it:
            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                if not entry.name.lower().endswith(".png"):
                    continue
                if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                    os.unlink(entry.path)
                    removed += 1
            except OSError:
                continue
    return removed


# ----- wsgr.log -----
class _FileLock:
    """对同目录锁文件加 flock 排他锁，防止 GUI / CLI 多进程同时裁剪。"""

    def __init__(self, directory: Path):
        self.path = Path(directory) / LOCK_FILE_NAME
        self.fd: int | None = None

    def __enter__(self):
        if fcntl is None:
            return self
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            self.fd = None  # 无法创建锁文件时不加锁继续
            return self
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        except OSError:
            os.close(self.fd)
            self.fd = None
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


def _safe_datetime(year, month, day, hour, minute, second, micro=0) -> datetime | None:
    try:
        return datetime(year, month, day, hour, minute, second, micro)
    except ValueError:
        return None


def _parse_line_time(line: str, now: datetime) -> datetime | None:
    m = _STD_TS.match(line)
    if m:
        ms = int(m.group(7)) * 1000 if m.group(7) else 0
        return _safe_datetime(*(int(g) for g in m.groups()[:6]), ms)
    m = _LEGACY_TS.match(line)
    if not m:
        return None
    month, day, hour, minute, second = (int(g) for g in m.groups())
    if _safe_datetime(2000, month, day, hour, minute, second) is None:  # 2000 是闰年
        return None  # 月/日/时间本身无效，不当作时间戳
    limit = now + timedelta(days=1)
    # 从今年往前找第一个合法且不晚于「现在 + 1 天」的年份（2 月 29 日会落到最近的闰年）
    for year in range(now.year, now.year - 9, -1):
        dt = _safe_datetime(year, month, day, hour, minute, second)
        if dt is not None and (year < now.year or dt <= limit):
            return dt
    return None


def _filter_lines(lines: list[str], cutoff: datetime, now: datetime) -> tuple[list[str], int]:
    kept: list[str] = []
    dropped = 0
    leading: list[str] = []  # 文件开头、首条带时间戳记录之前的孤立行
    keep: bool | None = None
    for line in lines:
        ts = _parse_line_time(line, now)
        if ts is not None:
            keep = ts >= cutoff
            if leading:
                if keep:
                    kept.extend(leading)
                else:
                    dropped += len(leading)
                leading = []
        elif keep is None:
            leading.append(line)
            continue
        if keep:
            kept.append(line)
        else:
            dropped += 1
    kept.extend(leading)  # 全文没有任何时间戳：保留
    return kept, dropped


def prune_log_file(log_path: Path, max_age_hours: float = DEFAULT_RETENTION_HOURS, *,
                   now: datetime | None = None) -> int:
    """删除日志中早于保留期的记录（续行随所属记录处理），返回丢弃的行数。"""
    log_path = Path(log_path)
    if log_path.is_symlink() or not log_path.is_file():
        return 0
    now = datetime.now() if now is None else now
    cutoff = now - timedelta(hours=float(max_age_hours))
    with _FileLock(log_path.parent):
        try:
            data = log_path.read_bytes()
        except FileNotFoundError:
            return 0
        text = data.decode("utf-8", errors="surrogateescape")
        kept, dropped = _filter_lines(text.splitlines(keepends=True), cutoff, now)
        if not dropped:
            return 0
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=log_path.parent, prefix=".wsgr-log-", suffix=".tmp", delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write("".join(kept).encode("utf-8", errors="surrogateescape"))
                tmp.flush()
                os.fsync(tmp.fileno())
            try:
                os.chmod(tmp_path, log_path.stat().st_mode & 0o777)
            except OSError:
                pass
            os.replace(tmp_path, log_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    return dropped


# ----- gui-stdout.log -----
def prune_stdout_log(log_path: Path, max_age_hours: float = DEFAULT_RETENTION_HOURS, *,
                     max_bytes: int = MAX_STDOUT_LOG_BYTES, now: float | None = None) -> bool:
    """过期或超过 max_bytes 时原地清空（truncate），返回是否清空。

    原生启动器以 O_APPEND 持有该文件的描述符，绝不能用 os.replace 替换，
    否则启动器会继续写入已脱离目录的旧 inode。
    """
    log_path = Path(log_path)
    try:
        st = log_path.lstat()
    except OSError:
        return False
    if log_path.is_symlink() or not log_path.is_file() or st.st_size == 0:
        return False
    current = time.time() if now is None else float(now)
    if not (st.st_mtime < current - float(max_age_hours) * 3600 or st.st_size > max_bytes):
        return False
    try:
        with open(log_path, "r+b") as f:
            f.truncate(0)
    except OSError:
        return False
    return True


# ----- logging handler -----
class RetentionFileHandler(logging.FileHandler):
    """启动时及之后每隔 prune_interval_seconds 自动裁剪过期记录的 FileHandler。"""

    def __init__(self, filename, max_age_hours: float = DEFAULT_RETENTION_HOURS,
                 prune_interval_seconds: float = 3600.0, encoding: str = "utf-8"):
        self.max_age_hours = float(max_age_hours)
        self.prune_interval_seconds = float(prune_interval_seconds)
        try:
            prune_log_file(Path(os.path.abspath(os.fspath(filename))), self.max_age_hours)
        except Exception as exc:  # 裁剪失败不阻断启动
            _warn(f"清理日志失败：{exc}")
        super().__init__(filename, mode="a", encoding=encoding)
        self._last_prune = time.monotonic()

    def prune_now(self, now: datetime | None = None) -> int:
        """关闭文件 → 裁剪 → 重新打开；任何异常都不会让日志系统崩溃。返回丢弃行数。"""
        dropped = 0
        with self.lock:
            try:
                stream, self.stream = self.stream, None
                if stream is not None:
                    try:
                        stream.flush()
                    finally:
                        stream.close()
                dropped = prune_log_file(Path(self.baseFilename), self.max_age_hours, now=now)
            except Exception as exc:
                _warn(f"清理日志失败：{exc}")
                dropped = 0
            finally:
                self._last_prune = time.monotonic()
                try:
                    self.stream = self._open()
                except OSError:
                    self.stream = None  # 下次 emit 时 FileHandler 会自动重开
        return dropped

    def _reopen_if_replaced(self):
        """其他进程裁剪（替换）了日志文件时，改为写入新文件。"""
        if self.stream is None:
            return
        try:
            disk = os.stat(self.baseFilename)
            mine = os.fstat(self.stream.fileno())
        except OSError:
            disk = mine = None
        if disk is None or (disk.st_dev, disk.st_ino) != (mine.st_dev, mine.st_ino):
            stream, self.stream = self.stream, None
            try:
                stream.flush()
                stream.close()
            except Exception:
                pass
            try:
                self.stream = self._open()
            except OSError:
                self.stream = None

    def emit(self, record):
        try:
            if (self.prune_interval_seconds > 0
                    and time.monotonic() - self._last_prune >= self.prune_interval_seconds):
                self.prune_now()
            else:
                self._reopen_if_replaced()
        except Exception:
            pass
        super().emit(record)


def _warn(message: str):
    try:
        sys.stderr.write(f"[wsgr retention] {message}\n")
    except Exception:
        pass


def _find_retention_handler(path: Path) -> RetentionFileHandler | None:
    target = os.path.abspath(path)
    loggers = [logging.getLogger()] + [
        lg for lg in list(logging.Logger.manager.loggerDict.values()) if isinstance(lg, logging.Logger)]
    for lg in loggers:
        for h in list(lg.handlers):
            if isinstance(h, RetentionFileHandler) and os.path.abspath(h.baseFilename) == target:
                return h
    return None


def cleanup_logs(base_dir: Path, max_age_hours: float = DEFAULT_RETENTION_HOURS, *,
                 now: float | None = None) -> dict:
    """一次性清理 logs/shots、logs/gui-stdout.log 与 logs/wsgr.log。不抛异常。"""
    logs_dir = Path(base_dir) / "logs"
    stats = {"shots_removed": 0, "stdout_truncated": False, "log_lines_dropped": 0, "errors": []}
    try:
        stats["shots_removed"] = prune_shots(logs_dir / "shots", max_age_hours, now=now)
    except Exception as exc:
        stats["errors"].append(f"shots: {exc}")
    try:
        stats["stdout_truncated"] = prune_stdout_log(logs_dir / "gui-stdout.log", max_age_hours, now=now)
    except Exception as exc:
        stats["errors"].append(f"gui-stdout.log: {exc}")
    log_path = logs_dir / "wsgr.log"
    now_dt = None if now is None else datetime.fromtimestamp(now)
    try:
        handler = _find_retention_handler(log_path)
        if handler is not None:
            handler.max_age_hours = float(max_age_hours)
            stats["log_lines_dropped"] = handler.prune_now(now_dt)
        else:
            stats["log_lines_dropped"] = prune_log_file(log_path, max_age_hours, now=now_dt)
    except Exception as exc:
        stats["errors"].append(f"wsgr.log: {exc}")
    return stats
