"""录制和执行的离线测试：窗口、画面、鼠标和时钟都是假的，不监听也不点击真正的鼠标。"""
import threading
import types
import unittest
from unittest import mock

try:
    import AppKit as kit

    from wsgr_bot import recorder as recorder_mod
    from wsgr_bot.recorder import Player, Recorder
    from wsgr_bot.recording import Recording, Step
except ImportError as exc:
    raise unittest.SkipTest(f"没有运行所需的依赖：{exc}")

inputs, background = recorder_mod.inputs, recorder_mod.background
DOWN, DRAG, UP = kit.NSEventTypeLeftMouseDown, kit.NSEventTypeLeftMouseDragged, kit.NSEventTypeLeftMouseUp
SCROLL = kit.NSEventTypeScrollWheel
GAME = types.SimpleNamespace(pid=7, x=100.0, y=50.0, width=1051.0, height=820.0)


def tap(wait, x, y, hold=0.1):
    return Step(wait, hold, ((0.0, x, y),))


def from_you(event):
    """当作是鼠标发出的，不是本程序发出的。"""
    recorder_mod.Quartz.CGEventSetIntegerValueField(event, recorder_mod.Quartz.kCGEventSourceUnixProcessID, 501)
    return event


class FakeGame:
    """代替 Controller：按脚本给出每次看到的画面。"""
    bundle_id = "game"

    def __init__(self, pages=()):
        self.pages, self.looks = list(pages), 0
        self.win, self.running = None, True
        self.yield_to_user = True

    def _game_pid(self):
        return GAME.pid if self.running else None

    def _ensure_window(self):
        self.win = GAME

    def probe(self):
        self.looks += 1
        page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0] if self.pages else "home"
        return page, None, ""


class RecorderCase(unittest.TestCase):
    def setUp(self):
        # 最先登记的最后执行：录制器都关掉之后再检查
        self.addCleanup(lambda: self.assertFalse(inputs.hands.locked(), "鼠标没有让出来，值守会一直等"))
        self.now = 1000.0
        self.front = GAME.pid
        self.window = types.SimpleNamespace(**vars(GAME))
        self.covered = None
        self.game = FakeGame()

        def verify(win, x, y):
            if self.covered:
                raise recorder_mod.CaptureError("被挡住了", blocker=self.covered)
            if not (win.x <= x < win.x + win.width and win.y <= y < win.y + win.height):
                raise recorder_mod.CaptureError("不在窗口里")

        def activate(pid):
            self.front = pid
            self.on_activate()

        self.on_activate = lambda: None

        for target, name, value in (
            (recorder_mod, "find_game_window", lambda bundle: self.window), (recorder_mod, "verify_target", verify),
            (inputs, "activate_pid", activate), (inputs, "frontmost_pid", lambda: self.front),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class RecordCase(RecorderCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(recorder_mod, "_uptime", lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.monitors, self.changes = [], []
        event = types.SimpleNamespace(
            addGlobalMonitorForEventsMatchingMask_handler_=lambda mask, handler: self.monitors.append(handler) or handler,
            removeMonitor_=self.monitors.remove)
        self.naps, self.watch, self.watching = [], Recorder._watch, threading.Event()
        self.shown = []  # 点的那一刻，画面上的字
        clock = types.SimpleNamespace(sleep=self.naps.append, monotonic=lambda: self.now)
        for target, name, value in (
            (recorder_mod.kit, "NSEvent", event), (recorder_mod, "time", clock),
            (recorder_mod, "capture", lambda win: (types.SimpleNamespace(shape=(1640, 2102, 3), boxes=self.shown), 2.0)),
            (recorder_mod, "read_screen", lambda img: (img.boxes, None)), (Recorder, "_watch", lambda recorder: self.watching.set()),
            (recorder_mod, "_same", lambda img, other: img.boxes == other.boxes),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self):
        self.recorder = Recorder(self.game, lambda: self.changes.append(self.recorder.count))
        self.addCleanup(self.recorder.close)
        self.recorder.listen()
        self.recorder.prepare()
        return self.recorder

    def click(self, x, y, *, after=1.0):
        self.now += after
        self.recorder.handle(DOWN, self.now, x, y)
        self.now += 0.1
        self.recorder.handle(UP, self.now, x, y)

    def activate(self, pid):
        """系统通知哪个应用到了最前面。"""
        self.front = pid
        app = types.SimpleNamespace(processIdentifier=lambda: pid)
        self.recorder.clicks._app_activated(types.SimpleNamespace(userInfo=lambda: {kit.NSWorkspaceApplicationKey: app}))


class RecordTests(RecordCase):
    def test_records_clicks_in_the_game(self):
        self.front = 1
        recorder = self.start()
        self.assertEqual((self.front, inputs.hands.locked(), len(self.monitors)), (GAME.pid, True, 1))
        self.click(600, 450)
        self.click(300, 250, after=2.0)
        self.now += 4.0
        recording = recorder.finish("日常")
        self.assertEqual((recording.name, recording.page, recording.size), ("日常", "home", (1051.0, 820.0)))
        self.assertEqual([step.path[0][1:] for step in recording.steps], [(500, 400), (200, 200)])
        self.assertAlmostEqual(recording.steps[1].wait, 2.0)
        self.assertAlmostEqual(recording.last_wait, 4.0)
        self.assertEqual((self.changes, self.monitors), ([1, 2], []))

    def test_only_the_picture_of_the_game_counts(self):
        recorder = self.start()
        self.click(600, 60)  # 标题栏
        self.click(5, 5)  # 别的窗口
        self.covered = "「微信」的窗口"
        self.click(600, 450)
        self.window = None
        self.click(600, 450)
        self.assertIsNone(recorder.finish("空"))

    def test_window_moved_while_recording(self):
        recorder = self.start()
        self.click(600, 450)
        self.window = types.SimpleNamespace(**{**vars(GAME), "x": 0.0, "y": 0.0})
        self.click(500, 400)
        self.assertEqual(len({step.path for step in recorder.finish("挪过").steps}), 1)

    def test_drag(self):
        recorder = self.start()
        recorder.handle(DOWN, 1001.0, 600, 650)
        recorder.handle(DRAG, 1001.2, 600, 550)
        recorder.handle(UP, 1001.4, 600, 450)
        (step,) = recorder.finish("拖动").steps
        self.assertEqual([spot[1:] for spot in step.path], [(500, 600), (500, 500), (500, 400)])

    def test_click_that_only_brings_the_game_back_is_not_recorded(self):
        recorder = self.start()
        self.activate(1)
        self.click(600, 450)  # 通知还没到
        self.assertIn("切回游戏的那一下没有录", recorder.note)
        recorder.note = ""
        self.activate(1)
        self.now += 1
        pressed = self.now
        self.now += 0.05
        self.activate(GAME.pid)  # 通知先到了，但时间在按下之后
        recorder.handle(DOWN, pressed, 600, 450)
        recorder.handle(UP, self.now, 600, 450)
        self.assertEqual(recorder.count, 0)
        self.click(600, 450)
        self.assertEqual(recorder.count, 1)
        self.assertIn("没有录", recorder.note)  # 接着点了别的也不收起来，不然录漏了都不知道

    def test_clicking_as_soon_as_the_game_shows_up_is_recorded(self):
        """游戏一到最前面就点了：那时后台线程还没有回到界面。"""
        self.front = 1
        self.on_activate = lambda: (self.activate(GAME.pid), self.click(600, 450, after=0.2))
        self.game.pages = ["home", "sortie"]
        recorder = self.start()
        self.assertEqual((recorder.count, recorder.note, recorder.page), (1, "", "home"))
        self.assertAlmostEqual(recorder.finish("快").steps[0].wait, 0.2)

    def test_clicking_before_the_start_page_was_read_is_pointed_out(self):
        look = self.game.probe
        self.game.probe = lambda: (self.click(600, 450), self.click(5, 5), look())[-1]
        recorder = self.start()
        self.assertEqual((recorder.count, self.game.looks), (0, 1))
        self.assertIn("点得太早", recorder.note)

    def test_clicks_before_the_game_was_opened_do_not_matter(self):
        self.recorder = Recorder(self.game, lambda: None)
        self.recorder.listen()
        self.addCleanup(self.recorder.close)
        self.click(600, 450)  # 还在等值守的这一轮做完，点的多半就是值守自己
        self.recorder.prepare()
        self.assertEqual((self.recorder.count, self.recorder.note), (0, ""))

    def test_scrolling_is_pointed_out(self):
        recorder = self.start()
        for _ in range(50):
            self.now += 0.01
            recorder.handle(SCROLL, self.now, 600, 450)
        self.assertIn("滚轮", recorder.note)
        self.assertEqual(self.changes, [0])

    def test_every_kind_of_missing_action_stays_in_the_note(self):
        recorder = self.start()
        self.activate(1)
        self.click(600, 450)
        self.now += 1
        recorder.handle(SCROLL, self.now, 600, 450)
        self.assertRegex(recorder.note, "滚轮不会录下.*。切回游戏的那一下没有录")

    def test_clicks_in_a_window_of_another_shape_are_not_recorded(self):
        """只记了开始时的大小；形状变了，位置就换算不回去。"""
        recorder = self.start()
        self.click(600, 450)
        self.window = types.SimpleNamespace(**{**vars(GAME), "width": 1512.0})
        self.click(600, 450)
        self.assertEqual(recorder.count, 1)
        self.assertIn("形状变了", recorder.note)

    def test_fingers_resting_on_the_trackpad_are_not_scrolling(self):
        recorder = self.start()
        wheel = from_you(recorder_mod.Quartz.CGEventCreateScrollWheelEvent(None, 0, 1, 0))
        recorder_mod.Quartz.CGEventSetLocation(wheel, (600, 450))
        for delta, noted in ((0.0, False), (2.0, True)):
            self.now += 1
            self.monitors[0](types.SimpleNamespace(
                CGEvent=lambda: wheel, type=lambda: SCROLL, timestamp=lambda: self.now,
                scrollingDeltaX=lambda: 0.0, scrollingDeltaY=lambda: delta))
            self.assertEqual(bool(recorder.note), noted)

    def test_forgotten_recording_does_not_keep_the_idle_time(self):
        recorder = self.start()
        self.click(600, 450)
        self.now += 700
        self.assertAlmostEqual(recorder.idle_seconds(), 700)
        self.assertEqual(recorder.finish("忘了", abandoned=True).last_wait, recorder_mod.LAST_WAIT_SECONDS)

    def test_start_page_gets_a_second_look(self):
        for pages, expected in ((["unknown", "home"], "home"), (["error", "unknown"], ""), (["danger"], "")):
            with self.subTest(pages=pages):
                self.game.pages, self.naps[:] = pages, []
                recorder = self.start()
                self.assertEqual((recorder.page, self.naps), (expected, [recorder_mod.SECOND_LOOK_SECONDS]))
                recorder.close()

    def test_failing_to_prepare_gives_the_mouse_back(self):
        self.game.running = False
        with self.assertRaisesRegex(recorder_mod.Halted, "游戏没有运行"):
            self.start()
        self.recorder.close()
        self.assertFalse(inputs.hands.locked())
        self.assertEqual(self.monitors, [])

    def test_cancelling_leaves_the_game_where_it_is(self):
        """不管是刚拿到鼠标时，还是正在看画面时取消，都不再把游戏切到最前面。"""
        self.front = 1
        recorder = Recorder(self.game, lambda: None)
        recorder.cancelled = True
        with self.assertRaises(recorder_mod.Interrupted):
            recorder.prepare()
        recorder = Recorder(self.game, lambda: None)
        self.addCleanup(recorder.close)
        self.game.probe = lambda: (setattr(recorder, "cancelled", True), ("home", None, ""))[-1]
        with self.assertRaises(recorder_mod.Interrupted):
            recorder.prepare()
        self.assertEqual((self.front, recorder.listening), (1, False))

    def test_waits_for_the_round_in_progress_and_can_be_cancelled(self):
        recorder = Recorder(self.game, lambda: None)
        with inputs.hands, mock.patch.object(inputs, "hands", mock.Mock(acquire=mock.Mock(return_value=False))) as hands:
            hands.acquire.side_effect = lambda timeout: setattr(recorder, "cancelled", True)
            with self.assertRaises(recorder_mod.Interrupted):
                recorder.prepare()
            recorder.close()
            hands.release.assert_not_called()

    def test_errors_while_listening_are_logged_not_raised(self):
        self.start()
        with self.assertLogs("wsgr_gui", "ERROR"):
            self.monitors[0](None)

    def test_real_mouse_event_uses_screen_coordinates_from_the_top(self):
        recorder = self.start()
        event = from_you(recorder_mod.Quartz.CGEventCreateMouseEvent(
            None, recorder_mod.Quartz.kCGEventLeftMouseDown, (600, 450), 0))
        self.monitors[0](types.SimpleNamespace(CGEvent=lambda: event, type=lambda: DOWN, timestamp=lambda: self.now + 1))
        self.assertEqual(recorder.tracker._path, [(0.0, 500, 400)])


class PlayCase(RecorderCase):
    def setUp(self):
        super().setUp()
        self.presses, self.events = [], []
        self.picture, self.answers = 0, True  # 画面；点了有没有反应
        self.slept = 0.0  # 电脑睡过多久
        self.on_press = lambda: None
        case = self

        class Stop:
            """代替 threading.Event：等待只推进假时钟。"""
            flag = False

            def is_set(self):
                return self.flag

            def set(self):
                self.flag = True

            def wait(self, seconds):
                if not self.flag:
                    case.now += max(seconds, 0.001)
                return self.flag

        def press(win, path, hold):
            case.assertIs(win, case.window)
            case.presses.append((round(case.now, 3), path, hold))
            case.now += hold
            case.picture += case.answers
            released = case.now
            case.on_press()
            return released

        def glance(win):
            case.now += 0.15
            return case.picture

        self.Stop = Stop
        for target, name, value in (
            (recorder_mod, "time", types.SimpleNamespace(monotonic=lambda: self.now)),
            (recorder_mod, "on_screen", lambda x, y: y < 1080), (recorder_mod.subprocess, "Popen", mock.Mock()),
            (recorder_mod, "_clock", lambda: self.now + self.slept), (background, "press", press), (background, "glance", glance),
            (background, "changed", lambda before, after: 500 * (before != after)),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def play(self, *steps, page="home", times=1, realistic=False, last_wait=2.0, prepare=lambda player: None):
        recording = Recording("日常", steps or (tap(1.0, 500, 400), tap(2.0, 200, 200)), last_wait, (1051.0, 820.0), page, times)
        player = Player(recording, self.game, realistic=realistic, on_event=lambda *event: self.events.append(event))
        player._stop = self.Stop()
        prepare(player)
        player.run()
        kind, data = self.events[-1]
        self.assertEqual(kind, "end")
        return data["result"], data["message"]

    def gaps(self):
        """相邻两次点击，从松开到按下隔了多久。"""
        return [round(after[0] - before[0] - before[2], 3) for before, after in zip(self.presses, self.presses[1:])]


class PlayTests(PlayCase):
    def test_exact_replay(self):
        self.window.x = 0.0  # 录完之后窗口挪过
        self.assertEqual(self.play(times=3), ("done", "共执行 3 次"))
        self.assertEqual([press[1] for press in self.presses], [[(0.0, 500, 450)], [(0.0, 200, 250)]] * 3)
        self.assertEqual([press[2] for press in self.presses], [0.1] * 6)
        self.assertEqual(self.gaps()[::2], [2.0] * 3)
        self.assertTrue(all(gap >= 3.0 for gap in self.gaps()[1::2]))  # 录下的最后 2 秒加上第一下之前的 1 秒
        self.assertEqual(self.front, GAME.pid)
        recorder_mod.subprocess.Popen.return_value.terminate.assert_called_once()

    def test_realistic_replay_varies_but_is_never_early_or_far_off(self):
        self.play(*[tap(1.0, 500, 400)] * 40, realistic=True)
        gaps, spots = self.gaps(), [press[1][0][1:] for press in self.presses]
        self.assertTrue(all(1.0 <= gap <= 1.3 for gap in gaps), gaps)
        self.assertGreater(len(set(gaps)), 30)
        self.assertGreater(len(set(spots)), 35)
        self.assertTrue(all(abs(x - 600) <= 3 and abs(y - 450) <= 3 for x, y in spots), spots)

    def test_drag_is_released_exactly_as_recorded(self):
        flick = Step(1.0, 0.2, ((0.0, 500, 600), (0.1, 500, 500), (0.2, 500, 400)))
        self.play(*[flick] * 20, realistic=True)
        self.assertEqual({(press[2], press[1][-1][0]) for press in self.presses}, {(0.2, 0.2)})

    def test_quick_taps_stay_quick(self):
        self.play(tap(1.0, 500, 400), tap(0.12, 500, 400, 0.01), realistic=True)
        self.assertLess(self.gaps()[0], 0.2)
        self.assertGreaterEqual(self.presses[1][2], recorder_mod.MIN_HOLD_SECONDS)

    def test_does_not_start_on_another_page(self):
        self.game.pages = ["expedition"]
        result, message = self.play(times=2)
        self.assertEqual((result, self.presses), ("failed", []))
        self.assertIn("录制是从港口开始的，现在停在远征页", message)
        self.assertIn("第 1/2 次", message)

    def test_waits_for_the_first_page_before_repeating(self):
        self.game.pages = ["home", "unknown", "unknown", "home"]
        self.assertEqual(self.play(times=2)[0], "done")
        self.game.pages, self.presses = ["home", "sortie"], []
        self.assertEqual(self.play(times=2)[0], "failed")
        self.assertEqual(len(self.presses), 2)

    def test_unknown_start_page_is_not_compared_but_dangerous_dialogs_stop_it(self):
        self.game.pages = ["unknown"]
        self.assertEqual(self.play(page="")[0], "done")
        self.game.pages, self.presses = ["danger"], []
        self.assertEqual(self.play(page=""), ("failed", recorder_mod.DANGER_TEXT.rstrip("。") + "。停在第 1/1 次"))
        self.assertEqual(self.presses, [])

    def test_lost_connection_stops_before_the_next_click(self):
        self.game.pages = ["home", "disconnected"]
        result, message = self.play(tap(1.0, 500, 400), tap(5.0, 200, 200))
        self.assertEqual((result, len(self.presses)), ("failed", 1))
        self.assertIn("别的设备登录", message)
        self.assertIn("第 2/2 步", message)

    def test_connection_is_checked_now_and_then_when_no_wait_is_long(self):
        self.game.pages = ["home", "disconnected"]
        result, message = self.play(*[tap(2.0, 500, 400)] * 10)
        self.assertEqual((result, len(self.presses)), ("failed", 1))
        self.assertIn("别的设备登录", message)

    def test_quick_clicks_are_not_held_up_by_checks(self):
        self.play(*[tap(0.4, 500, 400)] * 20)
        self.assertEqual(self.game.looks, 1)

    def test_even_quick_clicks_stop_after_a_while_when_the_connection_is_lost(self):
        self.game.pages = ["home", "disconnected"]
        self.assertEqual(self.play(*[tap(0.9, 500, 400)] * 60)[0], "failed")
        self.assertLess(self.presses[-1][0] - self.presses[0][0], recorder_mod.LONGEST_UNCHECKED + 1)

    def test_failed_look_is_repeated_and_explained(self):
        long = tap(5.0, 500, 400)
        self.game.pages = ["error", "home", "error", "home"]
        self.assertEqual(self.play(long)[0], "done")
        self.game.pages, self.presses = ["error"], []
        with mock.patch.object(self.game, "probe", lambda: ("error", None, "窗口截图失败")):
            result, message = self.play(long, page="")
        self.assertEqual((result, self.presses), ("failed", []))
        self.assertIn("窗口截图失败", message)

    def test_game_that_went_away_stops_it(self):
        looks = iter([("home", None, ""), ("game_not_running", None, "游戏没有运行。")])
        with mock.patch.object(self.game, "probe", lambda: next(looks)):
            result, message = self.play(tap(1.0, 500, 400), tap(5.0, 200, 200))
        self.assertEqual((result, len(self.presses)), ("failed", 1))
        self.assertIn("游戏没有运行", message)

    def test_dialogs_you_clicked_through_are_clicked_through_again(self):
        """打一仗就会出现「前进 / 返航」，那也算危险画面；录的时候就是这么点的。"""
        self.game.pages = ["home", "danger"]
        self.assertEqual(self.play(tap(1.0, 500, 400), tap(5.0, 200, 200))[0], "done")

    def test_reconnecting_is_waited_out(self):
        self.game.pages = ["home", "reconnecting", "reconnecting", "unknown"]
        self.assertEqual(self.play(tap(1.0, 500, 400), tap(5.0, 200, 200))[0], "done")
        self.assertGreaterEqual(self.gaps()[0], 3.0 + 2 + 5.0)  # 连上之后，录下的 5 秒从头等：页面这时才开始打开
        self.game.pages = ["home", "reconnecting"]
        self.assertIn("一直没有连上", self.play(tap(1.0, 500, 400), tap(5.0, 200, 200))[1])

    def test_stop(self):
        self.assertEqual(self.play(prepare=lambda player: player.stop())[0], "stopped")
        self.assertEqual(self.presses, [])

    def test_stop_while_the_guard_is_still_busy(self):
        def acquire(timeout):
            self.assertLess(len(tries), 3, "停不下来")
            tries.append(timeout)
            player_stop()
            return False

        tries, self.front = [], 1
        hands = mock.Mock(acquire=acquire, locked=lambda: True)
        with mock.patch.object(inputs, "hands", hands):
            def prepare(player):
                nonlocal player_stop
                player_stop = player.stop
            player_stop = None
            self.assertEqual(self.play(prepare=prepare)[0], "stopped")
        self.assertEqual((self.events[0][1]["message"], self.front), ("等值守的这一轮做完…", 1))
        hands.release.assert_not_called()

    def test_window_of_another_shape_is_refused(self):
        recording = Recording("旧", (tap(1.0, 5, 50),), 1.0, (1400.0, 820.0))
        player = Player(recording, self.game, realistic=False, on_event=lambda *event: self.events.append(event))
        player.run()
        self.assertIn("形状", self.events[-1][1]["message"])

    def test_drag_that_would_end_off_the_screen(self):
        self.window.y = 400.0  # 窗口往下挪过，终点到了屏幕外面，光标到不了
        result, message = self.play(Step(1.0, 0.4, ((0.0, 500, 300), (0.4, 500, 700))))
        self.assertEqual((result, self.presses), ("failed", []))
        self.assertIn("移到屏幕里", message)

    def test_window_that_changes_shape_on_the_way(self):
        self.on_press = lambda: setattr(self.window, "width", 1400.0)
        result, message = self.play()
        self.assertEqual((result, len(self.presses)), ("failed", 1))
        self.assertIn("形状变了", message)

    def test_you_keep_the_app_you_are_using(self):
        """游戏被别的窗口盖着也照点，不切到最前面；你的鼠标、键盘在做什么都不管。"""
        self.front, self.covered = 1, "「微信」的窗口"
        self.on_activate = lambda: self.fail("不该切换应用")
        self.assertEqual(self.play(times=3)[0], "done")
        self.assertEqual((self.front, len(self.presses)), (1, 6))
        self.assertIn("可以照常用电脑", self.events[-2][1]["message"])

    def test_restoring_a_minimised_game_gives_you_your_app_back(self):
        def restore():
            self.front, self.game.win = GAME.pid, GAME

        def refuse():
            self.front = GAME.pid
            raise RuntimeError("目标应用没有进入前台。")

        self.front = 1
        with mock.patch.object(self.game, "_ensure_window", restore):
            self.assertEqual(self.play()[0], "done")
            self.assertEqual(self.front, 1)
            self.on_activate = refuse
            self.presses, players = [], []
            self.on_press = lambda: self.user_click(players[0], 600, 450)
            with self.assertLogs("wsgr_gui", "WARNING"):  # 切不回去也照样执行；这时游戏在最前面，你点它一样会停
                self.assertIn("你在游戏里点了鼠标", self.play(prepare=players.append)[1])
            self.assertEqual(len(self.presses), 1)

    def user_click(self, player, x, y, *, mark=from_you):
        event = mark(recorder_mod.Quartz.CGEventCreateMouseEvent(None, recorder_mod.Quartz.kCGEventLeftMouseDown, (x, y), 0))
        player.clicks._received(types.SimpleNamespace(CGEvent=lambda: event, type=lambda: DOWN, timestamp=lambda: self.now))

    def switch(self, player, pid):
        app = types.SimpleNamespace(processIdentifier=lambda: pid)
        with mock.patch.object(recorder_mod, "_uptime", lambda: self.now):
            player.clicks._app_activated(types.SimpleNamespace(userInfo=lambda: {kit.NSWorkspaceApplicationKey: app}))

    def test_only_your_own_clicks_in_the_game_stop_it(self):
        def switch_then_click(player):
            self.switch(player, GAME.pid)
            self.user_click(player, 600, 450)

        for name, front, action, stops in (
            ("在游戏里点", GAME.pid, lambda player: self.user_click(player, 600, 450), True),
            ("点标题栏", GAME.pid, lambda player: self.user_click(player, 600, 60), False),
            ("点别的窗口", GAME.pid, lambda player: self.user_click(player, 5, 5), False),
            ("点一下把游戏切到前面", 1, switch_then_click, False),
            ("系统还没说切过来", 1, lambda player: self.user_click(player, 600, 450), False),
            ("本程序自己点的", GAME.pid, lambda player: self.user_click(player, 600, 450, mark=lambda event: event), False),
            ("游戏已经退到后面", GAME.pid,
             lambda player: (self.switch(player, 1), self.user_click(player, 600, 450)), False),
        ):
            with self.subTest(name):
                self.front, self.presses[:] = front, []

                def prepare(player):
                    self.on_press = lambda: action(player) if len(self.presses) == 1 else None

                result, message = self.play(prepare=prepare)
                self.assertEqual((result, len(self.presses)), ("failed", 1) if stops else ("done", 2))
                self.assertEqual("你在游戏里点了鼠标" in message, stops)

    def test_clicks_before_it_started_do_not_count(self):
        self.assertEqual(self.play(prepare=lambda player: (
            setattr(player.clicks, "front", True), self.user_click(player, 600, 450)))[0], "done")

    def leave_after_first_click(self, seconds):
        """点完第一下，窗口离开这么久。"""
        window, back = self.window, [None]

        def leave():
            if len(self.presses) == 1:
                self.window, back[0] = None, self.now + seconds

        def find(bundle):
            if back[0] is not None and self.now >= back[0]:
                self.window = window
            return self.window

        self.on_press = leave
        return mock.patch.object(recorder_mod, "find_game_window", find)

    def test_waits_while_the_window_is_away(self):
        """最小化了、在别的桌面：等它回来，录下的间隔从头等，免得游戏刚恢复就点。"""
        for away, wait in ((60, 2.0), (60, 30.0), (8, 2.0)):
            with self.subTest(away=away, wait=wait), self.leave_after_first_click(away):
                self.presses, self.events = [], []
                self.assertEqual(self.play(tap(1.0, 500, 400), tap(wait, 200, 200))[0], "done")
                self.assertGreaterEqual(self.gaps()[0], away + wait)
                self.assertLess(self.gaps()[0], away + wait + 5)
                waiting = [data["remind"] for kind, data in self.events if kind == "waiting"]
                self.assertEqual(waiting, [False, True][:1 + (away > recorder_mod.GONE_REMIND)])  # 等久了提醒一次，不反复提醒
                kinds = [kind for kind, _ in self.events]
                self.assertIn("progress", kinds[len(kinds) - kinds[::-1].index("waiting"):])  # 回来后不再说在等

    def test_looks_before_clicking_once_the_window_is_back(self):
        """离开的时候可能已经断线了：不能照着点，点到「确定」会顶掉别的设备上的登录。"""
        for wait in (0.5, 2.0, 5.0):
            with self.subTest(wait=wait), self.leave_after_first_click(400):
                self.presses, self.now = [], 1000.0
                with mock.patch.object(self.game, "probe", lambda: (
                        "disconnected" if self.now > 1200 else "home", None, "")):
                    result, message = self.play(tap(1.0, 500, 400), tap(wait, 200, 200))
                self.assertEqual((result, len(self.presses)), ("failed", 1))
                self.assertIn("别的设备登录", message)

    def test_looks_before_clicking_after_the_computer_slept(self):
        def sleep():
            self.slept, self.game.pages = 3600.0, ["disconnected"]

        self.on_press = lambda: sleep() if len(self.presses) == 2 else None
        self.assertEqual(self.play(*[tap(0.5, 500, 400)] * 5)[0], "failed")
        self.assertEqual(len(self.presses), 2)

    def test_game_on_another_desktop_is_explained_at_once(self):
        """切到游戏会换桌面，切回来又看不到它了：不白等十分钟。"""
        self.front = 1
        with mock.patch.object(self.game, "_ensure_window", lambda: (
                setattr(self, "front", GAME.pid), setattr(self.game, "win", GAME))), \
                mock.patch.object(recorder_mod, "find_game_window", lambda bundle: self.window if self.front == GAME.pid else None):
            result, message = self.play()
        self.assertEqual((result, self.presses, self.front), ("failed", [], 1))
        self.assertIn("在别的桌面", message)
        self.assertLess(self.now, 1010)

    def test_does_not_wait_forever_for_the_window(self):
        self.on_press = lambda: setattr(self, "window", None)
        result, message = self.play()
        self.assertEqual((result, len(self.presses)), ("failed", 1))
        self.assertIn("一直看不到游戏窗口", message)
        self.assertLess(self.now, 1000 + recorder_mod.GONE_PATIENCE + 30)

    def test_game_that_quit_ends_it(self):
        self.on_press = lambda: (setattr(self, "window", None), setattr(self.game, "running", False))
        self.assertIn("游戏退出了", self.play()[1])
        self.assertEqual(self.play(), ("failed", "游戏没有运行，先打开游戏再试"))

    def test_window_missing_while_checking_the_picture(self):
        looks = iter(["home", "window_missing", "home"])
        with mock.patch.object(self.game, "probe", lambda: (next(looks), None, "")):
            self.assertEqual(self.play(tap(1.0, 500, 400), tap(5.0, 200, 200))[0], "done")

    def test_clicks_that_do_nothing_are_not_reported_as_done(self):
        """游戏收不到后台点击时，要停下来说清楚，不能空点到最后还说执行完了。"""
        self.answers = False
        result, message = self.play(*[tap(1.0, 500, 400)] * 10, times=5)
        self.assertEqual((result, len(self.presses)), ("failed", recorder_mod.UNANSWERED_CLICKS))
        self.assertIn("画面一直没有变化", message)
        for steps, times in ((1, 1), (1, 2), (2, 1)):  # 只点了一两下，说不准：做完，但请你看一眼
            with self.subTest(steps=steps, times=times):
                result, message = self.play(*[tap(1.0, 500, 400)] * steps, times=times)
                self.assertEqual(result, "done")
                self.assertIn("到游戏里确认一下", message)

    def test_one_click_without_effect_is_fine_and_is_not_watched_for_ever(self):
        self.answers = False
        self.on_press = lambda: setattr(self, "answers", len(self.presses) == 1)  # 第二下才有反应
        self.assertEqual(self.play(*[tap(1.0, 500, 400)] * 10), ("done", "共执行 1 次"))
        self.assertEqual(self.gaps()[2:], [1.0] * 7)

    def moving_picture(self, *, cells_per_second, answer=0, delay=0.0):
        """画面自己一直在慢慢变；点了之后过 delay 秒多变 answer 格。glance 给出（时刻，有反应的点击数）。"""
        def glance(win):
            self.now += 0.15
            return self.now, sum(self.now >= at + hold + delay for at, _, hold in self.presses)

        def changed(before, after):
            return int(min(3.0, after[0] - before[0]) * cells_per_second) + answer * (after[1] != before[1])

        return mock.patch.multiple(background, glance=glance, changed=changed)

    def test_a_picture_that_moves_by_itself_is_not_an_answer(self):
        for speed in (1, 3):
            with self.subTest(speed=speed), self.moving_picture(cells_per_second=speed):
                self.presses.clear()
                self.assertEqual(self.play(*[tap(1.0, 500, 400)] * 10)[0], "failed")
                self.assertEqual(len(self.presses), recorder_mod.UNANSWERED_CLICKS)

    def test_working_clicks_never_stop_it(self):
        """反应慢两秒，或者画面本来就动得厉害，都不能当成没点到。"""
        for name, picture in (("反应慢", dict(cells_per_second=0, answer=4000, delay=2.0)),
                              ("角落里有动画，每下只变一点", dict(cells_per_second=50, answer=40)),
                              ("动得很慢，每下只变一点", dict(cells_per_second=3, answer=40)),
                              ("动得厉害", dict(cells_per_second=1500, answer=100))):
            with self.subTest(name), self.moving_picture(**picture):
                self.presses.clear()
                self.assertEqual(self.play(*[tap(5.0, 500, 400)] * 6), ("done", "共执行 1 次"))

    def test_failed_glance_is_not_a_failure(self):
        with mock.patch.object(background, "glance", side_effect=recorder_mod.CaptureError("窗口截图失败")):
            self.assertEqual(self.play(), ("done", "共执行 1 次"))

    def test_listening_for_your_clicks(self):
        added, removed = [], []
        event = types.SimpleNamespace(
            addGlobalMonitorForEventsMatchingMask_handler_=lambda mask, handler: added.append(mask) or "监听",
            removeMonitor_=removed.append)
        recording = Recording("", (tap(1.0, 5, 50),), 1.0, (1051.0, 820.0))
        with mock.patch.object(recorder_mod.kit, "NSEvent", event):
            player = Player(recording, self.game, realistic=False, on_event=lambda *event: None)
            player._thread = mock.Mock()
            player.start()
            player.close()
            player.close()
            self.assertEqual((added, removed), ([kit.NSEventMaskLeftMouseDown], ["监听"]))
            event.addGlobalMonitorForEventsMatchingMask_handler_ = lambda mask, handler: None
            with self.assertLogs("wsgr_gui", "WARNING"):
                player.start()  # 监听不了也照样执行
        self.assertEqual(player._thread.start.call_count, 2)

    def test_unexpected_error_still_reports_the_end(self):
        with mock.patch.object(background, "press", side_effect=KeyError("坏了")), self.assertLogs("wsgr_gui", "ERROR"):
            self.assertEqual(self.play()[0], "failed")


if __name__ == "__main__":
    unittest.main()
