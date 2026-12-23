"""用虚拟窗口测试命令行。没有真实截屏、键鼠操作或窗口切换。"""
import contextlib
import io
import unittest
from unittest.mock import patch

import numpy as np

import devtool as cli
from wsgr_bot import inputs, permissions, window


class ToolTests(unittest.TestCase):
    def setUp(self):
        def stub(owner, method, result):
            return self.enterContext(patch.object(owner, method, return_value=result, create=True))

        self.screen = stub(permissions, "screen_status", {"屏幕录制": True})
        self.input = stub(permissions, "input_status", {"辅助功能": True, "模拟输入": True})
        self.win = window.GameWindow(7, 123, -100, 80, 200, 100)
        self.find = stub(cli, "find_game_window", self.win)
        self.image = np.zeros((200, 400, 3), dtype=np.uint8)
        self.capture = stub(cli, "capture", (self.image, 2))
        self.save = stub(cli.cv2, "imwrite", True)
        stub(cli, "recognize", [])
        self.focus = stub(inputs, "frontmost_pid", 123)
        self.activate = stub(inputs, "activate_pid", None)
        self.click = stub(inputs, "click", None)
        self.post = stub(inputs.Quartz, "CGEventPost", None)
        self.move = stub(inputs, "move", None)
        self.cursor = stub(inputs, "cursor_pos", (42, 27))
        self.target = stub(cli, "verify_target", None)
        stub(cli.time, "sleep", None)
        self.out = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.out))
        self.enterContext(contextlib.redirect_stderr(self.out))

    def test_check_is_passive_and_requires_all_three_results(self):
        self.assertEqual(cli.main(["check"]), 0)
        self.input.return_value = {"辅助功能": True, "模拟输入": None}
        self.assertNotEqual(cli.main(["check"]), 0)
        self.assertEqual(self.out.getvalue().count("模拟输入 未知"), 1)
        for call in (self.find, self.capture, self.save, self.activate, self.move, self.post, self.click):
            call.assert_not_called()

    def test_input_denial_blocks_click_before_activation_but_not_shot(self):
        self.input.return_value = {"辅助功能": False, "模拟输入": False}
        self.assertNotEqual(cli.main(["click", "1", "5"]), 0)
        self.capture.assert_not_called()
        self.activate.assert_not_called()
        self.move.assert_not_called()
        self.click.assert_not_called()
        self.assertEqual(cli.main(["shot"]), 0)
        self.save.assert_called_once()

    def test_bad_coordinates_and_missing_window_never_focus_or_click(self):
        for point in [("-1", "10"), ("1", "200"), ("400", "28"), ("nan", "5"), ("0", "inf")]:
            self.assertNotEqual(cli.main(["click", *point]), 0)
        self.find.return_value = None
        self.assertNotEqual(cli.main(["shot"]), 0)
        self.assertIn("窗口", self.out.getvalue())
        self.activate.assert_not_called()
        self.click.assert_not_called()

    def test_focus_failure_and_obstruction_prevent_click(self):
        self.focus.return_value = 321
        self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
        self.focus.return_value = 123
        self.target.side_effect = window.CaptureError("窗口被遮挡")
        self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
        self.click.assert_not_called()
        self.move.assert_not_called()

    def test_pixel_scale_and_failed_post_are_reported_without_retries(self):
        self.focus.side_effect = [321, 123, 123, 123, 123]
        self.click.side_effect = PermissionError("模拟输入 未授权")
        self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
        self.assertIn("模拟输入 未授权", self.out.getvalue())
        self.assertEqual(self.click.call_count, 1)
        self.assertEqual(self.click.call_args.args[:2], (-85, 110))
        self.assertEqual([x.args[0] for x in self.activate.call_args_list], [123, 321])

    def test_unchanged_picture_is_never_reported_as_a_successful_click(self):
        self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
        self.assertIn("未确认", self.out.getvalue())
        self.assertEqual(self.click.call_count, 1)

    def test_valid_click_checks_target_twice_then_restores_cursor_and_focus(self):
        self.focus.side_effect = [321, 123, 123, 123, 123]
        self.cursor.side_effect = [(4, 5), (-85, 110)]
        self.click.side_effect = lambda x, y, **kw: kw["before_down"]()
        self.capture.side_effect = [(self.image, 2), (self.image + 1, 2)]
        self.assertEqual(cli.main(["click", "30", "60"]), 0)
        self.assertEqual(self.target.call_count, 2)
        self.move.assert_called_once_with(4, 5)
        self.assertEqual([x.args[0] for x in self.activate.call_args_list], [123, 321])
        self.assertIn("核对", self.out.getvalue())

    def test_do_not_reclaim_focus_if_user_took_over(self):
        for changed_pid in [123, 555]:
            self.focus.side_effect = [321, 123, changed_pid]
            self.cursor.side_effect = [(4, 5), (990, 280)]
            self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
            self.activate.assert_called_once_with(123)
            self.activate.reset_mock()
            self.move.assert_not_called()

    def test_restore_failure_does_not_hide_the_original_error(self):
        self.focus.side_effect = [321, 123, 123, 123]
        self.cursor.side_effect = [(4, 5), (-85, 110)]
        self.click.side_effect = PermissionError("模拟输入 未授权")
        self.move.side_effect = RuntimeError("无法恢复光标")
        self.activate.side_effect = [None, RuntimeError("无法恢复前台应用")]
        self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
        for detail in ["模拟输入 未授权", "无法恢复光标", "无法恢复前台应用"]:
            self.assertIn(detail, self.out.getvalue())

    def test_mismatched_capture_sizes_stop_before_click(self):
        for scale in [0, 3, float("nan")]:
            self.capture.return_value = (self.image, scale)
            self.assertNotEqual(cli.main(["click", "30", "60"]), 0)
        self.activate.assert_not_called()
        self.click.assert_not_called()

    def test_bad_output_name_rejected_before_any_desktop_action(self):
        self.assertNotEqual(cli.main(["click", "10", "30", "../out"]), 0)
        self.click.assert_not_called()
        self.save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
