"""录下你在游戏窗口里的点击，再照着执行。

录制：Recorder.listen() 之后在主线程收鼠标事件，prepare() 在后台线程打开游戏、开始录，finish() 得到录好的操作。
执行：Player 在后台线程里一步步点，和 Runner 一样用 on_event 报告进度。
两者都要先拿到 inputs.hands，值守正在处理一轮时等它做完，之后值守自己会让开。
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from typing import Callable

import AppKit as kit
import Quartz

from . import human, inputs
from .bot import DANGER_TEXT, NORMAL_PAGES, SECOND_LOOK_SECONDS, Controller, user_idle_seconds
from .inputs import ClickCancelled
from .parse import PAGE_NAMES
from .recording import (
    LAST_WAIT_SECONDS, MIN_HOLD_SECONDS, TITLE_BAR, Recording, Step, Tracker, same_shape, to_recorded, to_screen,
    vary_hold, vary_place, vary_wait,
)
from .window import CaptureError, find_game_window, on_screen, verify_target

log = logging.getLogger("wsgr_gui")

HANDS_OFF_SECONDS = 1.0  # 鼠标键盘静止这么久，才算你点完「执行」松手了
HANDS_OFF_PATIENCE = 20.0
TOUCH_SLACK_SECONDS = 1.0  # 等待途中每 0.1 秒就看一次有没有人碰键盘，余量比值守时留得多一些，免得误停
KEY_SLACK_SECONDS = 0.6  # 系统记的「上次按键」有半秒延迟，开始执行之前按的不能算
SCROLL_CHECK_SECONDS = 0.5  # 滚轮事件很密，隔这么久才核对一次是不是在游戏里滚的
START_LOOKS, REPEAT_LOOKS = 3, 10  # 画面不对时最多看几次，每次隔 1 秒；重复执行时上一次可能还没收尾
CHECK_WAIT_SECONDS = 2.5  # 间隔有这么长，就在点之前看一眼有没有断线（截图加识别约半秒）
CHECK_EVERY_SECONDS, SHORTEST_CHECK_WAIT = 5.0, 1.0  # 间隔都不长时，隔这么久也要看一眼；连点的中间不看，免得拖慢
LONGEST_UNCHECKED = 15.0  # 一直连点的，最多隔这么久也要看一眼
CHECK_AHEAD_SECONDS = 2.0
MOVE_AHEAD_SECONDS = 0.15  # 提前这么久开始移动鼠标，到点了再按下
GLIDE_AHEAD_SECONDS = 0.5
GLIDE_DISTANCE = 8.0  # 离得比这近就不画弧线了，连点时不会拖慢


class Halted(RuntimeError):
    """做不下去了。文字直接给用户看。"""


class Interrupted(Halted):
    """是用户自己要停的。"""


def _take_hands(cancelled: Callable[[], bool]):
    while not inputs.hands.acquire(timeout=0.2):
        if cancelled():
            raise Interrupted("已取消")
    if cancelled():
        inputs.hands.release()
        raise Interrupted("已取消")


def _find_game(ctl: Controller):
    """找到游戏窗口，最小化的会还原。"""
    if ctl._game_pid() is None:
        raise Halted("游戏没有运行，先打开游戏再试")
    ctl.yield_to_user = False  # 是用户刚点了按钮要求的
    ctl._ensure_window()


def _key_idle_seconds() -> float:
    """多久没有人按过键盘。本程序从不按键，所以按了就是用户。"""
    return min(Quartz.CGEventSourceSecondsSinceLastEventType(Quartz.kCGEventSourceStateHIDSystemState, kind)
               for kind in (Quartz.kCGEventKeyDown, Quartz.kCGEventFlagsChanged))


def _uptime() -> float:
    """和鼠标事件的时间戳用同一个时钟。"""
    return kit.NSProcessInfo.processInfo().systemUptime()


# ----- 录制 -----
class Recorder:
    def __init__(self, ctl: Controller, on_change: Callable[[], None]):
        self.ctl, self.on_change = ctl, on_change
        self.note = ""  # 有操作没录下时的说明；一直留到最后，免得录漏了还不知道
        self.cancelled = False
        self.listening = False  # 正在录
        self.page, self.size, self.win = "", (0.0, 0.0), None
        self.tracker: Tracker | None = None
        self._opening = self._holding = False
        self._watchers: list[tuple] = []
        self._front, self._activated_at = False, 0.0
        self._scroll_checked = 0.0

    @property
    def count(self) -> int:
        return len(self.tracker.steps) if self.tracker else 0

    def prepare(self):
        """在后台线程调用：打开游戏，记下开始时的画面，开始录。做不到时抛出异常。

        途中要取消就把 cancelled 设为 True。不管成不成功，返回之后都要在主线程调用 close() 或 finish()。
        """
        _take_hands(lambda: self.cancelled)
        self._holding = self._opening = True
        _find_game(self.ctl)
        # 先看画面、开始录，再把游戏切到最前面：你一看到游戏就点，也不会漏掉
        page = self.ctl.probe()[0]
        if page not in NORMAL_PAGES:
            time.sleep(SECOND_LOOK_SECONDS)
            page = self.ctl.probe()[0]
        if self.cancelled:
            raise Interrupted("已取消")
        self.page = page if page in NORMAL_PAGES else ""
        self.win = self.ctl.win
        self.size = self.win.width, self.win.height
        self.tracker = Tracker(_uptime())
        self.last_event = self.tracker.released
        self.listening = True
        inputs.activate_pid(self.win.pid)
        self._front = True

    def listen(self):
        """开始收鼠标事件，要在 prepare() 之前调用。只收发给别的应用的，点自己的按钮不会录进去；鼠标事件不需要额外的系统权限。"""
        mask = (kit.NSEventMaskLeftMouseDown | kit.NSEventMaskLeftMouseDragged | kit.NSEventMaskLeftMouseUp
                | kit.NSEventMaskScrollWheel)
        monitor = kit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, self._guard(self._receive))
        if monitor is None:
            raise Halted("系统没有允许监听鼠标")
        center = kit.NSWorkspace.sharedWorkspace().notificationCenter()
        observer = center.addObserverForName_object_queue_usingBlock_(
            kit.NSWorkspaceDidActivateApplicationNotification, None, None, self._guard(self._app_activated))
        self._watchers = [(kit.NSEvent.removeMonitor_, monitor), (center.removeObserver_, observer)]

    def close(self):
        """停止监听，把鼠标让出来。可以重复调用。"""
        self.cancelled, self.listening = True, False
        for remove, watcher in self._watchers:
            remove(watcher)
        self._watchers = []
        if self._holding:
            self._holding = False
            inputs.hands.release()

    def finish(self, name: str, *, abandoned: bool = False) -> Recording | None:
        """结束录制；一下都没点时返回 None。abandoned：很久没点、自动结束的，最后那段时间不算数。"""
        ended = _uptime()
        self.close()
        if not self.count:
            return None
        last_wait = LAST_WAIT_SECONDS if abandoned else max(LAST_WAIT_SECONDS, ended - self.tracker.released)
        return Recording(name, tuple(self.tracker.steps), last_wait, self.size, self.page)

    def idle_seconds(self) -> float:
        """多久没有在游戏里点过了。"""
        return _uptime() - self.last_event

    @staticmethod
    def _guard(callback):
        def invoke(value):
            try:
                callback(value)
            except Exception:
                log.exception("录制点击出错")
        return invoke

    def _app_activated(self, notification):
        app = notification.userInfo()[kit.NSWorkspaceApplicationKey]
        self._front = self.win is not None and app.processIdentifier() == self.win.pid
        if self._front:
            self._activated_at = _uptime()

    def _receive(self, event):
        if event.type() == kit.NSEventTypeScrollWheel and not (event.scrollingDeltaX() or event.scrollingDeltaY()):
            return  # 手指只是搭在触控板上
        point = Quartz.CGEventGetLocation(event.CGEvent())
        self.handle(event.type(), event.timestamp(), point.x, point.y)

    def handle(self, kind: int, now: float, x: float, y: float):
        """处理一个鼠标事件；x、y 是屏幕坐标，左上角为原点。"""
        if self.cancelled:
            return
        if not self.listening:
            if self._opening and kind == kit.NSEventTypeLeftMouseDown and self._in_game(x, y):
                self.note = "刚才点得太早，那一下没有录。如果游戏有反应，请重新录一次"
            return
        if kind == kit.NSEventTypeLeftMouseDown:
            if not self._in_game(x, y):
                return
            self.last_event = now
            if not same_shape(self.size, self.win):
                self._say("游戏窗口的形状变了，之后点的没有录。请调回原来的样子，重新录一次")
                return
            if not self._front or now <= self._activated_at:
                # 这一下把游戏切回最前面，游戏不一定会响应；执行时游戏已经在最前面，照着点就多出一下
                self._say("切回游戏的那一下没有录。如果游戏对它有反应，请重新录一次")
                return
            self.tracker.press(now, *self._recorded(x, y))
        elif kind == kit.NSEventTypeScrollWheel:
            if now - self._scroll_checked >= SCROLL_CHECK_SECONDS:
                self._scroll_checked = now
                if self._in_game(x, y):
                    self._say("滚轮不会录下。要翻动列表，请按住鼠标左键拖动")
        elif not self.tracker.pressing:
            return
        elif kind == kit.NSEventTypeLeftMouseDragged:
            self.tracker.move(now, *self._recorded(x, y))
        elif kind == kit.NSEventTypeLeftMouseUp:
            self.tracker.release(now, *self._recorded(x, y))
            self.last_event = now
            self.on_change()

    def _say(self, note: str):
        if note not in self.note:
            self.note = f"{note}。{self.note}" if self.note else note
            self.on_change()

    def _recorded(self, x: float, y: float):
        return to_recorded(x, y, self.size, self.win)

    def _in_game(self, x: float, y: float) -> bool:
        """点在游戏画面里：不是别的窗口，也不是标题栏。"""
        win = find_game_window(self.ctl.bundle_id)
        if win is None or y < win.y + TITLE_BAR:
            return False
        try:
            verify_target(win, x, y)
        except CaptureError:
            return False
        self.win = win
        return True


# ----- 执行 -----
class Player:
    """on_event(kind, data) 在后台线程调用，kind：
    "progress" {"message": str}
    "end"      {"result": "done"|"stopped"|"failed", "message": str}
    """

    def __init__(self, recording: Recording, ctl: Controller, *, realistic: bool,
                 on_event: Callable[[str, dict], None]):
        self.recording, self.ctl, self.realistic, self.on_event = recording, ctl, realistic, on_event
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self.run, name="wsgr-player", daemon=True)
        self.times = recording.times
        self._where = ""  # 做到第几次第几步
        self._released = 0.0  # 上一下松开的时刻
        self._began = self._looked = 0.0  # 开始执行、上次看画面的时刻

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def join(self, timeout: float | None = None):
        self._thread.join(timeout)

    def run(self):
        try:
            self._progress("等值守的这一轮做完…" if inputs.hands.locked() else "正在打开游戏…")
            _take_hands(self._stop.is_set)
            try:
                self._play()
            finally:
                inputs.hands.release()
            result, message = "done", f"共执行 {self.times} 次"
        except Interrupted as exc:
            result, message = "stopped", str(exc)
        except (RuntimeError, PermissionError) as exc:  # Halted，以及截图、窗口、权限、鼠标各处给用户看的说明
            result, message = "failed", str(exc)
        except Exception as exc:
            log.exception("执行录好的操作时出错")
            result, message = "failed", f"意外中断：{exc}"
        if result != "done" and self._where:
            message = f"{message.rstrip('。')}。停在{self._where}"
        self.on_event("end", {"result": result, "message": message})

    def _progress(self, message: str):
        self.on_event("progress", {"message": message})

    def _play(self):
        recording = self.recording
        self._progress("正在打开游戏…")
        _find_game(self.ctl)
        inputs.activate_pid(self.ctl.win.pid)
        if not same_shape(recording.size, self.ctl.win):
            raise Halted("游戏窗口的形状和录制时不一样，按钮位置对不上。把窗口调回原来的样子，或者重新录一次")
        self._wait_hands_off()
        self.ctl.begin()  # 从这里起，你动了鼠标键盘就停
        self._began = time.monotonic()
        hint = " · 动一下鼠标就会停"
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])
        try:
            for turn in range(1, self.times + 1):
                self._where = f"第 {turn}/{self.times} 次"
                self._progress(f"{self._where} · 核对画面{hint}")
                self._check_start(START_LOOKS if turn == 1 else REPEAT_LOOKS)
                self._released = time.monotonic()
                for number, step in enumerate(recording.steps, 1):
                    self._where = f"第 {turn}/{self.times} 次的第 {number}/{len(recording.steps)} 步"
                    self._progress(self._where + hint)
                    self._do(step)
                if turn < self.times:
                    self._wait_until(self._released + self._vary(recording.last_wait))
        finally:
            awake.terminate()

    def _vary(self, wait: float) -> float:
        return vary_wait(wait) if self.realistic else wait

    def _wait_hands_off(self):
        """刚点完「执行」时手还在鼠标上，等松开了再开始。"""
        self._progress("请松开鼠标，马上开始")
        deadline = time.monotonic() + HANDS_OFF_PATIENCE
        while user_idle_seconds() < HANDS_OFF_SECONDS:
            if time.monotonic() > deadline:
                raise Interrupted("鼠标键盘一直在动，没有开始")
            if self._stop.wait(0.1):
                raise Interrupted("已停止")

    def _wait_until(self, deadline: float):
        while True:
            if self._stop.is_set():
                raise Interrupted("已停止")
            if self.ctl.user_touched(TOUCH_SLACK_SECONDS) \
                    or _key_idle_seconds() < time.monotonic() - self._began - KEY_SLACK_SECONDS:
                raise Interrupted("你动了鼠标或键盘")
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self._stop.wait(min(left, 0.1))

    def _check_start(self, looks: int):
        """每次从头执行之前，先等画面回到录制开始时的那一页；等不到就停，不在别的画面上乱点。"""
        page = self.recording.page
        for look in range(looks):
            if look:
                self._wait_until(time.monotonic() + 1.0)
            status = self._look()
            if status == page or (not page and status != "danger"):
                return
        if status == "danger":
            raise Halted(DANGER_TEXT)
        raise Halted(f"录制是从{PAGE_NAMES[page]}开始的，现在停在{PAGE_NAMES.get(status, PAGE_NAMES['unknown'])}。"
                     "先回到开始时的画面")

    def _look(self) -> str:
        """看一眼画面。断线时不能照着点：点到「确定」会顶掉你在别的设备上的登录。

        正在重新连接就等它连上，之后把上一下当作刚刚松开：游戏刚恢复，录下的间隔要从头等。
        """
        lost = False
        for _ in range(REPEAT_LOOKS):
            status, _, detail = self.ctl.probe()
            self._looked = time.monotonic()
            if status == "disconnected":
                raise Halted("游戏提示账号在别的设备登录，或者连接断开了")
            if status in ("game_not_running", "window_missing"):
                raise Halted(detail)
            if status not in ("reconnecting", "error"):
                if lost:
                    self._released = time.monotonic()
                return status
            lost = lost or status == "reconnecting"
            self._wait_until(time.monotonic() + 1.0)
        raise Halted(detail if status == "error" else "游戏断线了，一直没有连上服务器")

    def _do(self, step: Step):
        wait = self._vary(step.wait)
        due = self._released + wait
        unchecked = time.monotonic() - self._looked
        if wait >= CHECK_WAIT_SECONDS or unchecked > LONGEST_UNCHECKED \
                or (wait >= SHORTEST_CHECK_WAIT and unchecked > CHECK_EVERY_SECONDS):
            self._wait_until(due - CHECK_AHEAD_SECONDS)
            self._look()  # 只管断线。返航、购买这类画面照点：打一仗就会出现「前进 / 返航」，录的时候就是这么点过来的
            due = self._released + wait
        self._wait_until(due - (GLIDE_AHEAD_SECONDS if self.realistic else MOVE_AHEAD_SECONDS))
        win = find_game_window(self.ctl.bundle_id)
        if win is None:
            raise Halted("找不到游戏窗口，可能被最小化了")
        size = self.recording.size
        if not same_shape(size, win):
            raise Halted("游戏窗口的形状变了，按钮位置对不上")
        if self.realistic:
            step = vary_place(step, size)
        path = [(at, *to_screen(x, y, size, win)) for at, x, y in step.path]
        target = path[0][1:]
        if not all(on_screen(x, y) for _, x, y in path[1:]):
            raise Halted("会拖到屏幕外面，请把整个游戏窗口移到屏幕里")
        if inputs.frontmost_pid() != win.pid:
            inputs.activate_pid(win.pid)

        def check():
            self._wait_until(due)
            if inputs.frontmost_pid() != win.pid:
                raise Halted("游戏不在最前面了")
            verify_target(win, *target)

        start = inputs.cursor_pos()
        try:
            if self.realistic and not inputs.near(start, target, GLIDE_DISTANCE):
                human.glide(start, target, watch=True)
            hold = vary_hold(step) if self.realistic else step.hold
            inputs.press(path, max(MIN_HOLD_SECONDS, hold), before_down=check)
        except inputs.UserMoved as exc:
            raise Interrupted(str(exc)) from exc
        except ClickCancelled as exc:
            if inputs.near(inputs.cursor_pos(), start):  # 光标一点没动，不是用户动的
                raise
            raise Interrupted("你动了鼠标") from exc
        except CaptureError as exc:
            if exc.blocker:
                raise Halted(f"{exc.blocker}挡住了要点的位置") from exc
            raise
        self._released = time.monotonic()
