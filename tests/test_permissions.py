"""使用模拟接口验证权限和事件，不操作真实桌面。"""
import importlib
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

_OPTIONAL_DEPS = ("cv2", "numpy", "Quartz", "Vision", "AppKit")


def _build_quartz_stub():
    quartz = types.ModuleType("Quartz")
    quartz.kCGHIDEventTap = 0
    quartz.kCGEventMouseMoved = 1
    quartz.kCGEventLeftMouseDown = 2
    quartz.kCGEventLeftMouseUp = 3
    quartz.kCGMouseButtonLeft = 0
    quartz.kCGScrollEventUnitLine = 1
    quartz.kCGWindowListOptionOnScreenOnly = 1
    quartz.kCGWindowListExcludeDesktopElements = 16
    quartz.kCGNullWindowID = 0
    quartz.CGEventPost = lambda *args, **kwargs: None
    quartz.CGEventCreateMouseEvent = lambda *args, **kwargs: SimpleNamespace()
    quartz.CGEventCreateScrollWheelEvent = lambda *args, **kwargs: SimpleNamespace()
    quartz.CGEventGetType = lambda event: getattr(event, "kind", None)
    quartz.CGPreflightPostEventAccess = lambda: False
    quartz.CGRequestPostEventAccess = lambda: False
    quartz.CGPreflightScreenCaptureAccess = lambda: False
    quartz.CGRequestScreenCaptureAccess = lambda: False
    quartz.CGWindowListCopyWindowInfo = lambda *args, **kwargs: []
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


class PermissionTests(unittest.TestCase):
    def setUp(self):
        # Never let a failed assertion cause real input or screen capture.
        self.post = self.enterContext(patch.object(inputs.Quartz, "CGEventPost"))
        self.enterContext(patch.object(inputs.Quartz, "CGEventCreateMouseEvent"))
        self.ax = self.enterContext(patch.object(permissions, "_ax_check", return_value=lambda: True))
        self.capture = self.enterContext(patch.object(window.subprocess, "run"))
        self.input_probe = self.enterContext(
            patch.object(inputs.Quartz, "CGPreflightPostEventAccess", return_value=False)
        )
        self.screen_probe = self.enterContext(
            patch.object(window.Quartz, "CGPreflightScreenCaptureAccess", return_value=False)
        )

    def test_missing_input_access_stops_every_event_even_if_screen_is_allowed(self):
        self.screen_probe.return_value = True
        for action in [inputs.move, inputs.click, lambda x, y: inputs.scroll(x, y, 2)]:
            with self.subTest(action=action):
                with self.assertRaisesRegex(PermissionError, "辅助功能|模拟输入"):
                    action(25, 30)
                self.post.assert_not_called()

    def test_broken_or_malformed_probe_cannot_report_success_or_post(self):
        for value in [None, "True", "false", 2, object()]:
            with self.subTest(value=value):
                self.input_probe.return_value = value
                self.assertIs(inputs.accessibility_ok(), False)
        self.input_probe.side_effect = RuntimeError("bridge unavailable")
        self.assertIs(inputs.accessibility_ok(), False)
        with self.assertRaisesRegex(PermissionError, "未知|未确认|无法确认"):
            inputs.click(10, 20)
        self.post.assert_not_called()

    def test_missing_permission_names_the_settings_page_and_the_switch(self):
        """界面里会原样显示：说清楚去哪一页、打开哪个开关，之后要重新打开软件。"""
        for blocked, pages in ((["屏幕录制"], "「录屏与系统录音」"), (["辅助功能"], "「辅助功能」"), (["模拟输入"], "「辅助功能」"),
                               (["屏幕录制", "模拟输入"], "「录屏与系统录音」「辅助功能」")):
            with self.subTest(blocked=blocked), self.assertRaises(PermissionError) as ctx:
                permissions.require({name: name not in blocked for name in ("屏幕录制", "辅助功能", "模拟输入")})
            text = str(ctx.exception)
            self.assertTrue(text.startswith("，".join(f"{name} 未授权" for name in blocked) + "。"), text)
            self.assertIn(f"请到「系统设置 → 隐私与安全性」的{pages}里打开「远征助手」的开关，再退出并重新打开软件", text)
            self.assertNotIn("devtool", text)

    def test_no_screen_access_never_starts_screencapture(self):
        win = window.GameWindow(123, 456, 0, 0, 800, 600)
        self.input_probe.return_value = True
        for failure in [None, AttributeError("missing")]:
            self.screen_probe.side_effect = failure
            with self.assertRaisesRegex(PermissionError, "屏幕"):
                window.capture(win)
            self.capture.assert_not_called()

    def test_no_window_is_not_a_permission_failure(self):
        self.screen_probe.return_value = True
        with self.assertRaisesRegex(window.CaptureError, "窗口"):
            window.capture(None)
        self.capture.assert_not_called()

    def test_unavailable_accessibility_api_never_allows_input(self):
        self.ax.side_effect = OSError("missing API")
        self.input_probe.return_value = True
        with self.assertRaisesRegex(PermissionError, "辅助功能 未知"):
            inputs.click(40, 60)
        self.post.assert_not_called()

    def test_screen_revoked_while_capturing(self):
        self.screen_probe.side_effect = [True, False]
        self.capture.return_value.returncode = 1
        with self.assertRaisesRegex(PermissionError, "屏幕录制 未授权"):
            window.capture(window.GameWindow(3, 4, 0, 0, 800, 600))
        self.capture.assert_called_once()

    def test_authorized_capture_failure_does_not_blame_permissions(self):
        self.screen_probe.return_value = True
        self.capture.return_value.returncode = 1
        self.capture.return_value.stderr = "window went away"
        with self.assertRaises(window.CaptureError) as error:
            window.capture(window.GameWindow(3, 4, 0, 0, 800, 600))
        self.assertIn("window went away", str(error.exception))
        self.assertNotIn("授权", str(error.exception))


class PermissionRequestTests(unittest.TestCase):
    def setUp(self):
        self.quartz = SimpleNamespace(
            CGPreflightScreenCaptureAccess=Mock(return_value=False),
            CGPreflightPostEventAccess=Mock(return_value=False),
            CGRequestScreenCaptureAccess=Mock(return_value=False),
            CGRequestPostEventAccess=Mock(return_value=False),
        )
        self.application_services = SimpleNamespace(
            AXIsProcessTrustedWithOptions=Mock(return_value=False),
            kAXTrustedCheckOptionPrompt="AXTrustedCheckOptionPrompt",
        )
        self.ax_probe = Mock(return_value=False)
        self.enterContext(patch.object(permissions, "Quartz", self.quartz))
        self.enterContext(patch.object(permissions, "_ax_check", return_value=self.ax_probe))
        self.enterContext(patch.dict(sys.modules, {"ApplicationServices": self.application_services}))
        self.screen_probe = self.quartz.CGPreflightScreenCaptureAccess
        self.input_probe = self.quartz.CGPreflightPostEventAccess
        self.screen_request = self.quartz.CGRequestScreenCaptureAccess
        self.input_request = self.quartz.CGRequestPostEventAccess
        self.ax_request = self.application_services.AXIsProcessTrustedWithOptions
        self.ax_options = {self.application_services.kAXTrustedCheckOptionPrompt: True}

    def test_read_only_checks_never_request_access(self):
        self.screen_probe.return_value = "True"
        self.ax_probe.side_effect = OSError("unavailable")
        self.assertEqual(permissions.screen_status(), {"屏幕录制": None})
        self.assertEqual(permissions.input_status(), {"辅助功能": None, "模拟输入": False})
        self.assertEqual(permissions.all_status(), {"屏幕录制": None, "辅助功能": None, "模拟输入": False})
        self.screen_request.assert_not_called()
        self.ax_request.assert_not_called()
        self.input_request.assert_not_called()

    def test_screen_already_granted_is_not_requested(self):
        self.screen_probe.return_value = True
        self.assertIs(permissions.request_screen_access(), True)
        self.screen_request.assert_not_called()

    def test_screen_request_rechecks_access(self):
        self.screen_probe.return_value = None

        def grant_screen():
            self.screen_probe.return_value = True
            return False

        self.screen_request.side_effect = grant_screen
        self.assertIs(permissions.request_screen_access(), True)
        self.screen_request.assert_called_once_with()
        self.assertEqual(self.screen_probe.call_count, 2)

    def test_screen_request_reports_denial_from_preflight(self):
        self.screen_request.return_value = True
        self.assertIs(permissions.request_screen_access(), False)
        self.screen_request.assert_called_once_with()
        self.assertEqual(self.screen_probe.call_count, 2)

    def test_screen_request_exception_returns_unknown(self):
        self.screen_request.side_effect = RuntimeError("request failed")
        self.assertIs(permissions.request_screen_access(), None)
        self.screen_request.assert_called_once_with()

    def test_missing_screen_request_api_returns_unknown(self):
        del self.quartz.CGRequestScreenCaptureAccess
        self.assertIs(permissions.request_screen_access(), None)

    def test_malformed_screen_request_returns_unknown(self):
        self.screen_request.return_value = "True"
        self.assertIs(permissions.request_screen_access(), None)

    def test_input_requests_only_accessibility(self):
        self.ax_probe.side_effect = [False, True]
        self.input_probe.return_value = True
        self.assertEqual(permissions.request_input_access(), {"辅助功能": True, "模拟输入": True})
        self.ax_request.assert_called_once_with(self.ax_options)
        self.input_request.assert_not_called()

    def test_input_requests_only_event_posting(self):
        self.ax_probe.return_value = True
        self.input_probe.side_effect = [None, True]
        self.assertEqual(permissions.request_input_access(), {"辅助功能": True, "模拟输入": True})
        self.ax_request.assert_not_called()
        self.input_request.assert_called_once_with()

    def test_input_requests_both_and_uses_recheck(self):
        self.ax_request.return_value = True
        self.input_request.return_value = True
        self.assertEqual(permissions.request_input_access(), {"辅助功能": False, "模拟输入": False})
        self.ax_request.assert_called_once_with(self.ax_options)
        self.input_request.assert_called_once_with()
        self.assertEqual(self.ax_probe.call_count, 2)
        self.assertEqual(self.input_probe.call_count, 2)

    def test_input_already_granted_is_not_requested(self):
        self.ax_probe.return_value = self.input_probe.return_value = True
        self.assertEqual(permissions.request_input_access(), {"辅助功能": True, "模拟输入": True})
        self.ax_request.assert_not_called()
        self.input_request.assert_not_called()

    def test_input_request_exceptions_do_not_prevent_other_attempts_or_recheck(self):
        self.ax_request.side_effect = OSError("AX request failed")
        self.input_request.side_effect = OSError("post event request failed")
        self.ax_probe.side_effect = [False, OSError("AX probe failed")]
        self.assertEqual(permissions.request_input_access(), {"辅助功能": None, "模拟输入": False})
        self.ax_request.assert_called_once_with(self.ax_options)
        self.input_request.assert_called_once_with()
        self.assertEqual(self.input_probe.call_count, 2)

    def test_input_handles_missing_application_services(self):
        with patch.dict(sys.modules, {"ApplicationServices": None}):
            self.assertEqual(permissions.request_input_access(), {"辅助功能": False, "模拟输入": False})
        self.input_request.assert_called_once_with()

    def test_input_handles_missing_event_request_api(self):
        del self.quartz.CGRequestPostEventAccess
        self.assertEqual(permissions.request_input_access(), {"辅助功能": False, "模拟输入": False})
        self.ax_request.assert_called_once_with(self.ax_options)

    def test_request_missing_skips_all_when_granted(self):
        self.screen_probe.return_value = self.ax_probe.return_value = self.input_probe.return_value = True
        self.assertEqual(permissions.request_missing_permissions(), {
            "requested": [],
            "status": {"屏幕录制": True, "辅助功能": True, "模拟输入": True},
            "missing": [],
            "panes": [],
            "needs_restart_hint": False,
        })
        self.screen_request.assert_not_called()
        self.ax_request.assert_not_called()
        self.input_request.assert_not_called()

    def test_request_missing_only_screen_shows_restart_hint(self):
        self.ax_probe.return_value = self.input_probe.return_value = True
        self.assertEqual(permissions.request_missing_permissions(), {
            "requested": ["屏幕录制"],
            "status": {"屏幕录制": False, "辅助功能": True, "模拟输入": True},
            "missing": ["屏幕录制"],
            "panes": ["Privacy_ScreenCapture"],
            "needs_restart_hint": True,
        })
        self.screen_request.assert_called_once_with()
        self.ax_request.assert_not_called()
        self.input_request.assert_not_called()

    def test_request_missing_all_deduplicates_panes_in_order(self):
        requests = Mock()
        requests.attach_mock(self.screen_request, "screen")
        requests.attach_mock(self.ax_request, "ax")
        requests.attach_mock(self.input_request, "input")
        self.assertEqual(permissions.request_missing_permissions(), {
            "requested": ["屏幕录制", "辅助功能", "模拟输入"],
            "status": {"屏幕录制": False, "辅助功能": False, "模拟输入": False},
            "missing": ["屏幕录制", "辅助功能", "模拟输入"],
            "panes": ["Privacy_ScreenCapture", "Privacy_Accessibility"],
            "needs_restart_hint": True,
        })
        self.assertEqual(requests.mock_calls, [call.screen(), call.ax(self.ax_options), call.input()])

    def test_request_missing_rechecks_and_clears_restart_hint_when_granted(self):
        self.screen_probe.side_effect = [False, True]
        self.ax_probe.side_effect = [None, True]
        self.input_probe.side_effect = [False, True]
        self.assertEqual(permissions.request_missing_permissions(), {
            "requested": ["屏幕录制", "辅助功能", "模拟输入"],
            "status": {"屏幕录制": True, "辅助功能": True, "模拟输入": True},
            "missing": [],
            "panes": [],
            "needs_restart_hint": False,
        })
        self.screen_request.assert_called_once_with()
        self.ax_request.assert_called_once_with(self.ax_options)
        self.input_request.assert_called_once_with()

    def test_request_missing_opens_only_panes_for_permissions_still_missing(self):
        self.screen_probe.side_effect = [None, True]
        self.ax_probe.return_value = True
        self.input_probe.side_effect = [False, None]
        self.assertEqual(permissions.request_missing_permissions(), {
            "requested": ["屏幕录制", "模拟输入"],
            "status": {"屏幕录制": True, "辅助功能": True, "模拟输入": None},
            "missing": ["模拟输入"],
            "panes": ["Privacy_Accessibility"],
            "needs_restart_hint": False,
        })
        self.screen_request.assert_called_once_with()
        self.ax_request.assert_not_called()
        self.input_request.assert_called_once_with()

    def test_request_missing_restart_hint_when_accessibility_granted_but_input_denied(self):
        self.screen_probe.return_value = True
        self.ax_probe.return_value = True
        self.input_probe.return_value = False

        result = permissions.request_missing_permissions()

        self.assertEqual(result, {
            "requested": ["模拟输入"],
            "status": {"屏幕录制": True, "辅助功能": True, "模拟输入": False},
            "missing": ["模拟输入"],
            "panes": [],
            "needs_restart_hint": True,
        })
        self.screen_request.assert_not_called()
        self.ax_request.assert_not_called()
        self.input_request.assert_called_once_with()

    def test_request_missing_no_restart_hint_when_input_status_unknown(self):
        self.screen_probe.return_value = True
        self.ax_probe.return_value = True
        self.input_probe.side_effect = RuntimeError("probe failed")

        result = permissions.request_missing_permissions()

        self.assertEqual(result["status"], {
            "屏幕录制": True, "辅助功能": True, "模拟输入": None,
        })
        self.assertEqual(result["requested"], ["模拟输入"])
        self.assertEqual(result["missing"], ["模拟输入"])
        self.assertEqual(result["panes"], ["Privacy_Accessibility"])
        self.assertIs(result["needs_restart_hint"], False)
        self.screen_request.assert_not_called()
        self.ax_request.assert_not_called()
        self.input_request.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
