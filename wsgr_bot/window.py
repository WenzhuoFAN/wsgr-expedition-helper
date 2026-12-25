"""定位游戏窗口、截图。"""
from __future__ import annotations

import os
import plistlib
import subprocess
import tempfile
from dataclasses import dataclass

import cv2
import numpy as np
import Quartz
from . import permissions


@dataclass
class GameWindow:
    window_id: int
    pid: int
    x: float  # 屏幕坐标（点），左上角原点
    y: float
    width: float
    height: float


def _bundle_id_of_pid(pid: int) -> str | None:
    try:
        exe = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return None
    # .../R.app/R  ->  .../R.app/Info.plist（iPad App 的包内结构是扁平的）
    app_dir = os.path.dirname(exe)
    for plist in (os.path.join(app_dir, "Info.plist"),
                  os.path.join(app_dir, "..", "Info.plist")):
        try:
            with open(plist, "rb") as f:
                return plistlib.load(f).get("CFBundleIdentifier")
        except Exception:
            continue
    return None


def find_game_window(bundle_id: str) -> GameWindow | None:
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    infos = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    cache: dict[int, str | None] = {}
    best = None
    for w in infos:
        if w.get("kCGWindowLayer") != 0:
            continue
        pid = int(w["kCGWindowOwnerPID"])
        if pid not in cache:
            cache[pid] = _bundle_id_of_pid(pid)
        if cache[pid] != bundle_id:
            continue
        b = w["kCGWindowBounds"]
        gw = GameWindow(int(w["kCGWindowNumber"]), pid, float(b["X"]), float(b["Y"]),
                        float(b["Width"]), float(b["Height"]))
        if best is None or gw.width * gw.height > best.width * best.height:
            best = gw
    return best


class CaptureError(RuntimeError):
    """截不到图，或者要点的位置不对。blocker：要点的位置被谁的窗口挡住了，不是这个原因时为空。"""

    def __init__(self, message: str = "", *, blocker: str = ""):
        super().__init__(message)
        self.blocker = blocker


# 系统常驻的全屏透明覆盖层（程序坞、菜单栏、通知中心容器等），不会拦截对普通窗口的点击
_OVERLAY_BUNDLES = {
    "com.apple.dock",
    "com.apple.WindowManager",
    "com.apple.controlcenter",
    "com.apple.notificationcenterui",
}
_OVERLAY_OWNERS = {"Window Server", "WindowServer"}
# 第三方桌面助手的无标题高层全屏透明装饰/边框覆盖层（仅跳过无标题且 layer>=100 的穿透层，仍拦截可见交互弹窗）
_PASSTHROUGH_OVERLAY_BUNDLES = {"com.openai.sky.dive"}


# 系统用这些程序弹出权限、密码一类的对话框，名字用户看不懂
_SYSTEM_DIALOG_OWNERS = {"UserNotificationCenter", "universalAccessAuthWarn", "SecurityAgent", "CoreServicesUIAgent"}


def _is_system_overlay(info, cache: dict) -> bool:
    layer = info.get("kCGWindowLayer", 0)
    if layer == 0:
        return False
    if info.get("kCGWindowOwnerName") in _OVERLAY_OWNERS:
        return True
    pid = int(info["kCGWindowOwnerPID"])
    if pid not in cache:
        cache[pid] = _bundle_id_of_pid(pid)
    bundle = cache[pid]
    if bundle in _OVERLAY_BUNDLES:
        return True
    if bundle in _PASSTHROUGH_OVERLAY_BUNDLES and layer >= 100 and not (info.get("kCGWindowName") or "").strip():
        return True
    return False


def on_screen(x: float, y: float) -> bool:
    return bool(Quartz.CGGetDisplaysWithPoint((x, y), 1, None, None)[2])


def verify_target(win: GameWindow, x: float, y: float) -> None:
    """核实坐标在屏幕上，并且按窗口从前往后的顺序仍属于刚截取的窗口。"""
    if not on_screen(x, y):
        raise CaptureError("要点的按钮在屏幕外面，请把整个游戏窗口移到屏幕里。")
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    cache: dict = {}
    for info in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if info.get("kCGWindowAlpha", 1) == 0 or _is_system_overlay(info, cache):
            continue
        bounds = info["kCGWindowBounds"]
        left, top, width, height = (float(bounds[k]) for k in ("X", "Y", "Width", "Height"))
        if left <= x < left + width and top <= y < top + height:
            if info["kCGWindowNumber"] != win.window_id or info["kCGWindowOwnerPID"] != win.pid:
                owner = info.get("kCGWindowOwnerName") or f"PID {info.get('kCGWindowOwnerPID')}"
                title = info.get("kCGWindowName") or ""
                layer = info.get("kCGWindowLayer", 0)
                detail = f"{owner}" + (f"（{title}）" if title else "") + f" [layer={layer}]"
                raise CaptureError(f"目标位置被其他窗口遮挡（{detail}），已取消点击。",
                                   blocker="系统对话框" if owner in _SYSTEM_DIALOG_OWNERS else f"「{owner}」的窗口")
            if (left, top, width, height) != (win.x, win.y, win.width, win.height):
                raise CaptureError("窗口位置或大小已变化，请重新截图。")
            return
    raise CaptureError("目标窗口已不可见，已取消点击。")


def capture(win: GameWindow | None) -> tuple[np.ndarray, float]:
    """截取窗口（即使被遮挡也可以），返回 BGR 图像和 像素/点 比例。"""
    if not win or win.width <= 0 or win.height <= 0:
        raise CaptureError("未找到有效的游戏窗口，请确认游戏已打开且没有最小化。")
    permissions.require(permissions.screen_status())
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        try:
            r = subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l", str(win.window_id), path],
                               capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CaptureError(f"截图命令未完成：{exc}") from exc
        if r.returncode != 0:
            permissions.require(permissions.screen_status())
            raise CaptureError(f"窗口截图失败（退出码 {r.returncode}） {r.stderr.strip()}")
        img = cv2.imread(path)
        if img is None:
            raise CaptureError("截图文件为空或无法解码，请检查窗口是否仍然可见。")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    scale = img.shape[1] / win.width
    return img, scale
