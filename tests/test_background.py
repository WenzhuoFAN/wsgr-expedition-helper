"""后台点击：把事件交给本测试自己的一个看不见的窗口，看它实际收到了什么。不碰游戏、光标和别的应用。"""
import types
import unittest
from unittest import mock

try:
    import AppKit as kit
    import numpy as np
    import Quartz

    from wsgr_bot import background, inputs
    from wsgr_bot.window import GameWindow
except ImportError as exc:
    raise unittest.SkipTest(f"没有运行所需的依赖：{exc}")

STYLE = (kit.NSWindowStyleMaskTitled | kit.NSWindowStyleMaskClosable | kit.NSWindowStyleMaskMiniaturizable
         | kit.NSWindowStyleMaskResizable)
received = []


class BackgroundTestView(kit.NSView):
    """第一下点击不算数的画面：窗口没醒着时，系统不会把点击交给它。"""

    def acceptsFirstMouse_(self, event):
        return False

    def mouseDown_(self, event):
        received.append(("按下", *spot(event)))

    def mouseDragged_(self, event):
        received.append(("拖动", *spot(event)))

    def mouseUp_(self, event):
        received.append(("松开", *spot(event)))


def spot(event):
    """离窗口左上角多远。"""
    place = event.locationInWindow()
    return round(place.x), round(event.window().frame().size.height - place.y)


def event_time(event):
    """应用从事件里看到的时刻。"""
    return kit.NSEvent.eventWithCGEvent_(event).timestamp()


class PressTests(unittest.TestCase):
    def setUp(self):
        received.clear()
        self.app = kit.NSApplication.sharedApplication()
        self.window = kit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            kit.NSMakeRect(300, 300, 400, 300), STYLE, kit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setAlphaValue_(0)
        self.window.setIgnoresMouseEvents_(True)
        self.window.setContentView_(BackgroundTestView.alloc().init())
        self.window.orderBack_(None)
        self.addCleanup(self.window.close)
        frame = self.window.frame()
        height = kit.NSScreen.screens()[0].frame().size.height
        self.win = GameWindow(self.window.windowNumber(), 4242, frame.origin.x, height - frame.origin.y - frame.size.height,
                              frame.size.width, frame.size.height)
        self.front, self.now, self.posted, self.stamps = 1, 100.0, [], []
        self.on_sleep = lambda: None

        def post(pid, event):
            self.assertEqual(pid, self.win.pid)
            self.posted.append(round(self.now, 3))
            self.stamps.append(event_time(event))
            self.app.sendEvent_(kit.NSEvent.eventWithCGEvent_(event))

        def sleep(seconds):
            self.now += seconds
            self.on_sleep()

        self.require = mock.Mock()
        for target, name, value in (
            (Quartz, "CGEventPostToPid", post),
            (background, "time", types.SimpleNamespace(monotonic=lambda: self.now, sleep=sleep)),
            (background.permissions, "require", self.require), (background.permissions, "input_status", dict),
            (inputs, "frontmost_pid", lambda: self.front),
            (background.kit, "NSProcessInfo", types.SimpleNamespace(processInfo=lambda: types.SimpleNamespace(
                systemUptime=lambda: self.now))),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sleep_state(False)

    def sleep_state(self, active):
        subtype = kit.NSEventSubtypeApplicationActivated if active else kit.NSEventSubtypeApplicationDeactivated
        self.app.sendEvent_(kit.NSEvent.eventWithCGEvent_(background._switch_event(self.win, subtype)))

    def press(self, *path, hold=0.1):
        return background.press(self.win, [(at, self.win.x + x, self.win.y + y) for at, x, y in path], hold)

    def test_first_click_arrives_where_it_was_aimed(self):
        """窗口没醒着，第一下本来会被系统吃掉；连着两次都要收到，而且只收到一下。"""
        for _ in range(2):
            released = self.press((0.0, 120, 100))
            self.assertEqual(received, [("按下", 120, 100), ("松开", 120, 100)])
            self.assertAlmostEqual(released, self.now - background.SETTLE_SECONDS)
            self.assertFalse(self.app.isActive())  # 恢复原样
            received.clear()

    def test_drag_follows_the_recorded_times(self):
        self.press((0.0, 120, 100), (0.1, 140, 110), (0.3, 200, 150), hold=0.5)
        self.assertEqual(received, [("按下", 120, 100), ("拖动", 140, 110), ("拖动", 200, 150), ("松开", 200, 150)])
        for times in (self.posted, self.stamps):  # 发出的时刻，和事件里写着的时刻：列表靠后者算滑动的快慢
            self.assertEqual([round(time - 100, 3) for time in times[-5:-1]], [0.0, 0.1, 0.3, 0.5])

    def test_the_window_does_not_move_or_change(self):
        before = self.window.frame()
        self.press((0.0, 120, 100))
        self.assertEqual(self.window.frame(), before)

    def test_game_in_front_is_clicked_as_it_is(self):
        self.sleep_state(True)
        self.press((0.0, 120, 100))  # 先点一下，让窗口醒着
        self.sleep_state(True)
        received.clear()
        self.posted.clear()
        self.front = self.win.pid
        self.press((0.0, 120, 100))
        self.assertEqual(len(self.posted), 3)  # 移动、按下、松开，没有多余的
        self.assertTrue(self.app.isActive())

    def test_game_you_switch_to_meanwhile_stays_active(self):
        self.on_sleep = lambda: setattr(self, "front", self.win.pid)
        self.press((0.0, 120, 100))
        self.assertTrue(self.app.isActive())

    def test_released_even_when_interrupted(self):
        self.on_sleep = mock.Mock(side_effect=[KeyboardInterrupt, None])
        with self.assertRaises(KeyboardInterrupt):
            self.press((0.0, 120, 100), (0.2, 140, 110))
        self.assertEqual([kind for kind, *_ in received], ["按下", "松开"])
        self.assertFalse(self.app.isActive())

    def test_nothing_is_sent_without_permission(self):
        self.require.side_effect = PermissionError("没有权限")
        with self.assertRaises(PermissionError):
            self.press((0.0, 120, 100))
        self.assertEqual((self.posted, received), ([], []))


class GlanceTests(unittest.TestCase):
    def glance(self, img):
        with mock.patch.object(background, "capture", lambda win: (img, 2.0)):
            return background.glance(None)

    def test_a_new_page_is_a_change_and_noise_is_not(self):
        rng = np.random.default_rng(1)
        page = np.zeros((1640, 2102, 3), np.uint8) + 60
        noisy = (page + rng.integers(0, 12, page.shape)).astype(np.uint8)
        button = page.copy()
        button[800:900, 900:1200] = 230
        before = self.glance(page)
        self.assertEqual(background.changed(before, self.glance(noisy)), 0)
        self.assertGreater(background.changed(before, self.glance(button)), 20)


if __name__ == "__main__":
    unittest.main()
