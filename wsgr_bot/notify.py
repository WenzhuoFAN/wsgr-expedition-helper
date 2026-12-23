"""桌面与 Webhook（Bark 等）通知模块。纯标准库实现。

对外接口：
- validate_webhook_url：校验 Webhook 地址，空地址表示未启用；
- mask_url：脱敏 Webhook 地址，日志与摘要中只保留协议、主机和端口；
- Notifier：统一的 macOS / Webhook 通知发送器，支持冷却去重与异步发送。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

__all__ = ["Notifier", "mask_url", "validate_webhook_url"]

DEFAULT_COOLDOWN_SEC = 1800.0
DEFAULT_TIMEOUT_SEC = 5.0

_MACOS_SCRIPT = (
    "on run argv\n"
    "  display notification (item 2 of argv) with title (item 1 of argv)\n"
    "end run"
)
_MACOS_BIN = "/usr/bin/osascript"

_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_NUMERIC_HOST_RE = re.compile(r"[0-9.]+\Z")
_CONTENT_TYPE = "application/json; charset=utf-8"


def _has_illegal_chars(text: str) -> bool:
    """是否包含空白、换行、控制字符或格式字符。"""
    for ch in text:
        if ch.isspace():
            return True
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            return True
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            return True
    return False


def _is_valid_hostname(host: str) -> bool:
    """校验主机名：支持域名（含 IDN）、IPv4 和 IPv6 字面量。"""
    if not host:
        return False
    if host.endswith("."):
        host = host[:-1]
    if not host or len(host) > 253 or _has_illegal_chars(host):
        return False

    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return False
        return True

    if _NUMERIC_HOST_RE.fullmatch(host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            return False
        return True

    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    if not ascii_host or len(ascii_host) > 253:
        return False
    labels = ascii_host.split(".")
    return all(label and _LABEL_RE.fullmatch(label) for label in labels)


def validate_webhook_url(url: str) -> "tuple[bool, str]":
    """校验 Webhook 地址，返回 ``(是否有效, 原因)``。

    去除首尾空白后为空表示未启用，返回 ``(True, "")``；
    非空地址必须是带合法主机名的 http/https URL，且不能包含空白或控制字符。
    """
    if url is None:
        return True, ""
    if not isinstance(url, str):
        return False, "URL 必须是字符串"
    text = url.strip()
    if not text:
        return True, ""
    if _has_illegal_chars(text):
        return False, "URL 不能包含空白或控制字符"

    try:
        parts = urlsplit(text)
    except ValueError:
        return False, "URL 格式无效"

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return False, "仅支持 http 或 https 协议"

    try:
        host = parts.hostname
    except ValueError:
        return False, "主机名无效"
    if not host:
        return False, "缺少主机名"

    try:
        parts.port
    except ValueError:
        return False, "端口无效"

    if not _is_valid_hostname(host):
        return False, "主机名无效"
    return True, ""


def mask_url(url: str) -> str:
    """脱敏 URL：只保留协议、主机和端口，路径、参数与认证信息一律隐藏。"""
    if not isinstance(url, str):
        return ""
    text = url.strip()
    if not text:
        return ""
    if _has_illegal_chars(text):
        return "***"

    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        host = parts.hostname
        if scheme not in ("http", "https") or not host:
            return "***"
        host_display = f"[{host}]" if ":" in host else host
        try:
            port = parts.port
        except ValueError:
            return "***"
    except ValueError:
        return "***"

    if port is not None:
        host_display = f"{host_display}:{port}"
    return f"{scheme}://{host_display}/***"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """拒绝一切 HTTP 3xx 跳转，避免 Webhook 被重定向到非预期地址。"""

    def _reject(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(
            req.full_url, code, "通知 Webhook 禁止 HTTP 重定向", headers, fp)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._reject(req, fp, code, msg, headers)

    def http_error_301(self, req, fp, code, msg, headers):
        self._reject(req, fp, code, msg, headers)

    def http_error_302(self, req, fp, code, msg, headers):
        self._reject(req, fp, code, msg, headers)

    def http_error_303(self, req, fp, code, msg, headers):
        self._reject(req, fp, code, msg, headers)

    def http_error_307(self, req, fp, code, msg, headers):
        self._reject(req, fp, code, msg, headers)

    def http_error_308(self, req, fp, code, msg, headers):
        self._reject(req, fp, code, msg, headers)


def _parse_bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "y"):
            return True
        if text in ("0", "false", "no", "off", "n", ""):
            return False
        return default
    return bool(value)


def _parse_nonneg_float(value, default: float) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(number) or number < 0:
        return float(default)
    return number


def _to_text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _secret_fragments(url: str) -> "list[str]":
    """提取 URL 中不应出现在日志里的路径、参数与认证片段。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return []
    fragments = set()
    for value in (
        parts.path,
        parts.query,
        parts.fragment,
        parts.username,
        parts.password,
    ):
        if not value:
            continue
        for candidate in (value, unquote(value)):
            for piece in re.split(r"[/=&?#]+", candidate):
                if len(piece) >= 4:
                    fragments.add(piece)
            if len(candidate) >= 3:
                fragments.add(candidate)
    return sorted(fragments, key=len, reverse=True)


class Notifier:
    """统一通知发送器，线程安全，异常不会抛给调用方。"""

    def __init__(
        self,
        *,
        macos_enabled: bool = True,
        webhook_url: str = "",
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        logger=None,
        runner=None,
        opener=None,
        clock=None,
    ):
        self._macos_enabled = _parse_bool(macos_enabled, True)
        self._webhook_url = _to_text(webhook_url).strip()
        self._cooldown_sec = _parse_nonneg_float(cooldown_sec, DEFAULT_COOLDOWN_SEC)
        timeout = _parse_nonneg_float(timeout_sec, DEFAULT_TIMEOUT_SEC)
        self._timeout_sec = timeout if timeout > 0 else DEFAULT_TIMEOUT_SEC
        self._logger = logger if logger is not None else logging.getLogger(
            "wsgr_bot.notify")
        self._runner = runner if runner is not None else subprocess.run
        self._opener = (
            opener if opener is not None
            else urllib.request.build_opener(_NoRedirectHandler())
        )
        self._clock = clock if clock is not None else time.monotonic

        self._lock = threading.Lock()
        self._last_sent: "dict[str, float]" = {}
        self._webhook_secrets = _secret_fragments(self._webhook_url)

        url_ok, url_error = validate_webhook_url(self._webhook_url)
        self._webhook_valid = bool(self._webhook_url) and url_ok
        self._webhook_error = url_error if self._webhook_url else ""
        if self._webhook_url and not self._webhook_valid:
            self._log(
                "warning",
                "Webhook 地址无效，已忽略（%s）：%s",
                mask_url(self._webhook_url),
                self._webhook_error,
            )

    @classmethod
    def from_config(cls, cfg: dict, logger=None) -> "Notifier":
        """从配置字典的 ``notifications`` 段构造 Notifier。"""
        root = cfg if isinstance(cfg, Mapping) else {}
        section = root.get("notifications") or {}
        if not isinstance(section, Mapping):
            section = {}

        macos_enabled = _parse_bool(section.get("macos_enabled", True), True)
        webhook_url = section.get("webhook_url", "")
        webhook_url = "" if webhook_url is None else _to_text(webhook_url)
        cooldown_sec = _parse_nonneg_float(
            section.get("cooldown_sec", DEFAULT_COOLDOWN_SEC),
            DEFAULT_COOLDOWN_SEC,
        )
        return cls(
            macos_enabled=macos_enabled,
            webhook_url=webhook_url,
            cooldown_sec=cooldown_sec,
            logger=logger,
        )

    # ----- 只读配置属性 -----
    @property
    def macos_enabled(self) -> bool:
        return self._macos_enabled

    @property
    def webhook_url(self) -> str:
        return self._webhook_url

    @property
    def cooldown_sec(self) -> float:
        return self._cooldown_sec

    @property
    def timeout_sec(self) -> float:
        return self._timeout_sec

    # ----- 对外接口 -----
    def notify(
        self,
        title: str,
        message: str,
        *,
        level: str = "info",
        dedup_key: "str | None" = None,
        cooldown_sec: "float | None" = None,
        sync: bool = False,
    ) -> bool:
        """发送通知。返回是否已发送（同步时为是否至少一个通道成功）。"""
        try:
            title_text = _to_text(title)
            message_text = _to_text(message)
            level_text = _to_text(level) or "info"
        except Exception as exc:
            self._log(
                "error", "通知内容无效：%s", self._describe_exception(exc))
            return False

        try:
            with self._lock:
                has_dedup = dedup_key is not None and dedup_key != ""
                cooldown = (
                    self._cooldown_sec if cooldown_sec is None
                    else _parse_nonneg_float(cooldown_sec, self._cooldown_sec)
                )
                if has_dedup:
                    now = self._clock()
                    last = self._last_sent.get(dedup_key)
                    if last is not None and (now - last) < cooldown:
                        return False
                if not self._has_channel():
                    return False
                if has_dedup:
                    self._last_sent[dedup_key] = now
        except Exception as exc:
            self._log(
                "error", "通知去重检查失败：%s", self._describe_exception(exc))
            return False

        if sync:
            try:
                return self._send_all(title_text, message_text, level_text)
            except Exception as exc:
                self._log(
                    "error", "通知发送失败：%s", self._describe_exception(exc))
                return False

        try:
            worker = threading.Thread(
                target=self._async_send,
                args=(title_text, message_text, level_text),
                name="wsgr-notify",
                daemon=True,
            )
            worker.start()
        except Exception as exc:
            self._log(
                "error", "启动通知线程失败：%s", self._describe_exception(exc))
            return False
        return True

    def send_test(self) -> "tuple[bool, str]":
        """同步向已启用通道发送测试通知（不走去重），返回 (是否成功, 摘要)。"""
        try:
            return self._send_test()
        except Exception as exc:
            self._log(
                "error", "发送测试通知失败：%s", self._describe_exception(exc))
            return False, "发送测试通知失败：发生内部异常"

    def _send_test(self) -> "tuple[bool, str]":
        title = "远征助手测试通知"
        message = "这是一条测试通知，用于验证通知通道是否可用。"
        parts = []
        any_success = False
        any_channel = False

        if self._macos_enabled:
            any_channel = True
            if self._send_macos(title, message):
                any_success = True
                parts.append("macOS 通知：成功")
            else:
                parts.append("macOS 通知：失败")

        if self._webhook_valid:
            any_channel = True
            masked = mask_url(self._webhook_url)
            if self._send_webhook(title, message, "info"):
                any_success = True
                parts.append(f"Webhook 通知（{masked}）：成功")
            else:
                parts.append(f"Webhook 通知（{masked}）：失败")

        if not any_channel:
            if self._webhook_url and not self._webhook_valid:
                return (
                    False,
                    "未发送测试通知：Webhook 地址无效"
                    f"（{mask_url(self._webhook_url)}：{self._webhook_error}）",
                )
            return False, "未发送测试通知：未启用任何通知通道"

        summary = "；".join(parts)
        if any_success:
            return True, f"测试通知发送成功：{summary}"
        return False, f"测试通知发送失败：{summary}"

    def clear_dedup(self, prefix: "str | None" = None) -> None:
        """清除全部去重记录，或仅清除以 prefix 开头的记录。"""
        with self._lock:
            if prefix is None:
                self._last_sent.clear()
            else:
                for key in [k for k in self._last_sent if k.startswith(prefix)]:
                    del self._last_sent[key]

    # ----- 内部实现 -----
    def _has_channel(self) -> bool:
        return self._macos_enabled or self._webhook_valid

    def _async_send(self, title: str, message: str, level: str) -> None:
        try:
            self._send_all(title, message, level)
        except Exception as exc:
            self._log(
                "error", "异步通知发送失败：%s", self._describe_exception(exc))

    def _send_all(self, title: str, message: str, level: str) -> bool:
        success = False
        if self._macos_enabled:
            if self._send_macos(title, message):
                success = True
        if self._webhook_valid:
            if self._send_webhook(title, message, level):
                success = True
        return success

    def _macos_command(self, title: str, message: str) -> "list[str]":
        return [_MACOS_BIN, "-e", _MACOS_SCRIPT, "--", title, message]

    def _send_macos(self, title: str, message: str) -> bool:
        try:
            command = self._macos_command(title, message)
            result = self._runner(command, timeout=self._timeout_sec)
            if isinstance(result, int) and not isinstance(result, bool):
                returncode = result
            else:
                returncode = getattr(result, "returncode", 0)
            if (isinstance(returncode, int)
                    and not isinstance(returncode, bool)
                    and returncode != 0):
                raise RuntimeError(f"osascript 退出码 {returncode}")
            return True
        except Exception as exc:
            self._log(
                "error", "macOS 通知发送失败：%s", self._describe_exception(exc))
            return False

    def _send_webhook(self, title: str, message: str, level: str) -> bool:
        url = self._webhook_url
        masked = "***"
        try:
            masked = mask_url(url)
            payload = {
                "title": title,
                "body": message,
                "text": f"{title}: {message}",
                "content": message,
                "level": level,
            }
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request = urllib.request.Request(
                url,
                data=data,
                headers={"Content-Type": _CONTENT_TYPE},
                method="POST",
            )
            open_fn = getattr(self._opener, "open", None)
            if not callable(open_fn):
                open_fn = self._opener
            if not callable(open_fn):
                raise TypeError("opener 不支持 open() 调用")
            response = open_fn(request, timeout=self._timeout_sec)
            try:
                status = getattr(response, "status", None)
                if status is None:
                    status = getattr(response, "code", None)
                if status is None:
                    status = getattr(response, "status_code", None)
                if (isinstance(status, int) and not isinstance(status, bool)
                        and not 200 <= status < 300):
                    raise RuntimeError(f"Webhook 返回 HTTP {status}")
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
            return True
        except Exception as exc:
            self._log(
                "error",
                "Webhook 通知发送失败（%s）：%s",
                masked,
                self._describe_exception(exc),
            )
            return False

    def _describe_exception(self, exc: BaseException) -> str:
        """生成异常描述，确保其中出现的 Webhook 地址已脱敏。"""
        try:
            text = f"{type(exc).__name__}: {exc}"
        except Exception:
            text = type(exc).__name__
        if self._webhook_url:
            text = text.replace(self._webhook_url, mask_url(self._webhook_url))
        for secret in self._webhook_secrets:
            text = text.replace(secret, "***")
        return _mask_urls_in_text(text)

    def _log(self, level: str, message: str, *args) -> None:
        try:
            log_fn = getattr(self._logger, level, None)
            if not callable(log_fn):
                log_fn = getattr(self._logger, "error", None)
            if callable(log_fn):
                log_fn(message, *args)
        except Exception:
            pass


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def _mask_urls_in_text(text: str) -> str:
    """把文本中出现的 http(s) 地址统一替换为脱敏形式。"""
    return _URL_IN_TEXT_RE.sub(lambda m: mask_url(m.group(0)), text)
