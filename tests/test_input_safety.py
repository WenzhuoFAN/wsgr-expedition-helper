"""检查输入权限变化、光标反馈和窗口遮挡。"""
import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

_OPTIONAL_DEPS = ("cv2", "numpy", "Quartz", "Vision", "AppKit")


def _build_quartz_stub():
    quartz = types.ModuleType("Quartz")
    quartz.kCGHIDEventTap = 0
    quartz.kCGEventMouseMoved = 1
    quartz.kCGEventLeftMouseDown = 2
    quartz.kCGEventLeftMouseUp = 3
    quartz.kCGEventLeftMouseDragged = 6
    quartz.kCGMouseButtonLeft = 0
    quartz.kCGScrollEventUnitLine = 1
    quartz.kCGWindowListOptionOnScreenOnly = 1
    quartz.kCGWindowListExcludeDesktopElements = 16
    quartz.kCGNullWindowID = 0
    quartz.kCGEventSourceStateHIDSystemState = 1
    quartz.kCGAnyInputEventType = 0

    def make_mouse_event(source, kind, pos, button):
        return types.SimpleNamespace(kind=kind, pos=pos, button=button)

    def make_scroll_event(source, unit, count, amount):
        return types.SimpleNamespace(kind="scroll")

    def make_event(source):
        return types.SimpleNamespace(
            location=types.SimpleNamespace(x=0.0, y=0.0))

    quartz.CGEventCreateMouseEvent = make_mouse_event
    quartz.CGEventCreateScrollWheelEvent = make_scroll_event
    quartz.CGEventGetType = lambda event: event.kind
    quartz.CGEventCreate = make_event
    quartz.CGEventGetLocation = lambda event: event.location
    quartz.CGEventSetLocation = lambda event, pos: setattr(event, "location", types.SimpleNamespace(x=pos[0], y=pos[1]))
    quartz.CGEventPost = lambda *args, **kwargs: None
    quartz.CGPreflightPostEventAccess = lambda: False
    quartz.CGRequestPostEventAccess = lambda: False
    quartz.CGPreflightScreenCaptureAccess = lambda: False
    quartz.CGRequestScreenCaptureAccess = lambda: False
    quartz.CGWindowListCopyWindowInfo = lambda *args, **kwargs: []
    quartz.CGGetDisplaysWithPoint = lambda point, limit, ids, count: (0, (1,), 1)
    return quartz


def _load_modules():
    snapshot = dict(sys.modules)
    pkg = sys.modules.get("wsgr_bot")
    pkg_attrs = (
        {name: value for name, value in vars(pkg).items()
         if isinstance(value, types.ModuleType)}
        if pkg is not None else {}
    )

    def restore():
        for name in list(sys.modules):
            if name not in snapshot:
                del sys.modules[name]
        sys.modules.update(snapshot)
        current = sys.modules.get("wsgr_bot")
        if current is not None:
            for name, value in list(vars(current).items()):
                if isinstance(value, types.ModuleType) and name not in pkg_attrs:
                    delattr(current, name)
            for name, value in pkg_attrs.items():
                setattr(current, name, value)

    names = ("wsgr_bot.inputs", "wsgr_bot.window", "wsgr_bot.permissions")
    try:
        return tuple(importlib.import_module(name) for name in names)
    except ModuleNotFoundError:
        restore()
        try:
            for name in _OPTIONAL_DEPS:
                if name not in sys.modules:
                    sys.modules[name] = (
                        _build_quartz_stub() if name == "Quartz"
                        else types.ModuleType(name)
                    )
            return tuple(importlib.import_module(name) for name in names)
        finally:
            restore()


inputs, window, permissions = _load_modules()


def _enter_patch(testcase, patcher):
    value = patcher.start()
    testcase.addCleanup(patcher.stop)
    return value


class InputTests(unittest.TestCase):
    def setUp(self):
        self.post = _enter_patch(self, patch.object(inputs.Quartz, "CGEventPost"))
        self.cursor = _enter_patch(
            self, patch.object(inputs, "cursor_pos", return_value=(40, 50)))
        _enter_patch(self, patch.object(inputs.time, "sleep"))
        self.ax = _enter_patch(
            self, patch.object(permissions, "_ax_check", return_value=lambda: True))
        self.probe = _enter_patch(
            self, patch.object(inputs.Quartz, "CGPreflightPostEventAccess", return_value=True))
        self.displays = _enter_patch(
            self, patch.object(window.Quartz, "CGGetDisplaysWithPoint", return_value=(0, (1,), 1)))
        _enter_patch(self, patch.object(inputs, "_mark", None))

    def test_accessibility_denial_is_not_overridden_by_input_probe_or_request(self):
        self.ax.return_value = lambda: False
        with patch.object(inputs.Quartz, "CGRequestPostEventAccess", return_value=True):
            self.assertFalse(inputs.request_accessibility())
        self.assertFalse(inputs.accessibility_ok())
        with self.assertRaises(PermissionError):
            inputs.click(40, 50, 0)
        self.post.assert_not_called()

    def test_authorized_simulated_click_checks_target_before_mouse_down(self):
        def verify():
            self.assertEqual(self.post.call_count, 1)

        inputs.click(40, 50, 0, before_down=verify)
        kinds = [inputs.Quartz.CGEventGetType(call.args[1]) for call in self.post.call_args_list]
        self.assertEqual(kinds, [inputs.Quartz.kCGEventMouseMoved,
                                 inputs.Quartz.kCGEventLeftMouseDown,
                                 inputs.Quartz.kCGEventLeftMouseUp])

    def test_time_of_own_mouse_events_is_remembered(self):
        """空闲时间不分是谁动的鼠标，要靠这个时刻区分自己和用户。"""
        with patch.object(inputs, "_last_post", float("-inf")):
            self.assertEqual(inputs.seconds_since_post(), float("inf"))
            inputs.click(40, 50, 0)
            self.assertLess(inputs.seconds_since_post(), 1.0)

    def test_cursor_that_is_not_where_we_left_it_was_moved_by_someone_else(self):
        """系统的空闲时间半秒才更新一次，光标位置是即时的。"""
        self.assertFalse(inputs.cursor_moved())  # 还没开始过一轮，没有可比的位置
        inputs.mark_cursor()
        self.assertFalse(inputs.cursor_moved())
        self.cursor.return_value = (43, 50)
        self.assertTrue(inputs.cursor_moved())
        for act in (inputs.move, lambda x, y: inputs.click(x, y, 0)):
            self.cursor.return_value = (200.4, 99.6)  # 系统会把坐标取整
            act(200, 100)
            self.assertFalse(inputs.cursor_moved())
            self.cursor.return_value = (260, 100)
            self.assertTrue(inputs.cursor_moved())
            with self.assertRaises(inputs.ClickCancelled):
                act(200, 100)
            self.assertTrue(inputs.cursor_moved())

    def test_unmoved_mouse_or_loss_of_focus_aborts_before_down(self):
        self.cursor.return_value = (1, 1)
        with self.assertRaisesRegex(inputs.ClickCancelled, "光标"):
            inputs.click(40, 50, 0)
        self.assertEqual(self.post.call_count, 1)
        with self.assertRaisesRegex(inputs.ClickCancelled, "未到达"):
            inputs.move(40, 50)
        self.post.reset_mock()
        self.cursor.return_value = (40, 50)
        with self.assertRaisesRegex(RuntimeError, "前台"):
            inputs.click(40, 50, 0, before_down=lambda: self._fail_focus())
        self.assertEqual(self.post.call_count, 1)

    @staticmethod
    def _fail_focus():
        raise RuntimeError("前台已变化")

    def test_revocation_between_move_and_down_prevents_click(self):
        self.probe.side_effect = [True, False]
        with self.assertRaises(PermissionError):
            inputs.click(40, 50, 0)
        self.assertEqual(self.post.call_count, 1)

    def test_scrolling_stops_as_soon_as_the_user_moves_the_cursor(self):
        self.cursor.side_effect = [(40, 50), (40, 50), (250, 200)]
        with self.assertRaisesRegex(RuntimeError, "光标"):
            inputs.scroll(40, 50, 3)
        self.assertEqual(self.post.call_count, 2)

    def test_interruption_after_mouse_down_still_releases_the_button(self):
        with patch.object(inputs.time, "sleep", side_effect=[None, KeyboardInterrupt()]):
            with self.assertRaises(KeyboardInterrupt):
                inputs.click(40, 50, 0)
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(inputs.Quartz.CGEventGetType(self.post.call_args.args[1]),
                         inputs.Quartz.kCGEventLeftMouseUp)

    def test_long_press_is_let_go_as_soon_as_the_user_moves_the_cursor(self):
        path = [(0.0, 40, 50), (0.2, 60, 70)]
        for name, cursor, stopped in (("没人动", (60, 70), False), ("光标还没跟上", (40, 50), False), ("用户动了", (90, 70), True)):
            with self.subTest(name):
                clock = types.SimpleNamespace(now=100.0)
                self.post.reset_mock()
                self.cursor.return_value = (40, 50)

                def sleep(seconds):
                    clock.now += seconds
                    if clock.now > 100.3:
                        self.cursor.return_value = cursor

                with patch.object(inputs, "time", types.SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)):
                    if stopped:
                        with self.assertRaises(inputs.UserMoved):
                            inputs.press(path, 3.0)
                    else:
                        inputs.press(path, 3.0)
                self.assertEqual(clock.now < 101, stopped)
                self.assertEqual(inputs.Quartz.CGEventGetType(self.post.call_args.args[1]), inputs.Quartz.kCGEventLeftMouseUp)

    def test_drag_waits_for_the_cursor_to_catch_up(self):
        clock = types.SimpleNamespace(now=100.0)
        self.cursor.side_effect = lambda: (40, 50) if clock.now < 100.27 else (60, 70)
        with patch.object(inputs, "time", types.SimpleNamespace(
                monotonic=lambda: clock.now, sleep=lambda seconds: setattr(clock, "now", clock.now + seconds))):
            inputs.press([(0.0, 40, 50), (0.2, 60, 70)], 0.2)
        self.assertFalse(inputs.cursor_moved())

    def test_drag_ends_where_the_button_is_released(self):
        q, path = inputs.Quartz, [(0.0, 40, 50), (0.01, 60, 70), (0.02, 90, 80)]
        for interrupted, kinds, end in (
            (False, [q.kCGEventLeftMouseDown, q.kCGEventLeftMouseDragged, q.kCGEventLeftMouseDragged], (90, 80)),
            (True, [q.kCGEventLeftMouseDown, q.kCGEventLeftMouseDragged], (60, 70)),
        ):
            with self.subTest(interrupted=interrupted):
                self.post.reset_mock()
                self.cursor.return_value = (40, 50)
                times = [None, None, KeyboardInterrupt()] if interrupted else None
                with patch.object(inputs.time, "sleep", side_effect=times):
                    try:
                        inputs.press(path, 0.03)
                    except KeyboardInterrupt:
                        self.assertTrue(interrupted)
                events = [call.args[1] for call in self.post.call_args_list][1:]
                self.assertEqual([q.CGEventGetType(event) for event in events], kinds + [q.kCGEventLeftMouseUp])
                released = q.CGEventGetLocation(events[-1])
                self.assertEqual((released.x, released.y), end)
                self.cursor.return_value = end
                self.assertFalse(inputs.cursor_moved())  # 是自己拖过去的，不算用户动了鼠标

    def test_invalid_cursor_cannot_be_used_for_input(self):
        self.cursor.side_effect = [(40, 50), (float("nan"), 50)]
        with self.assertRaisesRegex(RuntimeError, "光标"):
            inputs.click(40, 50, 0)
        self.assertEqual(self.post.call_count, 1)

    def test_target_must_still_be_the_top_window_at_the_click_location(self):
        win = window.GameWindow(5, 11, 0, 0, 200, 100)
        row = dict(kCGWindowNumber=5, kCGWindowOwnerPID=11,
                   kCGWindowBounds=dict(X=0, Y=0, Width=200, Height=100))
        overlay = dict(row, kCGWindowNumber=8)
        with patch.object(window.Quartz, "CGWindowListCopyWindowInfo", return_value=[row]) as query:
            window.verify_target(win, 30, 60)
            for changed in [[overlay, row], [], [dict(row, kCGWindowOwnerPID=54)],
                            [dict(row, kCGWindowBounds=dict(row["kCGWindowBounds"], X=10))]]:
                query.return_value = changed
                with self.assertRaises(window.CaptureError):
                    window.verify_target(win, 30, 60)

    def test_button_outside_every_screen_is_named_as_such(self):
        """窗口有一截在屏幕外时光标到不了那里。不说清楚，会被当成用户挪开了鼠标。"""
        row = dict(kCGWindowNumber=5, kCGWindowOwnerPID=11, kCGWindowBounds=dict(X=0, Y=0, Width=200, Height=100))
        self.displays.return_value = (0, (), 0)
        with patch.object(window.Quartz, "CGWindowListCopyWindowInfo", return_value=[row]), \
             self.assertRaisesRegex(window.CaptureError, "屏幕外面"):
            window.verify_target(window.GameWindow(5, 11, 0, 0, 200, 100), 30, 60)
        self.assertEqual(self.displays.call_args.args[0], (30, 60))

    def test_blocked_target_error_includes_blocker_owner_title_and_layer(self):
        win = window.GameWindow(5, 11, 0, 0, 200, 100)
        row = dict(kCGWindowNumber=5, kCGWindowOwnerPID=11,
                   kCGWindowBounds=dict(X=0, Y=0, Width=200, Height=100))
        blocker = dict(
            row,
            kCGWindowNumber=8,
            kCGWindowOwnerPID=99,
            kCGWindowOwnerName="Safari",
            kCGWindowName="重要网页",
            kCGWindowLayer=3,
        )
        with patch.object(window, "_bundle_id_of_pid",
                          return_value="com.example.blocker"), \
             patch.object(window.Quartz, "CGWindowListCopyWindowInfo",
                          return_value=[blocker, row]):
            with self.assertRaises(window.CaptureError) as ctx:
                window.verify_target(win, 30, 60)

        message = str(ctx.exception)
        self.assertIn("Safari", message)
        self.assertIn("重要网页", message)
        self.assertIn("[layer=3]", message)

    def test_blocked_target_error_without_title_still_includes_owner_and_layer(self):
        win = window.GameWindow(5, 11, 0, 0, 200, 100)
        row = dict(kCGWindowNumber=5, kCGWindowOwnerPID=11,
                   kCGWindowBounds=dict(X=0, Y=0, Width=200, Height=100))
        blocker = dict(
            row,
            kCGWindowNumber=8,
            kCGWindowOwnerPID=99,
            kCGWindowOwnerName="Finder",
            kCGWindowLayer=0,
        )
        with patch.object(window, "_bundle_id_of_pid",
                          return_value="com.example.blocker"), \
             patch.object(window.Quartz, "CGWindowListCopyWindowInfo",
                          return_value=[blocker, row]):
            with self.assertRaises(window.CaptureError) as ctx:
                window.verify_target(win, 30, 60)

        self.assertEqual(ctx.exception.blocker, "「Finder」的窗口")
        message = str(ctx.exception)
        self.assertIn("Finder", message)
        self.assertIn("[layer=0]", message)
        self.assertNotIn("None", message)
        self.assertNotIn("（）", message)

    def test_system_dialog_above_the_game_is_named_in_plain_words(self):
        with self.assertRaises(window.CaptureError) as ctx:
            self._verify_with_blocker("com.apple.UserNotificationCenter",
                                      dict(kCGWindowOwnerName="UserNotificationCenter", kCGWindowLayer=8))
        self.assertEqual(ctx.exception.blocker, "系统对话框")
        self.assertIn("遮挡", str(ctx.exception))
        self.assertEqual(window.CaptureError("截图失败").blocker, "")

    def _verify_with_blocker(self, bundle_id, blocker_extra, game_pid=11, blocker_pid=99):
        win = window.GameWindow(5, game_pid, 0, 0, 200, 100)
        row = dict(
            kCGWindowNumber=5,
            kCGWindowOwnerPID=game_pid,
            kCGWindowBounds=dict(X=0, Y=0, Width=200, Height=100),
        )
        blocker = dict(
            row,
            kCGWindowNumber=8,
            kCGWindowOwnerPID=blocker_pid,
            kCGWindowOwnerName="Skydive",
            kCGWindowBounds=dict(X=0, Y=0, Width=400, Height=300),
        )
        blocker.update(blocker_extra)

        def bundle_of(pid):
            return bundle_id if pid == blocker_pid else "com.example.game"

        with patch.object(window, "_bundle_id_of_pid", side_effect=bundle_of), \
             patch.object(window.Quartz, "CGWindowListCopyWindowInfo",
                          return_value=[blocker, row]):
            window.verify_target(win, 30, 60)

    def test_notification_center_overlay_is_ignored_above_game_window(self):
        win = window.GameWindow(5, 11, 0, 0, 200, 100)
        game = dict(
            kCGWindowNumber=5,
            kCGWindowOwnerPID=11,
            kCGWindowOwnerName="游戏",
            kCGWindowBounds=dict(X=0, Y=0, Width=200, Height=100),
        )
        overlay = dict(
            kCGWindowNumber=8,
            kCGWindowOwnerPID=99,
            kCGWindowOwnerName="通知中心",
            kCGWindowName="Notification Center",
            kCGWindowLayer=23,
            kCGWindowBounds=dict(X=0, Y=0, Width=1920, Height=1080),
        )

        def bundle_of(pid):
            return "com.apple.notificationcenterui" if pid == 99 else "com.example.game"

        with patch.object(window, "_bundle_id_of_pid", side_effect=bundle_of), \
             patch.object(window.Quartz, "CGWindowListCopyWindowInfo",
                          return_value=[overlay, game]) as query:
            window.verify_target(win, 30, 60)

            query.return_value = [dict(overlay, kCGWindowLayer=0), game]
            with self.assertRaises(window.CaptureError) as ctx:
                window.verify_target(win, 30, 60)

        message = str(ctx.exception)
        self.assertIn("通知中心", message)
        self.assertIn("Notification Center", message)
        self.assertIn("[layer=0]", message)

    def test_skydive_untitled_high_layer_overlay_is_ignored(self):
        for extra in (
            dict(kCGWindowLayer=102, kCGWindowName=""),
            dict(kCGWindowLayer=106, kCGWindowName=""),
            dict(kCGWindowLayer=102, kCGWindowName="   "),
            dict(kCGWindowLayer=106),
        ):
            with self.subTest(extra=extra):
                self._verify_with_blocker("com.openai.sky.dive", extra)

    def test_skydive_titled_or_normal_layer_window_still_blocks_click(self):
        cases = [
            ("com.openai.sky.dive",
             dict(kCGWindowLayer=104, kCGWindowName="Skydive Launcher")),
            ("com.openai.sky.dive", dict(kCGWindowLayer=0, kCGWindowName="")),
            ("com.openai.sky.dive", dict(kCGWindowLayer=50, kCGWindowName="")),
            ("com.openai.sky.dive", dict(kCGWindowLayer=102, kCGWindowName="可见窗口")),
            ("com.example.other", dict(kCGWindowLayer=102, kCGWindowName="")),
        ]
        for bundle_id, extra in cases:
            with self.subTest(bundle_id=bundle_id, extra=extra):
                with self.assertRaises(window.CaptureError):
                    self._verify_with_blocker(bundle_id, extra)


class ActivatePidTests(unittest.TestCase):
    PID = 4321
    OTHER = 9999
    ACTIVATE_OPT = 1 << 1

    def setUp(self):
        self.app = Mock()
        self.app.activateWithOptions_ = Mock(return_value=True)
        self.running_apps = Mock()
        self.running_apps.runningApplicationWithProcessIdentifier_ = Mock(
            return_value=self.app)
        self.run_loop = Mock()
        self.date = Mock()
        self.date.dateWithTimeIntervalSinceNow_.return_value = object()
        for name, value in (
            ("NSRunningApplication", self.running_apps),
            ("NSRunLoop", self.run_loop),
            ("NSDate", self.date),
            ("NSApplicationActivateIgnoringOtherApps", self.ACTIVATE_OPT),
        ):
            _enter_patch(
                self, patch.object(inputs.AppKit, name, value, create=True))
        _enter_patch(
            self, patch.object(permissions, "_ax_check", return_value=lambda: True))
        _enter_patch(
            self, patch.object(inputs.Quartz, "CGPreflightPostEventAccess",
                               return_value=True, create=True))

    def test_activate_pid_prefers_ignoring_other_apps_option(self):
        with patch.object(inputs, "frontmost_pid",
                          side_effect=[self.OTHER, self.PID]) as front, \
             patch.object(inputs.subprocess, "run") as run:
            inputs.activate_pid(self.PID)

        self.app.activateWithOptions_.assert_called_once_with(self.ACTIVATE_OPT)
        run.assert_not_called()
        self.assertEqual(front.call_count, 2)
        self.run_loop.currentRunLoop.return_value.runUntilDate_.assert_called_once()
        self.date.dateWithTimeIntervalSinceNow_.assert_called_once_with(0.05)

    def test_activate_pid_falls_back_to_osascript_and_verifies_frontmost(self):
        self.app.activateWithOptions_.return_value = False
        completed = types.SimpleNamespace(returncode=0)
        with patch.object(inputs, "frontmost_pid",
                          side_effect=[self.OTHER, self.OTHER, self.PID]) as front, \
             patch.object(inputs.subprocess, "run",
                          return_value=completed) as run:
            inputs.activate_pid(self.PID)

        self.app.activateWithOptions_.assert_called_once_with(self.ACTIVATE_OPT)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        self.assertIn(str(self.PID), command[-1])
        self.assertEqual(run.call_args.kwargs.get("capture_output"), True)
        self.assertEqual(run.call_args.kwargs.get("timeout"), 5)
        self.assertEqual(front.call_count, 3)
        self.assertEqual(
            self.run_loop.currentRunLoop.return_value.runUntilDate_.call_count, 2)

    def test_activate_pid_raises_when_osascript_succeeds_but_app_never_frontmost(self):
        self.app.activateWithOptions_.return_value = False
        completed = types.SimpleNamespace(returncode=0)
        with patch.object(inputs, "frontmost_pid",
                          return_value=self.OTHER) as front, \
             patch.object(inputs.subprocess, "run", return_value=completed) as run:
            with self.assertRaisesRegex(RuntimeError, "前台"):
                inputs.activate_pid(self.PID)

        run.assert_called_once()
        self.assertEqual(front.call_count, 26)
        self.assertEqual(
            self.run_loop.currentRunLoop.return_value.runUntilDate_.call_count, 25)

    def test_activate_pid_raises_when_activation_and_osascript_both_fail(self):
        for outcome in (types.SimpleNamespace(returncode=1, stderr=""), OSError("osascript missing")):
            with self.subTest(outcome=outcome):
                self.app.activateWithOptions_.return_value = False
                run_kwargs = (
                    {"return_value": outcome} if isinstance(outcome, types.SimpleNamespace)
                    else {"side_effect": outcome}
                )
                with patch.object(inputs, "frontmost_pid",
                                  return_value=self.OTHER) as front, \
                     patch.object(inputs.subprocess, "run", **run_kwargs) as run:
                    with self.assertRaises(RuntimeError):
                        inputs.activate_pid(self.PID)
                self.app.activateWithOptions_.assert_called_with(self.ACTIVATE_OPT)
                self.assertEqual(front.call_count, 1)
                run.assert_called_once()
                self.run_loop.currentRunLoop.assert_not_called()

    def test_activate_pid_falls_back_when_native_returns_true_but_never_frontmost(self):
        self.app.activateWithOptions_.return_value = True
        completed = types.SimpleNamespace(returncode=0, stderr="")
        # 前 16 次（初始 + 15 ticks）仍为 OTHER，触发 osascript 回退后变为 PID
        seq = [self.OTHER] * 16 + [self.PID]
        with patch.object(inputs, "frontmost_pid", side_effect=seq), \
             patch.object(inputs.subprocess, "run", return_value=completed) as run:
            inputs.activate_pid(self.PID)
        run.assert_called_once()

    def test_activate_pid_reports_automation_denial(self):
        self.app.activateWithOptions_.return_value = False
        denied = types.SimpleNamespace(returncode=1, stderr="execution error: Not authorized (-1743)")
        with patch.object(inputs, "frontmost_pid", return_value=self.OTHER), \
             patch.object(inputs.subprocess, "run", return_value=denied):
            with self.assertRaisesRegex(RuntimeError, "自动化"):
                inputs.activate_pid(self.PID)
