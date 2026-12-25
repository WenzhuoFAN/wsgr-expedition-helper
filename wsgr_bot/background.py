"""后台点击：把鼠标事件直接交给游戏。不动光标，不切换窗口，游戏被别的窗口盖着也点得到。

游戏不在最前面时，系统会把第一下点击当成「切到这个窗口」吃掉。所以每次点之前先让游戏以为自己被切到了前面，
在画面外面空点一下把窗口唤醒，再点真正的位置，点完恢复原样。这些只有游戏自己知道，你正在用的应用不受影响。
"""
from __future__ import annotations

import ctypes
import time

import AppKit as kit
import cv2
import numpy as np
import Quartz

from . import inputs, permissions
from .window import GameWindow, capture

SETTLE_SECONDS = 0.05  # 松开之后等一下再恢复原样，免得游戏还没处理完这一下
OUTSIDE = 3000.0  # 空点的位置：画面下边再往下这么远
DOWN, DRAG, UP, MOVE = (
    kit.NSEventTypeLeftMouseDown, kit.NSEventTypeLeftMouseDragged, kit.NSEventTypeLeftMouseUp, kit.NSEventTypeMouseMoved)
_WINDOW_FIELDS = (
    Quartz.kCGMouseEventWindowUnderMousePointer, Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent)


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")


def mouse_event(win: GameWindow, kind: int, x: float, y: float):
    """x、y 是屏幕坐标。窗口编号和窗口里的坐标都要写上，少一样就会点到窗口的角上，或者根本收不到。"""
    left, top = x - win.x, y - win.y
    source = kit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        kind, (left, win.height - top), 0, kit.NSProcessInfo.processInfo().systemUptime(), win.window_id, None, 0,
        0 if kind == MOVE else 1, 1.0 if kind in (DOWN, DRAG) else 0.0)
    event = source.CGEvent() if source is not None else None
    if event is None:
        raise RuntimeError("系统未能创建鼠标事件，已停止操作。")
    Quartz.CGEventSetLocation(event, (x, y))
    for field in _WINDOW_FIELDS:
        Quartz.CGEventSetIntegerValueField(event, field, win.window_id)
    place = _graphics.CGEventSetWindowLocation
    place.argtypes, place.restype = [ctypes.c_void_p, _Point], None
    place(event.__c_void_p__(), _Point(left, top))
    return event


def _switch_event(win: GameWindow, subtype: int):
    return kit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
        kit.NSEventTypeAppKitDefined, (0, 0), 0, 0, win.window_id, None, subtype, 0, 0).CGEvent()


def _post(win: GameWindow, *events):
    permissions.require(permissions.input_status())
    for event in events:  # 事件是提前做好的，时间要按真正发出的时刻写，拖动的快慢才对
        Quartz.CGEventSetTimestamp(event, int(kit.NSProcessInfo.processInfo().systemUptime() * 1e9))
        Quartz.CGEventPostToPid(win.pid, event)
    inputs.note_post()


def press(win: GameWindow, path, hold: float) -> float:
    """在 path 的第一个位置按下，依次拖到后面的位置，按住 hold 秒后松开。返回松开的时刻。

    path 每一项是（按下后多久, x, y），x、y 是屏幕坐标。
    """
    (_, x, y), *drags = path
    down = mouse_event(win, DOWN, x, y)
    moves = [(at, mouse_event(win, DRAG, *spot)) for at, *spot in drags]
    up = mouse_event(win, UP, *path[-1][1:])
    middle, below = win.x + win.width / 2, win.y + win.height + OUTSIDE
    behind = inputs.frontmost_pid() != win.pid
    if behind:
        _post(win, _switch_event(win, kit.NSEventSubtypeApplicationActivated),
              mouse_event(win, DOWN, middle, below), mouse_event(win, UP, middle, below))
    try:
        _post(win, mouse_event(win, MOVE, x, y), down)
        began = time.monotonic()
        try:
            for at, event in moves:
                time.sleep(max(0.0, began + at - time.monotonic()))
                _post(win, event)
            time.sleep(max(0.0, began + hold - time.monotonic()))
        finally:
            _post(win, up)
        released = time.monotonic()
    finally:
        if behind:
            time.sleep(SETTLE_SECONDS)
            if inputs.frontmost_pid() != win.pid:  # 你刚好切到了游戏，那它就真的在最前面了
                _post(win, _switch_event(win, kit.NSEventSubtypeApplicationDeactivated))
    return released


# ----- 看游戏有没有反应 -----
def glance(win: GameWindow) -> np.ndarray:
    return shrink(capture(win)[0])


def shrink(img: np.ndarray) -> np.ndarray:
    """缩得很小的灰度画面，只用来比较前后有没有变化。"""
    return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (96, 72), interpolation=cv2.INTER_AREA).astype(np.int16)


def changed(before: np.ndarray, after: np.ndarray) -> int:
    """有多少个格子明显变了。"""
    return int((np.abs(before - after) > 20).sum())
