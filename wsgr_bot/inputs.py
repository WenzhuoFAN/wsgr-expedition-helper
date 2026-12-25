"""发送鼠标事件前检查真实权限，按下前核对光标与目标。"""
from __future__ import annotations

from collections.abc import Callable
import math
import random
import subprocess
import threading
import time

import AppKit
import Quartz
from . import permissions


# 谁拿着鼠标：值守的一轮、录制、执行录好的操作，同一时间只能有一个
hands = threading.Lock()
WATCH_HOLD_SECONDS = 0.3  # 按住这么久以上，途中就看着光标：你动了鼠标就松开
_last_post = -math.inf  # 本程序最后一次动鼠标的时刻（human.glide 直接发事件，紧跟着的 click 会更新这里）
_mark: tuple[float, float] | None = None  # 光标应该在的位置：一轮开始时在哪里，之后是本程序最后放下它的地方


def _post(ev):
    global _last_post
    permissions.require(permissions.input_status())
    if ev is None:
        raise RuntimeError("系统未能创建鼠标事件，已停止操作。")
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    _last_post = time.monotonic()


def seconds_since_post() -> float:
    """距离本程序最后一次动鼠标多久；从没动过时为无穷大。"""
    return time.monotonic() - _last_post


def cursor_pos() -> tuple[float, float]:
    event = Quartz.CGEventCreate(None)
    if event is None:
        raise RuntimeError("无法读取光标位置。")
    p = Quartz.CGEventGetLocation(event)
    if not math.isfinite(p.x) or not math.isfinite(p.y):
        raise RuntimeError("系统返回的光标位置无效。")
    return p.x, p.y


def mark_cursor():
    """记下光标现在的位置。之后它不在这里，也不在本程序放下的地方，就是有人动过鼠标。"""
    global _mark
    _mark = cursor_pos()


def cursor_moved() -> bool:
    """有没有别人动过鼠标。系统的空闲时间半秒才更新一次，也不分是谁动的；光标位置是即时的。"""
    return _mark is not None and not near(cursor_pos(), _mark)


class ClickCancelled(RuntimeError):
    """按下鼠标之前就取消了，点击没有发出。"""


class UserMoved(RuntimeError):
    """移动或按住鼠标的途中，用户动了鼠标。按着的已经松开。"""


def near(point, target, distance: float = 1.5) -> bool:
    """按屏幕点比较，默认只容许坐标取整。无效的坐标必须视为不匹配。"""
    return math.dist(point, target) <= distance


def move(x: float, y: float):
    global _mark
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError("光标坐标无效。")
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y),
                                         Quartz.kCGMouseButtonLeft))
    _mark = x, y
    # CGEventPost 没有成功返回值。光标没到位时不能继续点击或滚动。
    for _ in range(5):
        time.sleep(0.025)
        if near(cursor_pos(), (x, y)):
            return
    raise ClickCancelled("光标未到达目标，已停止操作。请检查辅助功能权限和窗口位置。")


def click(x: float, y: float, jitter: float = 3.0, *,
          before_down: Callable[[], None] | None = None):
    x += random.uniform(-jitter, jitter)
    y += random.uniform(-jitter, jitter)
    press([(0.0, x, y)], random.uniform(0.06, 0.12), before_down=before_down)


def press(path, hold: float, *, before_down: Callable[[], None] | None = None):
    """在 path 的第一个位置按下，依次拖到后面的位置，按住 hold 秒后松开。path 每一项是（按下后多久, x, y）。

    长按和拖动的途中用户动了鼠标，就松开并抛出 UserMoved：松开时光标会回到该在的位置，过后就看不出来了。
    """
    global _mark
    (_, x, y), *drags = path
    move(x, y)
    if before_down:
        before_down()
    if not near(cursor_pos(), (x, y)):
        raise ClickCancelled("光标已移开，已取消点击。")
    down = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, (x, y),
                                           Quartz.kCGMouseButtonLeft)
    up = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, (x, y),
                                         Quartz.kCGMouseButtonLeft)
    if up is None:
        raise RuntimeError("无法创建鼠标释放事件，已取消点击。")
    _post(down)
    began = time.monotonic()
    spots = [(x, y)]  # 光标到过的位置；系统更新光标有延迟，在其中任何一处都算没人动

    def wait(seconds):
        if hold < WATCH_HOLD_SECONDS:
            time.sleep(max(0.0, began + seconds - time.monotonic()))
            return
        while (left := began + seconds - time.monotonic()) > 0:
            time.sleep(min(left, 0.05))
            cursor = cursor_pos()
            if not any(near(cursor, spot, 3.0) for spot in reversed(spots)):
                raise UserMoved("你动了鼠标")

    try:
        for at, next_x, next_y in drags:
            wait(at)
            _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDragged, (next_x, next_y),
                                                 Quartz.kCGMouseButtonLeft))
            _mark = x, y = next_x, next_y
            spots.append(_mark)
        wait(hold)
    finally:
        if drags:
            Quartz.CGEventSetLocation(up, (x, y))
        _post(up)
    if drags:  # 等光标跟上最后一步，不然紧接着看会以为是用户动的
        for _ in range(5):
            if near(cursor_pos(), (x, y)):
                break
            time.sleep(0.025)


def scroll(x: float, y: float, lines: int):
    """lines>0 向上滚，<0 向下滚。"""
    if lines == 0:
        return
    move(x, y)
    for _ in range(abs(lines)):
        if not near(cursor_pos(), (x, y)):
            raise RuntimeError("光标已移开，已停止滚动。")
        ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1,
                                                  1 if lines > 0 else -1)
        _post(ev)
        time.sleep(0.03)


def _frontmost():
    app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        raise RuntimeError("无法确认前台应用。")
    return app


def frontmost_pid() -> int:
    return int(_frontmost().processIdentifier())


def frontmost_app_name() -> str | None:
    return _frontmost().localizedName() or None


def _wait_frontmost(pid: int, ticks: int = 20) -> bool:
    for _ in range(ticks):
        AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.05))
        if frontmost_pid() == pid:
            return True
    return False


def activate_pid(pid: int):
    if frontmost_pid() == pid:
        return
    permissions.require(permissions.input_status())
    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None:
        raise RuntimeError("找不到目标应用进程，请确认游戏正在运行。")
    opts = getattr(AppKit, "NSApplicationActivateIgnoringOtherApps", 1 << 1)
    if bool(app.activateWithOptions_(opts)) and _wait_frontmost(pid, 15):
        return
    # macOS 14+ 后台应用调用 activateWithOptions_ 可能返回 False 或返回 True 却未真正切前，统一回退 System Events
    try:
        r = subprocess.run(
            ["osascript", "-e",
             f'tell application "System Events" to set frontmost of (first process whose unix id is {int(pid)}) to true'],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:
        raise RuntimeError(f"无法激活目标应用（回退失败：{exc}），请先将窗口切到前台。") from exc
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "-1743" in err or "Not authorized" in err or "不允许" in err:
            raise RuntimeError("无法激活目标应用：缺少「自动化（控制 System Events）」授权，请在系统设置中允许或手动将游戏切到前台。")
        raise RuntimeError("无法激活目标应用，请先将窗口切到前台。")
    if _wait_frontmost(pid, 25):
        return
    raise RuntimeError("目标应用没有进入前台。")


def activate_name(name: str):
    matches = [app for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications()
               if app.localizedName() == name]
    if len(matches) != 1:
        raise RuntimeError("未能唯一确定目标应用。")
    activate_pid(int(matches[0].processIdentifier()))


def accessibility_ok() -> bool:
    """辅助功能与发送事件两项都明确通过才返回 True。"""
    return all(value is True for value in permissions.input_status().values())


def request_accessibility() -> bool:
    """仅供用户明确申请时调用。请求返回不代表授权已生效。"""
    try:
        Quartz.CGRequestPostEventAccess()
    except Exception:
        return False
    return accessibility_ok()
