"""后台值守：真的 ExpeditionBot 和 Controller 对着一个假游戏走，看它有没有打扰用户、什么时候让开、点不动时怎么办。"""
import copy
import tempfile
import time
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

try:
    import AppKit as kit
    import numpy as np

    from wsgr_bot import background, bot as bot_mod, inputs, runner as runner_mod
except ImportError as exc:
    raise unittest.SkipTest(f"没有运行所需的依赖：{exc}")

from tests import test_collect_flow as flow
from wsgr_bot.parse import classify
from wsgr_bot.schedule import Schedule

GAME, CHROME = "com.example.game", "com.google.Chrome"
B, W = flow.B, flow.W
HOME = [B("任务", 1494, 1578), B("船坞", 1728, 1576), B("出征", 2028, 1578)]
SORTIE = flow.TOP + [B("第一章", 202, 773), B("第二章", 165, 910), B("已通关", 1800, 580), B("显示", 1890, 1290)]
SCREENS = copy.deepcopy({  # 那边的测试会改动里面的字框
    "home": HOME, "sortie": SORTIE, "done": flow.EXP_DONE, "result": flow.RESULT, "dialog": flow.CONTINUE_DIALOG,
           "running": flow.EXP_RUNNING, "danger": [B("确定返回港口？", 1056, 757)]})
# 在哪个画面点哪几个字，会到哪个画面
GOES = {("home", "出征"): "sortie", ("sortie", "远征"): "done", ("done", "收获奖励"): "result",
        ("result", "点击继续."): "dialog", ("dialog", "确认"): "running"}
WHOLE_ROUND = ["出征", "远征", "收获奖励", "点击继续.", "确认"]


class Desk:
    """假的桌面和游戏：谁在最前面、用户多久没动、游戏停在哪个画面。时间只在 sleep 时走。"""

    def __init__(self, page="home"):
        self.now, self.page = 1000.0, page
        self.front, self.touched_at = CHROME, 1000.0
        self.busy = True  # 用户一直在动鼠标
        self.win = types.SimpleNamespace(window_id=7, pid=4321, x=100.0, y=50.0, width=1051.0, height=820.0)
        self.taps, self.moves, self.commands = [], [], []
        self.deaf = False  # 后台点击没有反应
        self.on_tap = self.on_sleep = lambda: None
        self.use = None

    def sleep(self, seconds):
        self.now += max(0.0, seconds)
        self.on_sleep()

    def idle(self):
        return 0.0 if self.busy else self.now - self.touched_at

    def switch(self, bundle_id):
        self.front = bundle_id
        self.use.activated(bundle_id)

    def picture(self, win=None):
        img = np.zeros((1640, W, 3), np.uint8)
        img[:, :, list(SCREENS).index(self.page) % 3] = 40 + 30 * list(SCREENS).index(self.page)
        return img, 2.0

    def press(self, win, path, hold):
        (_, x, y), = path
        self.tap(x, y, "后台")

    def click(self, x, y, jitter=0, before_down=None):
        before_down()
        self.tap(x, y, "前台")

    def tap(self, x, y, how):
        left, top = (x - self.win.x) * 2, (y - self.win.y) * 2
        box = min(SCREENS[self.page], key=lambda b: abs(b.x - left) + abs(b.y - top))
        assert abs(box.x - left) <= box.w and abs(box.y - top) <= box.h, (self.page, left, top)
        inputs._last_post = self.now
        self.taps.append((how, box.text))
        if not (self.deaf and how == "后台"):
            self.page = GOES.get((self.page, box.text), self.page)
        self.on_tap()

    def activate(self, pid):
        self.moves.append(("切到", pid))
        self.switch(GAME if pid == 4321 else CHROME)

    def pid(self):
        return 4321 if self.front == GAME else 99


class GuardCase(unittest.TestCase):
    config = {}

    def setUp(self):
        self.desk = desk = Desk()
        stack = ExitStack()
        self.addCleanup(stack.close)
        shots = stack.enter_context(tempfile.TemporaryDirectory())
        clock = types.SimpleNamespace(monotonic=lambda: desk.now, sleep=desk.sleep, time=lambda: desk.now,
                                      time_ns=time.time_ns, strftime=time.strftime)
        for patcher in (
            mock.patch.object(bot_mod, "time", clock), mock.patch.object(inputs, "time", clock),
            mock.patch.object(bot_mod.human, "think", lambda: desk.sleep(0.5)),
            mock.patch.object(bot_mod.human, "glide", lambda *_: None),
            mock.patch.object(bot_mod, "user_idle_seconds", desk.idle),
            mock.patch.object(bot_mod, "find_game_window", lambda bundle: desk.win and types.SimpleNamespace(**vars(desk.win))),
            mock.patch.object(bot_mod, "capture", desk.picture),
            mock.patch.object(bot_mod, "read_screen", lambda img: (
                list(SCREENS[desk.page]), classify(SCREENS[desk.page], W))),
            mock.patch.object(bot_mod, "verify_target", lambda *_: None),
            mock.patch.object(bot_mod, "on_screen", lambda x, y: True),
            mock.patch.object(bot_mod.permissions, "require"), mock.patch.object(bot_mod.permissions, "screen_status", return_value={}),
            mock.patch.object(bot_mod.permissions, "input_status", return_value={}),
            mock.patch.object(bot_mod.subprocess, "run", lambda command, **_: desk.commands.append(command[0])),
            mock.patch.object(bot_mod.Controller, "_game_pid", lambda ctl: 4321),
            mock.patch.object(bot_mod.Controller, "save", lambda ctl, tag: None),
            mock.patch.object(bot_mod.Controller, "chapter_selected_color", lambda ctl, box: box.x == 165),
            mock.patch.object(bot_mod.Controller, "extract_result_summary", lambda ctl, name: {"outcome": "success"}),
            mock.patch.object(background, "press", desk.press),
            mock.patch.object(inputs, "click", desk.click), mock.patch.object(inputs, "activate_pid", desk.activate),
            mock.patch.object(inputs, "move", lambda *at: desk.moves.append(("光标", at))),
            mock.patch.object(inputs, "cursor_pos", lambda: (300, 200)),
            mock.patch.object(inputs, "frontmost_pid", desk.pid),
            mock.patch.object(inputs, "frontmost_bundle_id", lambda: desk.front),
            mock.patch.object(inputs, "_last_post", float("-inf")), mock.patch.object(inputs, "_mark", None),
        ):
            stack.enter_context(patcher)
        self.cfg = {"_base_dir": shots, "bundle_id": GAME, "require_user_idle_seconds": 60,
                    "expeditions": [{"chapter": "第二章", "name": "护航任务", "fleet": 8}], **self.config}
        desk.use = bot_mod.GameUse(GAME)
        self.bot = bot_mod.ExpeditionBot(self.cfg, game_use=desk.use)
        self.ctl = self.bot.ctl

    def texts(self, how="后台"):
        return [text for kind, text in self.desk.taps if kind == how]


class BackgroundRoundTests(GuardCase):
    def test_whole_round_leaves_the_mouse_and_the_windows_alone(self):
        """你一直在用别的应用：照样收取、续派，光标和最前面的应用都不变。"""
        self.assertEqual(self.bot.run_once(), 7199)
        self.assertEqual(self.desk.taps, [("后台", text) for text in WHOLE_ROUND])
        self.assertEqual((self.desk.moves, self.desk.commands, self.desk.front), ([], [], CHROME))
        self.assertTrue(self.ctl.background)

    def test_works_the_same_when_the_game_was_left_in_front(self):
        self.desk.front, self.desk.busy, self.desk.touched_at = GAME, False, 0.0
        self.assertEqual(self.bot.run_once(), 7199)
        self.assertEqual((self.texts(), self.desk.moves), (WHOLE_ROUND, []))

    def test_waits_until_you_have_left_the_game_for_a_while(self):
        self.desk.switch(GAME)
        for front, wait, going in ((GAME, 100, False), (CHROME, 30, False), (CHROME, 31, True)):
            if self.desk.front != front:
                self.desk.switch(front)
            self.desk.sleep(wait)
            with self.subTest(front=front, wait=wait):
                if going:
                    self.bot.run_once()
                else:
                    with self.assertRaisesRegex(bot_mod.UserBusy, "你正在操作游戏（.*，稍后再试。"):
                        self.bot.run_once()
                self.assertEqual(bool(self.desk.taps), going)

    def test_gives_way_when_you_go_to_the_game_in_the_middle(self):
        """还没点开收取：这一轮算了。点开了：等你离开几秒，再接着点完。最前面的应用是你自己切的，不去动它。"""
        for after, taps in (("出征", ["出征"]), ("收获奖励", WHOLE_ROUND)):
            with self.subTest(after=after):
                self.setUp()
                desk = self.desk

                def went_there():
                    if desk.taps[-1][1] == after and desk.front == CHROME and desk.now < 1100:
                        desk.switch(GAME)
                        desk.until = desk.now + 8

                def came_back():
                    if desk.front == GAME and after != "出征" and desk.now > desk.until:
                        desk.switch(CHROME)

                desk.on_tap, desk.on_sleep = went_there, came_back
                if after == "出征":
                    with self.assertRaisesRegex(bot_mod.UserBusy, "你正在操作游戏"):
                        self.bot.run_once()
                    self.assertEqual(desk.front, GAME)
                else:
                    self.bot.run_once()
                self.assertEqual((self.texts(), desk.moves), (taps, []))

    def test_round_between_two_runs_does_not_wait_but_still_gives_way(self):
        """执行录好的操作时让出来的一轮：你刚碰过游戏也马上开始；收到一半你去操作游戏、把它最小化了，照样让开。"""
        self.desk.switch(GAME)
        self.desk.switch(CHROME)
        self.bot.lent = True
        self.assertEqual(self.bot.run_once(), 7199)
        self.assertEqual((self.texts(), self.desk.moves), (WHOLE_ROUND, []))
        for how in ("去操作游戏", "最小化"):
            with self.subTest(how=how):
                self.setUp()
                desk, self.bot.lent = self.desk, True

                def on_tap():
                    if how == "最小化":
                        desk.win = None
                    else:
                        desk.switch(GAME)
                desk.on_tap = on_tap
                with self.assertRaises(bot_mod.TransientBlock if how == "最小化" else bot_mod.UserBusy):
                    self.bot.run_once()
                self.assertEqual((self.texts(), desk.moves, desk.commands), (["出征"], [], []))

    def test_check_now_does_not_wait(self):
        self.desk.switch(GAME)
        self.bot.idle_needed = 0
        self.bot.run_once()
        self.assertEqual(self.texts(), WHOLE_ROUND)

    def test_click_follows_the_window(self):
        """看完画面之后窗口挪了，照样点得准；大小变了就不点。"""
        with mock.patch.object(self.ctl, "_give_way", lambda: vars(self.desk.win).update(x=self.desk.win.x + 40)):
            self.bot.run_once()
        self.assertEqual(self.texts(), WHOLE_ROUND)
        self.desk.taps.clear()
        self.desk.page = "home"
        with mock.patch.object(self.ctl, "_give_way", lambda: vars(self.desk.win).update(width=self.desk.win.width + 9)), \
                self.assertRaisesRegex(bot_mod.CaptureError, "大小"):
            self.bot.run_once()
        self.assertEqual(self.desk.taps, [])

    def test_button_outside_the_screen_is_not_clicked(self):
        with mock.patch.object(bot_mod, "on_screen", lambda x, y: False), self.assertRaisesRegex(bot_mod.TransientBlock, "屏幕外面"):
            self.bot.run_once()
        self.assertEqual(self.desk.taps, [])

    def test_minimised_window_is_left_alone_while_you_are_there(self):
        window, self.desk.win = self.desk.win, None
        with self.assertRaises(bot_mod.TransientBlock) as caught:
            self.bot.run_once()
        self.assertEqual((caught.exception.reason, self.desk.commands, self.desk.moves), ("window_missing", [], []))
        self.assertFalse(self.bot.user_away())
        # 你离开了：还原它，做完切回你的应用
        self.desk.busy, self.desk.touched_at = False, self.desk.now - 100
        self.assertTrue(self.bot.user_away())
        activate = self.desk.activate

        def restore(pid):
            self.desk.win = window
            activate(pid)

        with mock.patch.object(inputs, "activate_pid", restore):
            self.bot.run_once()
        self.assertEqual((self.texts(), self.desk.commands), (WHOLE_ROUND, ["osascript"]))
        self.assertEqual((self.desk.moves, self.desk.front), ([("切到", 4321), ("切到", 99)], CHROME))
        self.assertEqual(self.desk.use.idle(), float("inf"))  # 是本程序切的，不算你在玩

    def test_the_wait_you_set_also_decides_whether_you_are_there(self):
        """「等你停手再操作」设成 10 分钟：90 秒没动鼠标，还是当你在电脑前，不动窗口，也不因为危险对话框结束值守。"""
        self.config = {"require_user_idle_seconds": 600}
        for page, reason in ((None, "window_missing"), ("danger", "unknown_screen")):
            with self.subTest(page=page):
                self.setUp()
                self.desk.busy, self.desk.touched_at = False, self.desk.now - 90
                if page is None:
                    self.desk.win = None
                else:
                    self.desk.page = page
                with self.assertRaises(bot_mod.TransientBlock) as caught:
                    self.bot.run_once()
                self.assertEqual((caught.exception.reason, self.desk.moves), (reason, []))

    def test_check_now_restores_a_minimised_window(self):
        """已经在等窗口了，你又点「立即检查」：现在就还原它，不接着等。"""
        window, self.desk.win = self.desk.win, None
        runner = runner_mod.Runner(self.cfg, Schedule(None), game_use=self.desk.use)
        runner.bot.ctl._game_pid = lambda: 4321
        activate, naps = self.desk.activate, []

        def restore(pid):
            self.desk.win = window
            activate(pid)

        def nap(seconds, **_):
            naps.append(seconds)
            if len(naps) == 1:
                self.assertEqual((self.desk.taps, self.desk.moves), ([], []))
                self.assertNotIn("osascript", self.desk.commands)  # 只发了通知，没去还原
                runner.check_now()
            else:
                runner.stop()
            return True

        with mock.patch.object(inputs, "activate_pid", restore), mock.patch.object(runner, "_sleep", nap):
            runner._loop()
        self.assertEqual((self.texts(), self.desk.front), (WHOLE_ROUND, CHROME))

    def test_reopened_game_stays_behind_what_you_are_doing(self):
        with mock.patch.object(bot_mod.subprocess, "run", return_value=types.SimpleNamespace(returncode=0)) as run, \
                mock.patch.object(bot_mod.Controller, "_game_pid", lambda ctl: None):
            self.ctl.auto_relaunch_game = True
            for background, options in ((True, ["-g"]), (False, [])):
                self.ctl.background, self.ctl._last_relaunch = background, None
                self.assertTrue(self.ctl.maybe_relaunch_game())
                self.assertEqual(run.call_args.args[0], ["/usr/bin/open", *options, "-b", GAME])

    def test_window_that_disappears_before_a_click(self):
        with mock.patch.object(self.ctl, "_find_again", lambda box, *_: (setattr(self.desk, "win", None), (box, ""))[1]), \
                self.assertRaises(bot_mod.TransientBlock) as caught:
            self.bot.run_once()
        self.assertEqual((caught.exception.reason, self.desk.taps), ("window_missing", []))

    def test_danger_dialog_does_not_end_the_guard_while_you_are_at_the_computer(self):
        """多半是你自己打图时打开的，人在用别的应用：请你去关掉，不去点，也不结束值守。没人在才停。"""
        self.desk.page = "danger"
        with self.assertRaises(bot_mod.TransientBlock) as caught:
            self.bot.run_once()
        self.assertEqual((caught.exception.reason, str(caught.exception)), ("unknown_screen", bot_mod.DANGER_TEXT))
        self.assertEqual(self.bot.probe_screen()[::2], ("unknown", bot_mod.DANGER_TEXT))
        self.desk.switch(GAME)
        self.assertEqual(self.bot.probe_screen()[::2], ("unknown", "你正在操作游戏，停手后再继续。"))
        self.desk.switch(CHROME)
        self.desk.busy, self.desk.touched_at = False, self.desk.now
        self.desk.sleep(100)
        self.assertEqual(self.bot.probe_screen()[0], "danger")
        with self.assertRaisesRegex(bot_mod.SafetyStop, "危险"):
            self.bot.run_once()
        self.assertEqual(self.desk.taps, [])


class FallBackTests(GuardCase):
    def nobody_there(self):
        self.desk.busy, self.desk.touched_at = False, self.desk.now - 100

    def blocked_round(self):
        with self.assertRaisesRegex(bot_mod.TransientBlock, "可能有弹窗挡着"):
            self.bot.run_once()

    def test_goes_back_to_the_old_way_when_background_clicks_do_nothing(self):
        """连着两轮一下反应都没有：下一轮改回前台。你在用电脑就先等你停手，不突然抢鼠标。"""
        self.desk.deaf = True
        self.blocked_round()
        self.assertTrue(self.ctl.background)
        with self.assertLogs("wsgr", "WARNING") as logs:
            self.blocked_round()
        self.assertIn(bot_mod.IGNORED_TEXT, logs.output[0])
        self.assertEqual((set(self.desk.taps), self.desk.moves, self.ctl.background), ({("后台", "出征")}, [], False))
        with self.assertRaisesRegex(bot_mod.UserBusy, "你正在使用电脑"):
            self.bot.run_once()
        self.nobody_there()
        self.bot.run_once()
        self.assertEqual(self.texts("前台"), WHOLE_ROUND)
        self.assertEqual(self.desk.front, CHROME)

    def test_tries_the_background_again_after_an_hour(self):
        """多半只是当时有弹窗挡着。你一直在用电脑也会再试；还是没反应的话，一轮就够了。"""
        self.desk.deaf = True
        self.blocked_round()
        self.blocked_round()
        for wait, background in ((bot_mod.BACKGROUND_RETRY_SECONDS - 60, False), (61, True)):
            self.desk.sleep(wait)
            before = len(self.desk.taps)
            with self.subTest(wait=wait), self.assertRaises((bot_mod.UserBusy, bot_mod.TransientBlock)):
                self.bot.run_once()
            self.assertEqual(len(self.desk.taps) > before, background)
        self.assertFalse(self.ctl.background)
        self.desk.deaf = False
        self.desk.sleep(bot_mod.BACKGROUND_RETRY_SECONDS + 1)
        self.desk.taps.clear()
        self.bot.run_once()
        self.assertEqual((self.texts(), self.ctl.background, self.ctl._ignored), (WHOLE_ROUND, True, 0))

    def test_the_only_confirm_is_not_used_for_trying(self):
        """续派的「确认」只点一次。结算没点完时不试后台，等你停手后照旧用前台点完。"""
        self.ctl.background, self.ctl._gave_up = False, self.desk.now
        self.desk.page, self.desk.deaf = "dialog", True
        self.bot.settlement = bot_mod.Settlement(self.bot.exps[0], "collect-1", opened=True)
        self.desk.sleep(bot_mod.BACKGROUND_RETRY_SECONDS + 1)
        with self.assertRaisesRegex(bot_mod.UserBusy, "你正在使用电脑"):
            self.bot.run_once()
        self.nobody_there()
        self.bot.run_once()
        self.assertEqual((self.desk.taps, self.desk.page), ([("前台", "确认")], "running"))

    def test_slow_game_is_not_a_reason_to_give_up(self):
        """点了要过好几秒才有反应，软件已经又点了一次：游戏是收到了的。结算途中也一样。"""
        for page, text, slow in (("sortie", "远征", 5), ("home", "出征", 7), ("result", "点击继续.", 12)):
            with self.subTest(text=text):
                self.setUp()
                desk, press, waiting = self.desk, self.desk.press, []

                def late(win, path, hold):
                    before = desk.page
                    press(win, path, hold)
                    if before == page and desk.page != page:
                        waiting.append((desk.now + slow, desk.page))
                        desk.page = before

                def arrive():
                    if waiting and desk.now >= waiting[0][0]:
                        desk.page = waiting[0][1]
                        waiting.clear()

                desk.on_sleep = arrive
                with mock.patch.object(background, "press", late):
                    for _ in range(4):
                        try:
                            self.bot.run_once()
                            break
                        except bot_mod.TransientBlock:
                            continue
                self.assertEqual((desk.page, self.ctl.background, desk.moves), ("running", True, []))

    def test_closing_a_popup_by_hand_is_enough(self):
        """港口上盖着公告：提醒的是有弹窗挡着；你关掉以后，照样在后台收。"""
        self.desk.deaf = True
        self.blocked_round()
        self.desk.deaf = False
        self.bot.run_once()
        self.assertEqual((self.desk.page, self.ctl.background, self.ctl._ignored), ("running", True, 0))

    def test_you_are_not_thrown_out_of_the_game_when_it_gives_up(self):
        """改回前台的那一刻，你刚好自己打开了游戏：不把你切回原来的应用。"""
        self.desk.deaf = True
        self.blocked_round()
        self.desk.front = GAME  # 没有通知，只看结束时谁在最前面
        self.nobody_there()
        self.blocked_round()
        self.assertEqual((self.ctl.background, self.desk.front, self.desk.moves), (False, GAME, []))

    def test_what_counts_as_an_answer(self):
        """换了页面，或者画面变了一大块。倒计时在走不算；港口的画面自己会动，要离开了才算；答得慢也算。"""
        still = np.zeros((820, 1051, 3), np.uint8)
        ticking, other = still.copy(), still.copy()
        ticking[100:130, 900:1000] = 255
        other[100:400, 300:1000] = 255
        for page, frames, answered in (
                ("expedition", [(still, "expedition")], False), ("expedition", [(ticking, "expedition")], False),
                ("expedition", [(other, "expedition")], True), ("expedition", [(still, "expedition"), (other, "expedition")], True),
                ("home", [(other, "home")], False), ("home", [(other, "home"), (still, "sortie")], True),
                ("expedition", [], None)):  # 点完还没看过，说不准
            with self.subTest(page=page, answered=answered):
                self.ctl._answered, self.ctl._asked = None, (page, background.shrink(still))
                for img, now in frames:
                    self.ctl.img, self.ctl.screen = img, bot_mod.Screen(now)
                    if self.ctl._asked is not None:
                        self.ctl._check_answer()
                self.assertIs(self.ctl._answered, answered)

    def test_one_answer_is_enough_and_rounds_without_one_must_follow_each_other(self):
        for rounds, gives_up in (((False, False), True), ((False, True, False), False), ((False, None, False), True),
                                 ((True, True), False), ((False,), False)):
            with self.subTest(rounds=rounds):
                self.ctl.background, self.ctl._ignored = True, 0
                for answered in rounds:
                    self.ctl._answered = answered
                    self.ctl._judge_background()
                self.assertEqual(self.ctl.background, not gives_up)

    def test_round_that_you_interrupted_proves_nothing(self):
        self.ctl._round_began, self.ctl._answered = self.desk.now - 30, False
        self.desk.switch(GAME)
        for _ in range(3):
            self.ctl._judge_background()
        self.assertEqual((self.ctl.background, self.ctl._ignored), (True, 0))

    def test_one_lost_click_changes_nothing(self):
        self.desk.deaf = True
        self.desk.on_tap = lambda: setattr(self.desk, "deaf", False)
        self.bot.run_once()
        self.assertEqual(self.texts(), ["出征", *WHOLE_ROUND])
        self.assertTrue(self.ctl.background)

    def test_you_are_told(self):
        notes = mock.Mock()
        runner = runner_mod.Runner(self.cfg, Schedule(None), notifier=notes, game_use=self.desk.use)
        self.assertTrue(runner.background)
        self.desk.deaf = True
        self.nobody_there()
        for expected in (True, False):
            with self.assertRaises(bot_mod.TransientBlock):
                runner._run_round(False)
            self.assertEqual(runner.background, expected)
        runner._run_round(False)
        self.assertEqual([call.args[1] for call in notes.notify.call_args_list], [bot_mod.IGNORED_TEXT])


class ForegroundTests(GuardCase):
    config = {"background_clicks": False}

    def test_switch_brings_the_old_way_back(self):
        with self.assertRaisesRegex(bot_mod.UserBusy, "你正在使用电脑（0s 前有操作），稍后再试。"):
            self.bot.run_once()
        self.desk.busy, self.desk.touched_at = False, 0.0
        self.bot.run_once()
        self.assertEqual(self.desk.taps, [("前台", text) for text in WHOLE_ROUND])
        self.assertEqual(self.desk.moves[0], ("切到", 4321))
        self.assertEqual(self.desk.front, CHROME)

    def test_command_line_has_no_background_mode(self):
        """没有图形界面，收不到切换应用的通知。"""
        cfg = {**self.cfg, "background_clicks": True}
        self.assertFalse(bot_mod.ExpeditionBot(cfg).ctl.background)
        self.assertTrue(bot_mod.ExpeditionBot(cfg, game_use=self.desk.use).ctl.background)
        self.assertTrue(bot_mod.ExpeditionBot({k: v for k, v in cfg.items() if k != "background_clicks"},
                                              game_use=self.desk.use).ctl.background)
        with self.assertRaisesRegex(ValueError, "background_clicks"):
            runner_mod.validate_config({**cfg, "background_clicks": "yes"})


class GameUseTests(unittest.TestCase):
    def setUp(self):
        self.now, self.front, self.idle = 1000.0, CHROME, 0.0
        for patcher in (mock.patch.object(bot_mod, "time", types.SimpleNamespace(monotonic=lambda: self.now)),
                        mock.patch.object(bot_mod, "user_idle_seconds", lambda: self.idle),
                        mock.patch.object(inputs, "frontmost_bundle_id", lambda: self.front)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.use = bot_mod.GameUse(GAME)

    def go(self, bundle_id, seconds=0.0):
        self.front = bundle_id
        self.use.activated(bundle_id)
        self.now += seconds

    def test_only_the_game_counts(self):
        self.go("com.apple.finder", 5)
        self.go(None, 5)
        self.assertEqual(self.use.idle(), float("inf"))
        self.go(GAME, 40)
        self.idle = 7.0
        self.assertEqual(self.use.idle(), 7.0)  # 在最前面时看鼠标键盘
        self.idle = 500.0
        self.assertEqual(self.use.idle(), 40.0)
        self.idle = 0.0
        self.go(CHROME, 12)
        self.go("com.apple.finder", 3)
        self.assertEqual(self.use.idle(), 15.0)  # 从离开游戏算起
        self.use.forget()
        self.assertEqual(self.use.idle(), float("inf"))

    def test_our_own_switching_does_not_count(self):
        self.use.ours = True
        self.go(GAME, 1)
        self.use.ours = False
        self.idle = 300.0
        self.assertEqual(self.use.idle(), 300.0)
        self.go(CHROME, 2)
        self.assertEqual(self.use.idle(), 2.0)

    def test_starts_out_knowing_that_the_game_is_in_front(self):
        self.front = GAME
        use = bot_mod.GameUse(GAME)
        use.activated(CHROME)
        self.front = CHROME
        self.assertEqual(use.idle(), 0.0)

    def test_hears_about_other_apps_until_closed(self):
        center = kit.NSWorkspace.sharedWorkspace().notificationCenter()
        note = {kit.NSWorkspaceApplicationKey: kit.NSRunningApplication.currentApplication()}
        self.use.bundle_id = kit.NSRunningApplication.currentApplication().bundleIdentifier()
        self.use.open()
        for heard in (True, False):
            self.use.forget()
            self.use._in_front = False
            center.postNotificationName_object_userInfo_(kit.NSWorkspaceDidActivateApplicationNotification, None, note)
            self.assertEqual(self.use._switched == self.now, heard)
            self.use.close()


if __name__ == "__main__":
    unittest.main()
