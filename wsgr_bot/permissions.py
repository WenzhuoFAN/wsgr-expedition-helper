"""macOS 权限预检与显式申请。预检只读，系统弹窗仅由申请接口触发。"""
from __future__ import annotations

import ctypes
from functools import lru_cache
from typing import Callable

import Quartz


@lru_cache(maxsize=1)
def _ax_check():
    # 只缓存函数指针，不能缓存授权结果。
    library = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    check = library.AXIsProcessTrusted
    check.argtypes = ()
    check.restype = ctypes.c_bool
    return check


def _probe(check: Callable[[], bool]) -> bool | None:
    try:
        value = check()
    except Exception:
        return None
    return value if isinstance(value, bool) else None


def screen_status() -> dict[str, bool | None]:
    return {"屏幕录制": _probe(lambda: Quartz.CGPreflightScreenCaptureAccess())}


def input_status() -> dict[str, bool | None]:
    return {
        "辅助功能": _probe(lambda: _ax_check()()),
        "模拟输入": _probe(lambda: Quartz.CGPreflightPostEventAccess()),
    }


def all_status() -> dict[str, bool | None]:
    """只读复查当前进程的三项权限。"""
    return screen_status() | input_status()


def _request_screen() -> bool | None:
    return _probe(lambda: Quartz.CGRequestScreenCaptureAccess())


def _prompt_accessibility() -> bool:
    import ApplicationServices

    return ApplicationServices.AXIsProcessTrustedWithOptions({
        ApplicationServices.kAXTrustedCheckOptionPrompt: True,
    })


def _request_input(status: dict[str, bool | None]) -> None:
    if status["辅助功能"] is not True:
        _probe(_prompt_accessibility)
    if status["模拟输入"] is not True:
        _probe(lambda: Quartz.CGRequestPostEventAccess())


def request_screen_access() -> bool | None:
    """仅响应用户操作，申请缺失的屏幕录制权限并复查。"""
    if screen_status()["屏幕录制"] is True:
        return True
    result = _request_screen()
    status = screen_status()["屏幕录制"]
    return status if result is not None else None


def request_input_access() -> dict[str, bool | None]:
    """仅响应用户操作，申请缺失的辅助功能或模拟输入权限并复查。"""
    _request_input(input_status())
    return input_status()


def request_missing_permissions() -> dict:
    """仅响应用户操作，尝试申请所有未确认的权限并返回复查结果。"""
    status = all_status()
    requested = [name for name, allowed in status.items() if allowed is not True]
    if requested:
        if "屏幕录制" in requested:
            _request_screen()
        _request_input(status)
        status = all_status()

    missing = [name for name, allowed in status.items() if allowed is not True]
    privacy_panes = {
        "屏幕录制": "Privacy_ScreenCapture",
        "辅助功能": "Privacy_Accessibility",
        "模拟输入": "Privacy_Accessibility",
    }
    only_post_event_stale = (
        status.get("辅助功能") is True and status.get("模拟输入") is False
    )
    pane_missing = [
        name for name in missing
        if not (only_post_event_stale and name == "模拟输入")
    ]
    restart_needed = (
        ("屏幕录制" in requested and "屏幕录制" in missing)
        or only_post_event_stale
    )
    return {
        "requested": requested,
        "status": status,
        "missing": missing,
        "panes": list(dict.fromkeys(privacy_panes[name] for name in pane_missing)),
        "needs_restart_hint": restart_needed,
    }


def describe(status: dict[str, bool | None]) -> str:
    return "，".join(f"{name} " + {True: "已授权", False: "未授权", None: "未知"}[value]
                    for name, value in status.items())


def require(status: dict[str, bool | None], *, include_all=False) -> None:
    blocked = {name: value for name, value in status.items() if value is not True}
    if not blocked:
        return
    panes = []
    if "屏幕录制" in blocked:
        panes.append("录屏与系统录音")
    if "辅助功能" in blocked or "模拟输入" in blocked:
        panes.append("辅助功能")
    report = "当前脚本进程  " + describe(status) if include_all else describe(blocked)
    raise PermissionError(
        f"{report}。请到「系统设置 → 隐私与安全性」的「{'」「'.join(panes)}」里打开「远征助手」的开关，"
        "再退出并重新打开软件（用命令行运行时，要打开的是终端的开关）。"
    )
