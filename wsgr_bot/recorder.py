"""录下你在游戏窗口里的点击，再照着执行。

录制：Recorder.listen() 之后在主线程收鼠标事件，prepare() 在后台线程打开游戏、开始录，finish() 得到录好的操作。
执行：Player 在后台线程里一步步点，和 Runner 一样用 on_event 报告进度。点击直接交给游戏（见 background），不占你的鼠标。
两者都要先拿到 inputs.hands，值守正在处理一轮时等它做完，之后值守自己会让开。
"""
from __future__ import annotations

import logging
import math
import os
import subprocess
import threading
import time
from typing import Callable

import AppKit as kit
import Quartz

from . import background, inputs
from .bot import DANGER_TEXT, NORMAL_PAGES, SECOND_LOOK_SECONDS, Controller
from .parse import PAGE_NAMES
from .recording import (
    LAST_WAIT_SECONDS, MIN_HOLD_SECONDS, TITLE_BAR, Recording, Step, Tracker, same_shape, to_recorded, to_screen,
    vary_hold, vary_place, vary_wait,
)
from .window import CaptureError, find_game_window, on_screen, verify_target

log = logging.getLogger("wsgr_gui")

SCROLL_CHECK_SECONDS = 0.5  # 滚轮事件很密，隔这么久才核对一次是不是在游戏里滚的
START_LOOKS, REPEAT_LOOKS = 3, 10  # 画面不对时最多看几次，每次隔 1 秒；重复执行时上一次可能还没收尾
CHECK_WAIT_SECONDS = 2.5  # 间隔有这么长，就在点之前看一眼有没有断线（截图加识别约半秒）
CHECK_EVERY_SECONDS, SHORTEST_CHECK_WAIT = 5.0, 1.0  # 间隔都不长时，隔这么久也要看一眼；连点的中间不看，免得拖慢
LONGEST_UNCHECKED = 15.0  # 一直连点的，最多隔这么久也要看一眼
CHECK_AHEAD_SECONDS = 2.0
AIM_AHEAD_SECONDS = 0.15  # 提前这么久找好游戏窗口，到点了就按下
GLANCE_AHEAD_SECONDS = 0.5  # 刚开始要看游戏有没有反应，点之前多留些时间截一张图
IDLE_SECONDS, ANSWER_SECONDS = 3.0, 2.5  # 先看这么久画面自己动不动；点完最多等这么久看有没有变，要比前者短
RESTLESS_CELLS = 10  # 画面自己就变这么多格（共 6912 格），就不判断点击有没有反应：宁可漏掉，也不能误停
UNANSWERED_CLICKS = 3  # 连着这么多下画面都没变，就是没点到
SWITCH_SECONDS = 1.5  # 切换桌面的动画要这么久
GONE_REMIND, GONE_PATIENCE = 30.0, 600.0  # 看不到游戏窗口（最小化、在别的桌面）：等这么久提醒一次，最多等这么久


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


def _clock() -> float:
    """电脑睡着的时间也算在内，time.monotonic 不算。"""
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def _uptime() -> float:
    """和鼠标事件的时间戳用同一个时钟。"""
    return kit.NSProcessInfo.processInfo().systemUptime()


class GameClicks:
    """收你点在别的应用里的鼠标事件，分清是不是点在游戏里。在主线程打开和关闭；鼠标事件不需要额外的系统权限。"""

    def __init__(self, bundle_id: str, receive: Callable[[int, float, float, float], None]):
        """receive(事件类型, 时刻, x, y)，坐标是屏幕坐标，左上角为原点。"""
        self.bundle_id, self.receive = bundle_id, receive
        self.win = None
        self.front, self._activated_at = False, 0.0
        self._watchers: list[tuple] = []

    def open(self, mask: int):
        monitor = kit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, self._guard(self._received))
        if monitor is None:
            raise Halted("系统没有允许监听鼠标")
        center = kit.NSWorkspace.sharedWorkspace().notificationCenter()
        observer = center.addObserverForName_object_queue_usingBlock_(
            kit.NSWorkspaceDidActivateApplicationNotification, None, None, self._guard(self._app_activated))
        self._watchers = [(kit.NSEvent.removeMonitor_, monitor), (center.removeObserver_, observer)]

    def close(self):
        for remove, watcher in self._watchers:
            remove(watcher)
        self._watchers = []

    def switching(self, now: float) -> bool:
        """这一下是把游戏切回最前面的，游戏不一定会响应。"""
        return not self.front or now <= self._activated_at

    def on_game(self, x: float, y: float) -> bool:
        """点在游戏画面里：不是别的窗口，也不是标题栏。"""
        win = find_game_window(self.bundle_id)
        if win is None or y < win.y + TITLE_BAR:
            return False
        try:
            verify_target(win, x, y)
        except CaptureError:
            return False
        self.win = win
        return True

    @staticmethod
    def _guard(callback):
        def invoke(value):
            try:
                callback(value)
            except Exception:
                log.exception("处理鼠标事件出错")
        return invoke

    def _app_activated(self, notification):
        app = notification.userInfo()[kit.NSWorkspaceApplicationKey]
        self.front = self.win is not None and app.processIdentifier() == self.win.pid
        if self.front:
            self._activated_at = _uptime()

    def _received(self, event):
        if event.type() == kit.NSEventTypeScrollWheel and not (event.scrollingDeltaX() or event.scrollingDeltaY()):
            return  # 手指只是搭在触控板上
        source = event.CGEvent()
        if Quartz.CGEventGetIntegerValueField(source, Quartz.kCGEventSourceUnixProcessID) == os.getpid():
            return  # 是本程序自己点的
        point = Quartz.CGEventGetLocation(source)
        self.receive(event.type(), event.timestamp(), point.x, point.y)


# ----- 录制 -----
class Recorder:
    def __init__(self, ctl: Controller, on_change: Callable[[], None]):
        self.ctl, self.on_change = ctl, on_change
        self.note = ""  # 有操作没录下时的说明；一直留到最后，免得录漏了还不知道
        self.cancelled = False
        self.listening = False  # 正在录
        self.page, self.size = "", (0.0, 0.0)
        self.tracker: Tracker | None = None
        self._opening = self._holding = False
        self.clicks = GameClicks(ctl.bundle_id, self.handle)
        self._scroll_checked = 0.0

    @property
    def win(self):
        return self.clicks.win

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
        win = self.clicks.win = self.ctl.win
        self.size = win.width, win.height
        self.tracker = Tracker(_uptime())
        self.last_event = self.tracker.released
        self.listening = True
        inputs.activate_pid(win.pid)
        self.clicks.front = True

    def listen(self):
        """开始收鼠标事件，要在 prepare() 之前调用。只收发给别的应用的，点自己的按钮不会录进去。"""
        self.clicks.open(kit.NSEventMaskLeftMouseDown | kit.NSEventMaskLeftMouseDragged | kit.NSEventMaskLeftMouseUp
                         | kit.NSEventMaskScrollWheel)

    def close(self):
        """停止监听，把鼠标让出来。可以重复调用。"""
        self.cancelled, self.listening = True, False
        self.clicks.close()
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

    def handle(self, kind: int, now: float, x: float, y: float):
        """处理一个鼠标事件；x、y 是屏幕坐标，左上角为原点。"""
        if self.cancelled:
            return
        if not self.listening:
            if self._opening and kind == kit.NSEventTypeLeftMouseDown and self.clicks.on_game(x, y):
                self.note = "刚才点得太早，那一下没有录。如果游戏有反应，请重新录一次"
            return
        if kind == kit.NSEventTypeLeftMouseDown:
            if not self.clicks.on_game(x, y):
                return
            self.last_event = now
            if not same_shape(self.size, self.win):
                self._say("游戏窗口的形状变了，之后点的没有录。请调回原来的样子，重新录一次")
                return
            if self.clicks.switching(now):  # 游戏不一定会响应，录下来可能多出一下
                self._say("切回游戏的那一下没有录。如果游戏对它有反应，请重新录一次")
                return
            self.tracker.press(now, *self._recorded(x, y))
        elif kind == kit.NSEventTypeScrollWheel:
            if now - self._scroll_checked >= SCROLL_CHECK_SECONDS:
                self._scroll_checked = now
                if self.clicks.on_game(x, y):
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


# ----- 执行 -----
class Player:
    """on_event(kind, data) 在后台线程调用，kind：
    "progress" {"message": str}
    "waiting"  {"message": str, "remind": bool}  看不到游戏窗口，等它回来；等得久了 remind 为真，只有一次
    "end"      {"result": "done"|"stopped"|"failed", "message": str}
    """

    def __init__(self, recording: Recording, ctl: Controller, *, realistic: bool,
                 on_event: Callable[[str, dict], None]):
        self.recording, self.ctl, self.realistic, self.on_event = recording, ctl, realistic, on_event
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self.run, name="wsgr-player", daemon=True)
        self.clicks = GameClicks(ctl.bundle_id, self._clicked)
        self._meddled = False  # 执行途中你在游戏里点过
        self._idle = 0  # 开始之前，画面自己会变多少格
        self._unanswered: int | None = 0  # 刚开始时，有几下点完画面没有变；看到变化后不再看，改为 None
        self.times = recording.times
        self._where = ""  # 做到第几次第几步
        self._released = 0.0  # 上一下松开的时刻
        self._looked = -math.inf  # 上次看画面的时刻

    def start(self):
        """在主线程调用，结束后（收到 "end"）也要在主线程调用 close()。"""
        try:
            self.clicks.open(kit.NSEventMaskLeftMouseDown)
        except Halted as exc:
            log.warning("%s，执行途中你点了游戏也不会自动停", exc)
        self._thread.start()

    def close(self):
        self.clicks.close()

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
            if self._unanswered:
                message += "。没看到游戏画面有变化，到游戏里确认一下有没有点到"
        except Interrupted as exc:
            result, message = "stopped", str(exc)
        except (RuntimeError, PermissionError) as exc:  # Halted，以及截图、窗口、权限各处给用户看的说明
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
        self._progress("正在找游戏窗口…")
        self._open_game()
        if not same_shape(recording.size, self.ctl.win):
            raise Halted("游戏窗口的形状和录制时不一样，按钮位置对不上。把窗口调回原来的样子，或者重新录一次")
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])
        try:
            for turn in range(1, self.times + 1):
                self._where = f"第 {turn}/{self.times} 次"
                self._tell()
                self._check_start(START_LOOKS if turn == 1 else REPEAT_LOOKS)
                if turn == 1:
                    self._watch_idle()
                self._released = time.monotonic()
                for number, step in enumerate(recording.steps, 1):
                    self._where = f"第 {turn}/{self.times} 次的第 {number}/{len(recording.steps)} 步"
                    self._tell()
                    self._do(step)
                if turn < self.times:
                    self._wait_until(self._released + self._vary(recording.last_wait))
        finally:
            awake.terminate()

    def _tell(self):
        self._progress(f"{self._where} · 在后台执行，可以照常用电脑")

    def _vary(self, wait: float) -> float:
        return vary_wait(wait) if self.realistic else wait

    def _open_game(self):
        """找到游戏窗口。最小化的要还原，还原时游戏会跳到最前面，之后切回你刚才用的应用。"""
        front = inputs.frontmost_pid()
        _find_game(self.ctl)
        self.clicks.win = win = self.ctl.win
        if front != win.pid and inputs.frontmost_pid() == win.pid:
            try:
                inputs.activate_pid(front)
            except RuntimeError as exc:
                log.warning("没能切回你刚才用的应用：%s", exc)
            self._wait_until(time.monotonic() + SWITCH_SECONDS)
            if find_game_window(self.ctl.bundle_id) is None:
                raise Halted("游戏在别的桌面，或者是全屏的。先把它移到当前桌面再执行")
        self.clicks.front = inputs.frontmost_pid() == win.pid

    def _clicked(self, kind: int, now: float, x: float, y: float):
        """你点了一下鼠标。把游戏切到最前面看看没关系，在游戏里再点就要停：两边一起点，会点到不该点的地方。"""
        if self._where and not self.clicks.switching(now) and self.clicks.on_game(x, y):
            self._meddled = True

    def _wait_until(self, deadline: float):
        while True:
            if self._stop.is_set():
                raise Interrupted("已停止")
            if self._meddled:
                raise Halted("你在游戏里点了鼠标，先停下，免得两边一起点乱了")
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self._stop.wait(min(left, 0.1))

    def _window(self):
        """现在的游戏窗口。最小化了、在别的桌面，就等它回来，之后要重新看画面，录下的间隔也从头等。"""
        gone, reminded = None, False
        while (win := find_game_window(self.ctl.bundle_id)) is None:
            if self.ctl._game_pid() is None:
                raise Halted("游戏退出了")
            remind = not reminded and gone is not None and time.monotonic() - gone > GONE_REMIND
            if gone is None or remind:
                self.on_event("waiting", {
                    "message": "看不到游戏窗口，可能最小化了，或者在别的桌面。它回来就接着执行", "remind": remind})
                gone, reminded = gone or time.monotonic(), remind
            elif time.monotonic() - gone > GONE_PATIENCE:
                raise Halted("一直看不到游戏窗口，可能被最小化了，或者在别的桌面")
            self._wait_until(time.monotonic() + 1.0)
        if gone is not None:  # 等窗口的动画走完，位置才是准的
            self._wait_until(time.monotonic() + 1.0)
            self._released, self._looked = time.monotonic(), -math.inf
            self._tell()
            return self._window()
        if not same_shape(self.recording.size, win):
            raise Halted("游戏窗口的形状变了，按钮位置对不上")
        return win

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
            self._looked = _clock()
            if status == "disconnected":
                raise Halted("游戏提示账号在别的设备登录，或者连接断开了")
            if status == "game_not_running":
                raise Halted(detail)
            if status == "window_missing":
                self._window()
            elif status not in ("reconnecting", "error"):
                if lost:
                    self._released = time.monotonic()
                return status
            lost = lost or status == "reconnecting"
            self._wait_until(time.monotonic() + 1.0)
        raise Halted("游戏断线了，一直没有连上服务器" if status == "reconnecting" else detail)

    def _do(self, step: Step):
        wait = self._vary(step.wait)
        due = self._released + wait
        unchecked = _clock() - self._looked
        if wait >= CHECK_WAIT_SECONDS or unchecked > LONGEST_UNCHECKED \
                or (wait >= SHORTEST_CHECK_WAIT and unchecked > CHECK_EVERY_SECONDS):
            self._wait_until(due - CHECK_AHEAD_SECONDS)
            self._look()  # 只管断线。返航、购买这类画面照点：打一仗就会出现「前进 / 返航」，录的时候就是这么点过来的
            due = self._released + wait
        watching = self._unanswered is not None
        self._wait_until(due - (GLANCE_AHEAD_SECONDS if watching else AIM_AHEAD_SECONDS))
        win, size = self._window(), self.recording.size
        varied = vary_place(step, size) if self.realistic else step
        path = [(at, *to_screen(x, y, size, win)) for at, x, y in varied.path]
        if not all(on_screen(x, y) for _, x, y in path):
            raise Halted("要点的位置在屏幕外面，请把整个游戏窗口移到屏幕里")
        hold = max(MIN_HOLD_SECONDS, vary_hold(step) if self.realistic else step.hold)
        before = self._glance(win) if watching else None
        self._wait_until(due)
        if _clock() - self._looked > LONGEST_UNCHECKED + CHECK_EVERY_SECONDS:
            return self._do(step)  # 刚才窗口不见了，或者电脑睡着了，很可能已经断线：重新看过再点
        self._released = background.press(win, path, hold)
        if before is not None:
            self._watch_answer(win, before)

    # 游戏收不到后台点击时不会报错。不看一眼的话，会一直空点到最后还说执行完了
    def _glance(self, win):
        try:
            return background.glance(win)
        except CaptureError as exc:
            log.debug("截不到图，这一下不看有没有反应：%s", exc)
            return None

    def _watch_idle(self):
        """点之前先看几秒，画面自己会变多少。点了没反应的话会一直停在这个画面，所以只用看一次。"""
        win = self._window()
        before, until = self._glance(win), time.monotonic() + IDLE_SECONDS
        while before is not None and time.monotonic() < until:
            self._wait_until(time.monotonic() + 0.3)
            after = self._glance(win)
            if after is not None:
                self._idle = max(self._idle, background.changed(before, after))
        if self._idle >= RESTLESS_CELLS:
            self._unanswered = None

    def _watch_answer(self, win, before):
        while time.monotonic() - self._released <= ANSWER_SECONDS:
            after = self._glance(win)
            if after is None:
                return
            if background.changed(before, after) > 3 + 2 * self._idle:
                self._unanswered = None
                return
            self._wait_until(time.monotonic() + 0.1)
        self._unanswered += 1
        if self._unanswered >= UNANSWERED_CLICKS:
            raise Halted("点了之后游戏画面一直没有变化，可能没有点到")
