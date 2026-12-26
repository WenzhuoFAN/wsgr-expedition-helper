"""录下你在游戏窗口里的点击，再照着执行。

录制：Recorder.listen() 之后在主线程收鼠标事件，prepare() 在后台线程打开游戏、开始录，finish() 得到录好的操作。
执行：Player 在后台线程里一步步点，和 Runner 一样用 on_event 报告进度。点击直接交给游戏（见 background），不占你的鼠标。
录下的操作里有出征时，出海之后只看画面、不看时间（见 sortie）：每一仗打多久、有没有夜战，每次都不一样。
两者都要先拿到 inputs.hands，值守正在处理一轮时等它做完，之后值守自己会让开。重复执行时，有远征要收就在两次之间让值守先收。
"""
from __future__ import annotations

import logging
import math
import os
import random
import subprocess
import threading
import time
from collections import deque
from dataclasses import replace
from typing import Callable

import AppKit as kit
import Quartz

from . import background, inputs
from .bot import DANGER_TEXT, NORMAL_PAGES, SECOND_LOOK_SECONDS, Controller, read_screen
from .ocr import TextBox
from .parse import PAGE_NAMES, norm
from .recording import (
    LAST_WAIT_SECONDS, MIN_HOLD_SECONDS, TITLE_BAR, Recording, Step, Tracker, same_shape, to_recorded, to_screen,
    vary_hold, vary_place, vary_wait,
)
from .sortie import (
    ADVANCE, ASHORE, BADGE_SIDE, CONTINUE, CONTINUE_SPOT, DEPART, DETOUR, EXERCISE, HURT_AHEAD, LABELLED, PASSED, QUICK_SECONDS,
    REFUSED, RETRY,
    Act, Scene, Voyage, cannot_play, complete_pages, damaged, label_step, read_scene, refusal, scene_name,
    unread_formations,
)
from .window import CaptureError, capture, find_game_window, on_screen, verify_target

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
RECONNECT_PATIENCE = 120.0  # 游戏自己在重新连接，最多等这么久
GONE_REMIND, GONE_PATIENCE = 30.0, 600.0  # 看不到游戏窗口（最小化、在别的桌面）：等这么久提醒一次，最多等这么久
MAX_READING, READING_PATIENCE = 8, 8.0  # 录制时最多有几下点击在等着认画面；结束录制时最多等它们这么久
FRAME_SECONDS, FRAMES = 0.25, 5  # 录制时隔多久截一张图，留最近几张：点下去才截，画面已经变了
MAX_SHOTS = 12  # 录制或执行一次，最多存这么多张出征画面

# 两次之间让值守收远征，收完回到原来的画面
TABS = {"出征": (0.187, 0.057), "演习": (0.315, 0.057), "远征": (0.444, 0.057), "战役": (0.573, 0.057),
        "决战": (0.701, 0.057)}  # 出征页、远征页顶上的标签在哪里；选中的那个是白字蓝底，字偶尔认不出来，所以看位置
BACK_SPOT = (0.031, 0.061)  # 这些页左上角的返回箭头，没有文字
BAND = (0.1, 0.7)  # 核对画面时只看中间：最上面有舰船数量、红点，最下面那行提示几秒换一句
STUCK_PATIENCE = (10.0, 30.0, 90.0)  # 值守收完停在不认识的画面（多半是结算没点完）：等这么久就让它再来一次，都不行才停
SAME_CELLS = 40  # 中间最多差这么多格还算同一个画面。实测同一张图隔几个小时最多差 4 格，换一页差两千多格

# 出征时
LOOK_SECONDS, IDLE_LOOK_SECONDS = 0.7, 1.5  # 隔多久看一次画面；在战斗、航行时可以慢一点
SURE_LOOKS = 2  # 连着看到几次才算数：画面切换到一半时认出来的不可靠
FLICKER_SECONDS, DETOUR_SECONDS = 4.0, 1.5  # 认不出不到这么久，又回到同一个画面，当作没离开过；迂回之后很快就到下一个点
REACT_SECONDS = 1.2  # 看到画面之后最多过这么久再点；录制时点得更快就照录制的
RESULT_SECONDS = 2.0  # 战斗结果至少看这么久再点：大破的标记可能比「点击继续」晚出来
PRESS_AGAIN, PRESSES = 8.0, 3  # 点了没反应（网络慢）：隔这么久再点一次，最多点几次
PASS_AGAIN, PASSES = 2.5, 8  # 「点击继续」在动画放完之前点了不算，隔这么久再点；获得舰船的画面也这么点
TAPS, SLOW_TAP = 4, 20.0  # 战斗结果之后认不出的画面：先点这么多下，再隔这么久点一下，也是这么多下
BUTTON_PATIENCE = 15.0  # 画面认出来了，要点的按钮却没认出来，最多等这么久
PAGE_PATIENCE, SEA_PATIENCE = 60.0, 300.0  # 等录制时的画面、等点过的有反应；在海上一直没有新的画面（一场战斗最多两分半）
DIALOG_PATIENCE = 10.0  # 出征之前的对话框可能正在关，大破的可能正在修：最多等这么久
AWAY_SECONDS = 5.0  # 看一眼花了这么久，是在等游戏窗口回来，或者等它重新连接：不算在上面这些时间里
RETRY_SECONDS, RETRIES = 3.0, 20  # 游戏提示网络不通：点「重试」之后等这么久再看，一趟最多点几次


HURT_TEXT = "打完有舰船大破，已经回来了。先修理，再接着执行"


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


def _same(img, other) -> bool:
    """两张截图看上去一样，认一张就够了。"""
    return background.changed(background.shrink(img), background.shrink(other)) < RESTLESS_CELLS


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
        self._pages: dict[int, tuple[Scene, float, float]] = {}  # 第几步 → 当时的画面，点在截图的哪个像素
        self._frames: deque[tuple[float, object]] = deque(maxlen=FRAMES)  # 最近几张截图：（什么时候开始截的，截图）
        self._reading: list[threading.Thread] = []
        self._reader, self._saving = threading.Semaphore(2), threading.Lock()
        self._shots: int | None = None  # 出征之后存了几张认不出的画面；还没出征时为 None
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
        threading.Thread(target=self._watch, name="wsgr-recorder-frames", daemon=True).start()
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
        deadline = time.monotonic() + READING_PATIENCE
        for thread in self._reading:
            thread.join(max(0.0, deadline - time.monotonic()))
        pages = dict(self._pages)
        steps = tuple(label_step(step, *pages[number]) if number in pages else step
                      for number, step in enumerate(self.tracker.steps)
                      if number not in pages or pages[number][0].page != "retry")  # 执行时会自己点「重试」
        if not steps:
            return None
        last_wait = LAST_WAIT_SECONDS if abandoned else max(LAST_WAIT_SECONDS, ended - self.tracker.released)
        steps = complete_pages(steps, self.page, self.size)
        if unread_formations(steps):  # 现在就说，别等执行到那里才停
            note = "有一仗没认出你选的是哪个阵型。请重新录一次，等画面停稳了再点阵型"
            self.note = f"{note}。{self.note}" if self.note else note
        return Recording(name, steps, last_wait, self.size, self.page)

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
            since = self.tracker.released
            self.tracker.press(now, *self._recorded(x, y))
            self._reading = [thread for thread in self._reading if thread.is_alive()]
            if len(self._reading) < MAX_READING:  # 点得太快就不记了：那是在同一个画面上连点
                self._reading.append(threading.Thread(
                    target=self._read_page, args=(len(self.tracker.steps), self.win, since, now, x, y),
                    daemon=True))
                self._reading[-1].start()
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

    def _watch(self):
        """录制时一直截图，只留最近几张：等你点了才截，截到的多半是点完之后的画面。"""
        while self.listening:
            began = _uptime()
            try:
                self._frames.append((began, capture(self.win)[0]))
            except Exception as exc:
                log.debug("录制时没截到图：%s", exc)
            time.sleep(max(0.05, FRAME_SECONDS - (_uptime() - began)))

    def _read_page(self, number: int, win, since: float, now: float, x: float, y: float):
        """认出点下去的时候是哪个画面、点的是哪个按钮。since 是上一下松开的时刻，再往前截的不看：那时还是上一个画面。

        先看点之前最后截的一张，再看点的时候截的：画面可能刚刚才出来，也可能点完马上就变了。哪一张上点中了按钮，就是哪一张。
        """
        try:
            late = []
            try:
                late.append(capture(win)[0])
            except Exception as exc:
                log.debug("点的时候没截到图：%s", exc)
            before = [img for began, img in tuple(self._frames) if since <= began <= now][:-3:-1]
            steady = now - since >= QUICK_SECONDS  # 不然上一下可能刚要换画面，点之前截的不能说明点的时候是哪个画面
            with self._reader:
                seen, read = None, []
                for i, img in enumerate([*before, *late]):
                    if i == 1 and i < len(before) and read[0][1].page != "unknown":
                        continue  # 更早的一张，只在最后一张截到换画面的动画时才看
                    scale = img.shape[1] / win.width
                    place = (x - win.x) * scale, (y - win.y) * scale
                    scene = next((scene for other, scene in read if _same(img, other)), None) \
                        or read_scene(read_screen(img)[0], float(img.shape[1]))
                    read.append((img, scene))
                    if scene.hit(*place):
                        seen = scene, *place
                        break
                    if scene.page in (*PASSED, "ship"):  # 点哪里都会过去，后面截到的是点完之后的画面：
                        return  # 刚好点在「前进」的位置上，也不是选了前进
                    if (steady or i >= len(before)) and (seen is None or seen[0].page == "unknown"):
                        seen = scene, *place
                        if scene.page in LABELLED and not scene.buttons and i == 0:
                            break
            if seen is None:
                return
            self._pages[number] = seen
            with self._saving:
                if seen[0].page == "sortie_prepare" and self._shots is None:
                    self._shots = 0
                elif seen[0].page == "unknown" and self._shots is not None and self._shots < MAX_SHOTS:
                    self._shots += 1
                    self.ctl.img = read[0][0]
                    self.ctl.save("record-unknown")
        except Exception as exc:
            log.debug("录制时没认出这一步的画面：%s", exc)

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
        self.steps, self.times = recording.steps, recording.times
        self._where = ""  # 做到第几次第几步
        self._released = 0.0  # 上一下松开的时刻
        self._looked = -math.inf  # 上次看画面的时刻
        self._retries = 0  # 这一趟点了几次「重试」
        self._shots: set[str] = set()  # 存过截图的出征画面，每种一张
        self._let_go, self._hurt = 0, False  # 替你放弃了几次夜战；最后一趟打完有舰船大破
        self._holding = False  # 现在归我们操作游戏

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
            self._take_hands()
            try:
                self._play()
            finally:
                inputs.hands.lends = False
                if self._holding:
                    inputs.hands.release()
            result, message = "done", f"共执行 {self.times} 次"
            if self._let_go:
                message += f"。有 {self._let_go} 次遇到夜战，录制里没有，都选了「放弃」"
            if self._hurt:
                message += "。有舰船大破，记得修理"
            if self._unanswered and not self.recording.sails:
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

    def _take_hands(self):
        _take_hands(self._stop.is_set)
        self._holding = True

    def _progress(self, message: str):
        self.on_event("progress", {"message": message})

    def _play(self):
        recording = self.recording
        self._progress("正在找游戏窗口…")
        self._open_game()
        if not same_shape(recording.size, self.ctl.win):
            raise Halted("游戏窗口的形状和录制时不一样，按钮位置对不上。把窗口调回原来的样子，或者重新录一次")
        if why := cannot_play(self.steps):
            raise Halted(why)
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])
        try:
            for turn in range(1, self.times + 1):
                turn_name = self._where = f"第 {turn}/{self.times} 次"
                self._tell()
                self._retries = 0
                self._check_start(START_LOOKS if turn == 1 else REPEAT_LOOKS)
                if turn == 1:
                    self._watch_idle()
                elif recording.page in ASHORE and inputs.hands.wanted.is_set():
                    self._let_guard_collect()
                inputs.hands.lends = turn < self.times and recording.page in ASHORE
                self._released = time.monotonic()
                number = 0
                while number < len(self.steps):
                    step = self.steps[number]
                    self._where = f"{turn_name}的第 {number + 1}/{len(self.steps)} 步"
                    self._tell()
                    if self._hurt and step.button == DEPART:
                        raise Halted(HURT_TEXT)
                    if recording.sails and step.page:
                        self._await(number)
                    self._do(step)
                    number += 1
                    if step.button == DEPART:
                        self._where = turn_name
                        number = self._sail(number)
                if self._hurt and turn < self.times:
                    raise Halted(HURT_TEXT)
                if turn < self.times:
                    self._wait_until(self._released + self._vary(recording.last_wait))
        finally:
            awake.terminate()

    def _tell(self, doing: str = "在后台执行"):
        self._progress(f"{self._where} · {doing}，可以照常用电脑")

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

    # ----- 两次之间让值守收远征 -----
    def _let_guard_collect(self):
        """值守在等着收远征：让它先收取、续派，收完回到原来的画面，接着做下一次。"""
        page, before = self.recording.page, None
        for _ in range(REPEAT_LOOKS):
            scene, tab, last = self._scene(), self._tab() if page != "home" else "", before
            before = self._middle() if scene.page == page and (tab or page == "home") else None
            # 没有编号的（战役）回来以后要拿画面核对，等停稳了再记
            if before and (page == "home" or scene.place or (last and self._same(last, before))):
                break
            self._wait_until(time.monotonic() + LOOK_SECONDS)
        else:
            log.info("%s：值守要收远征，但没认出现在是哪个画面，怕回不来，下一次再让它收", self._where)
            return
        log.info("%s之前，先让值守收远征", self._where)
        self._progress(f"{self._where}之前先收远征，收完自动接着执行")
        stuck = ""
        for patience in STUCK_PATIENCE:
            if stuck:  # 网络慢的时候，它会留着没点完的结算，下一轮接着点
                log.info("值守停在%s，让它再来一次", stuck)
                inputs.hands.wanted.set()
            self._holding = False
            came = inputs.hands.lend(lambda seconds: self._wait_until(time.monotonic() + seconds))
            self._take_hands()
            stuck = self._come_back(tab, scene.place, before, patience)
            if not stuck:
                self._tell()
                return
            if not came:
                break
        self._give_up(f"收完远征，没能回到{PAGE_NAMES[page]}，现在停在{stuck}")

    def _tab(self) -> str:
        """顶上选中的是哪个标签，看颜色；都没有选中时返回空。"""
        width = self.ctl.width
        chosen = [word for word, (x, y) in TABS.items() if self.ctl.tab_selected(TextBox(word, 1.0, x * width, y * width, 0, 0))]
        return chosen[0] if len(chosen) == 1 else ""

    def _middle(self) -> tuple:
        """画面中间那一块，和上面的字。"""
        img, (top, bottom) = self.ctl.img, (int(edge * self.ctl.width) for edge in BAND)
        return background.shrink(img[top:bottom]), {
            norm(box.text) for box in self.ctl.boxes if top < box.y < bottom and len(norm(box.text)) >= 3}

    def _same(self, before: tuple, after: tuple) -> bool:
        """字也要一样：战役换了难度，画面几乎不变。"""
        return background.changed(before[0], after[0]) <= SAME_CELLS + 2 * self._idle and before[1] <= after[1]

    def _come_back(self, tab: str, place: str, before: tuple, patience: float) -> str:
        """值守收完停在远征页。回到走之前的画面，核对还是同一张地图；不是就停，不能打错地方。

        停在不认识的画面时什么都不点，过 patience 秒还这样就返回它的名字；回来了返回空。
        """
        page = self.recording.page
        began = known = seen = time.monotonic()
        pressed, wrong = -math.inf, 0
        while True:
            scene, now = self._scene(), time.monotonic()
            spent, seen = now - seen, now
            away = spent > AWAY_SECONDS
            there = scene.page == page and (page == "home" or self._tab() == tab)
            if there and (page == "home" or (scene.place == place if place else self._same(before, self._middle()))):
                return ""
            target = None if there else self._way_back(scene.page, tab)
            if there or target is not None:
                known = now
            elif away:
                known += spent
            elif now - known > patience:
                return scene_name(scene.page)
            if away or known != now:
                began += spent  # 等它重新连接、等窗口回来、停在不认识的画面，都不算
            if there and place and scene.place:
                wrong += 1
                if wrong >= REPEAT_LOOKS:
                    self._give_up(f"收完远征回来，地图停在 {scene.place}，不是 {place}。选回 {place} 再执行")
            if now - began > PAGE_PATIENCE:
                self._give_up("收完远征回来，画面和原来的不一样，没有接着点。选回原来的关卡再执行" if there else
                              f"收完远征，没能回到{PAGE_NAMES[page]}，现在停在{scene_name(scene.page)}")
            if target is not None and now - pressed > PRESS_AGAIN and self._press(target):
                pressed = time.monotonic()
            self._wait_until(time.monotonic() + LOOK_SECONDS)

    def _way_back(self, page: str, tab: str):
        """从现在的画面回去，下一下点哪里；不认识的画面不点。tab 为空是要回港口。"""
        if page == "prepare" or (page in ("expedition", "sortie") and not tab):
            return BACK_SPOT
        if page in ("expedition", "sortie"):
            return TABS[tab]
        if page == "home":
            words = [box for box in self.ctl.boxes if norm(box.text) == "出征" and box.y > 0.6 * self.ctl.width]
            return words[0] if len(words) == 1 else None
        return None

    def _look(self) -> str:
        """看一眼画面。断线时不能照着点：点到「确定」会顶掉你在别的设备上的登录。

        正在重新连接就等它连上，之后把上一下当作刚刚松开：游戏刚恢复，录下的间隔要从头等。
        """
        lost, looks = None, 0
        while looks < REPEAT_LOOKS or (lost is not None and time.monotonic() - lost < RECONNECT_PATIENCE):
            looks += 1
            status, _, detail = self.ctl.probe()
            self._looked = _clock()
            if status == "disconnected":
                raise Halted("游戏提示账号在别的设备登录，或者连接断开了")
            if status == "game_not_running":
                raise Halted(detail)
            if status == "window_missing":
                self._window()
                lost = lost and time.monotonic()  # 看不到窗口的时间不算在重新连接里
            elif status not in ("reconnecting", "error"):
                if lost is not None:
                    self._released = time.monotonic()
                return status
            if status == "reconnecting" and lost is None:
                lost = time.monotonic()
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

    # ----- 有出征的操作 -----
    def _scene(self) -> Scene:
        """看一眼现在是哪个画面。游戏提示网络不通时替你点「重试」。"""
        retries = self._retries
        while True:
            self._look()
            scene = read_scene(self.ctl.boxes, self.ctl.width)
            if scene.page != "retry":
                if self._retries != retries:
                    self._tell()
                if scene.page == "battle_result" and not scene.hurt:  # 普通屏幕上标记的字太小，放大再认一次
                    scene = replace(scene, hurt=any(map(damaged, self.ctl.reread_left(BADGE_SIDE))))
                return scene
            self._retries += 1
            if self._retries > RETRIES:
                raise Halted("游戏一直提示网络不通，点了很多次「重试」都没有用")
            log.info("游戏提示网络不通，点「重试」")
            self._tell("网络不通，正在重试")
            self._press(scene.buttons[RETRY])
            self._wait_until(time.monotonic() + RETRY_SECONDS)

    def _await(self, number: int):
        """等录制时的那个画面出来再点。上一下没有点中就再点一次；一直不来就停，不在别的画面上点。"""
        step, before = self.steps[number], self.steps[number - 1] if number else None
        following = self.steps[number + 1] if number + 1 < len(self.steps) else None
        moved = before is not None and before.page != step.page
        began, again = time.monotonic(), 1
        while True:
            asked, retries = time.monotonic(), self._retries
            scene, now = self._scene(), time.monotonic()
            if self._retries != retries:
                began, again = now, 1
            elif now - asked > AWAY_SECONDS:
                began += now - asked
            why = refusal(scene) if scene.page != "sortie_prepare" or step.button == DEPART else ""  # 别的可能就是去修理
            if why and now - began > DIALOG_PATIENCE:
                self._give_up(why)
            right = scene.page == step.page and not why
            if right and step.page == "sortie" and step.button and following and following.page == "sortie_prepare":
                if scene.place and scene.place != step.button:
                    raise Halted(f"录制时出征的是 {step.button}，现在选的是 {scene.place}。先选回 {step.button}")
                right = bool(scene.place)  # 没认出是哪张地图，再看一眼
            if right:
                break
            if now - began > PAGE_PATIENCE:
                if scene.page == step.page:
                    self._give_up(f"没认出现在选的是什么，录制时是 {step.button}。到游戏里看一眼")
                self._give_up(f"这一步是在{scene_name(step.page)}点的，现在停在{scene_name(scene.page)}")
            if moved and scene.page == before.page and now - self._released > PRESS_AGAIN and again < PRESSES:
                again += 1
                self._do(replace(before, wait=0.0))
            self._wait_until(time.monotonic() + LOOK_SECONDS)
        if moved or before is None:  # 画面来得晚，也留一点反应时间
            self._released = max(self._released, time.monotonic() + min(REACT_SECONDS, step.wait) - step.wait)

    def _sail(self, number: int) -> int:
        """出征之后看着画面打完这一趟。返回回来之后接着做第几步（从 0 数起）。"""
        voyage = Voyage(self.steps, number, self._spot)
        try:
            page = self._at_sea(voyage)
        finally:
            self._let_go += voyage.let_go
        place = next((step.button for step in reversed(self.steps[:number]) if step.page in ASHORE), "")
        self._hurt = voyage.hurt and place != EXERCISE  # 演习里打成大破，回来还是好的
        return voyage.next_ashore(page)

    def _at_sea(self, voyage: Voyage) -> str:
        page = known = "sortie_prepare"  # 现在的画面；上一个认得出来的画面
        act = Act("press", button=DEPART)  # 刚刚点过一次
        began = seen = moved = time.monotonic()  # 这个画面从什么时候开始、最后一次看到；上一次有进展
        pressed, presses, looks, due = self._released, 1, 0, 0.0
        while True:
            asked, retries = time.monotonic(), self._retries
            scene, now = self._scene(), time.monotonic()
            if self._retries != retries:  # 点过的多半没有送到：等一等，画面没变就再点
                seen, pressed, presses = now, now, min(presses, 1)
            if now - asked > AWAY_SECONDS:
                began, moved, seen, pressed = began + now - asked, moved + now - asked, now, now
            voyage.notice(scene)
            if scene.page == page:
                seen, looks = now, looks + 1
            elif scene.page == "unknown" and now - seen <= (
                    DETOUR_SECONDS if presses and act and act.button == DETOUR else FLICKER_SECONDS):
                looks = 0
            else:
                page, act, began, seen, presses, looks = scene.page, None, now, now, 0, 1
                if page not in ("unknown", known):
                    known, moved = page, now
                    self._tell(scene_name(page))
            if looks >= SURE_LOOKS:
                if act is None:
                    act = voyage.decide(scene)
                    due = began + (RESULT_SECONDS if page == "battle_result" else self._vary(min(act.wait, REACT_SECONDS)))
                    self._keep("after-result" if act.kind == "tap" and page == "unknown" else page)
                    log.info("%s：%s%s", self._where, scene_name(page), f"，点「{act.button}」" if act.button else "")
                if act.kind == "stop":
                    self._give_up(act.note)
                if act.kind == "home":
                    return page
                if voyage.hurt and act.button in (ADVANCE, DEPART):  # 决定之后才看清的也算
                    self._give_up(HURT_AHEAD if act.button == ADVANCE else REFUSED["refused"])
                if act.kind != "wait":
                    tapping, passing = page == "unknown", act.kind == "tap" or page in PASSED
                    if presses:
                        due = pressed + (SLOW_TAP if tapping and presses >= TAPS else PASS_AGAIN if passing else PRESS_AGAIN)
                    if now >= due:
                        if tapping and presses >= 2 * TAPS:
                            act = Act("wait")
                        elif presses >= (PASSES if passing else PRESSES):
                            if now - pressed > PAGE_PATIENCE:
                                self._give_up(f"在{scene_name(page)}点了几次都没有反应")
                        elif self._act(act, scene, now - (pressed if presses else began),
                                       PAGE_PATIENCE if presses else BUTTON_PATIENCE):
                            pressed, moved, presses = self._released, self._released, presses + 1
            if now - moved > SEA_PATIENCE:
                self._give_up(f"等了 {SEA_PATIENCE / 60:.0f} 分钟，一直停在{scene_name(page)}")
            slow = act is not None and act.kind == "wait" and page in ("unknown", "battle", "sailing")
            self._wait_until(time.monotonic() + (IDLE_LOOK_SECONDS if slow else LOOK_SECONDS))

    def _act(self, act: Act, scene: Scene, waited: float, patience: float) -> bool:
        """点下去。按钮这一眼没认出来，或者窗口刚刚动过，就先不点，返回 False；一直认不出来就停。

        「点击继续」的位置是固定的，没认出来也能点。战斗结果要多等一会儿：点早了，大破的标记还没看清就过去了。
        """
        if act.kind == "step":
            self._do(replace(act.step, wait=0.0))
            return True
        box = scene.buttons.get(act.button or (scene.hit(*self._spot(act.step)) if act.step else ""))
        unread = PRESS_AGAIN if scene.page == "battle_result" else PASS_AGAIN
        if act.kind == "tap" or (box is None and act.button == CONTINUE and waited > unread):
            return self._press(CONTINUE_SPOT)
        if box is None:
            if waited > patience:
                self._give_up(f"在{scene_name(scene.page)}没有找到「{act.button}」" if act.button else
                              f"录下的位置对不上{scene_name(scene.page)}上的按钮，没有点。重新录一次就好")
            return False
        return self._press(box)

    def _press(self, target) -> bool:
        """在后台点一个认出来的字框，或者截图上的一个位置（按宽度算）。看完画面之后窗口动过就不点。"""
        self._wait_until(0.0)  # 看画面的时候你点了游戏或者「停止」，就不点了
        seen, win = self.ctl.win, self._window()
        if self._looked == -math.inf or (win.width, win.height) != (seen.width, seen.height):
            return False
        if isinstance(target, tuple):
            x, y, w, h = (self.ctl.width * part for part in (*target, 0.03, 0.01))
        else:
            x, y, w, h = target.x, target.y, target.w, target.h
        hold = 0.09
        if self.realistic:
            x, y = x + random.uniform(-0.3, 0.3) * w, y + random.uniform(-0.3, 0.3) * h
            hold = random.uniform(0.07, 0.13)
        x, y = win.x + x / self.ctl.scale, win.y + y / self.ctl.scale
        if not on_screen(x, y):
            raise Halted("要点的位置在屏幕外面，请把整个游戏窗口移到屏幕里")
        self._released = background.press(win, [(0.0, x, y)], hold)
        return True

    def _spot(self, step: Step) -> tuple[float, float]:
        """录下的位置在这张截图里是哪个像素。"""
        win = self.ctl.win
        x, y = to_screen(*step.path[0][1:], self.recording.size, win)
        return (x - win.x) * self.ctl.scale, (y - win.y) * self.ctl.scale

    def _keep(self, page: str):
        """每种出征画面存一张截图：认错了、没见过的，以后才有得查。"""
        if page not in self._shots and len(self._shots) < MAX_SHOTS:
            self._shots.add(page)
            self._save(page)

    def _save(self, name: str):
        try:
            self.ctl.save(f"sortie-{name}")
        except Exception as exc:
            log.debug("出征画面没有存下来：%s", exc)

    def _give_up(self, message: str):
        self._save("stopped")
        raise Halted(message)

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
