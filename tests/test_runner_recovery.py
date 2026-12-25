"""Runner 临时受阻退避 / 只读恢复 / 通知 / 统计上报的离线测试。

全部使用替身（不截图、不点击、不拉起真实游戏、不真实睡眠）。
缺少 cv2 / numpy / Quartz / Vision / AppKit 时只在导入 wsgr_bot.bot / wsgr_bot.runner 的瞬间临时注入空模块，
导入后立刻还原 sys.modules，保证不影响同一进程里的其他测试。
"""
import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from wsgr_bot.gui_model import form_from_config
from wsgr_bot.notify import Notifier
from wsgr_bot.parse import CHAPTER_EXPEDITIONS, Screen
from wsgr_bot.stats import StatsStore

_OPTIONAL_DEPS = ("cv2", "numpy", "Quartz", "Vision", "AppKit")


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

    def do_import():
        return (importlib.import_module("wsgr_bot.bot"),
                importlib.import_module("wsgr_bot.runner"))

    try:
        return do_import()
    except ModuleNotFoundError:
        restore()
        try:
            for name in _OPTIONAL_DEPS:
                if name not in sys.modules:
                    sys.modules[name] = types.ModuleType(name)
            return do_import()
        finally:
            restore()


bot_mod, runner_mod = _load_modules()
TransientBlock = bot_mod.TransientBlock
SafetyStop = bot_mod.SafetyStop
BotError = bot_mod.BotError
Controller = bot_mod.Controller
CaptureError = bot_mod.CaptureError
Runner = runner_mod.Runner
Schedule = runner_mod.Schedule
validate_config = runner_mod.validate_config
EXIT_OK, EXIT_ERROR, EXIT_SAFETY = runner_mod.EXIT_OK, runner_mod.EXIT_ERROR, runner_mod.EXIT_SAFETY

W = 2102


class FakeNotifier:
    def __init__(self):
        self.calls = []
        self.cleared = []

    def notify(self, title, message, **kwargs):
        self.calls.append({"title": title, "message": message, **kwargs})
        return True

    def clear_dedup(self, prefix=None):
        self.cleared.append(prefix)


class RecordingNotifier(Notifier):
    """真实 Notifier（含去重逻辑），记录每次 notify 调用与是否实际发送。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.results = []

    def notify(self, title, message, **kwargs):
        sent = super().notify(title, message, **kwargs)
        self.results.append((kwargs.get("dedup_key"), sent))
        return sent


def _quiet_runner(cmd, timeout=None):
    return types.SimpleNamespace(returncode=0)


def base_cfg(**extra):
    cfg = {
        "bundle_id": "com.example.test",
        "expeditions": [{"chapter": "第二章", "name": "护航任务", "fleet": 8}],
        "require_user_idle_seconds": 0,
        "keep_awake": False,
        "max_consecutive_errors": 5,
        "retry_after_error_minutes": 1,
        "transient_backoff_seconds": [10, 20, 30],
    }
    cfg.update(extra)
    return cfg


class RunnerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def make_runner(self, *, cfg=None, notifier=None, stats_store=None, once=False,
                    max_sleeps=50):
        self.events = []
        self.notifier = notifier if notifier is not None else FakeNotifier()
        runner = Runner(cfg or base_cfg(), Schedule(None), once=once,
                        on_event=lambda kind, data: self.events.append((kind, data)),
                        notifier=self.notifier, stats_store=stats_store)
        self.waits = []

        def fake_sleep(seconds, respect_window=True):
            if runner._stop.is_set():
                return False
            self.waits.append(seconds)
            if len(self.waits) >= max_sleeps:
                runner.stop()
                return False
            return True

        runner._sleep = fake_sleep
        runner.bot.probe_screen = mock.Mock(
            side_effect=AssertionError("未处于受阻状态时不应探测"))
        runner.bot.maybe_relaunch_game = mock.Mock(return_value=False)
        runner.bot.user_away = mock.Mock(return_value=False)
        self.runner = runner
        return runner

    def script_run_once(self, steps):
        """按步骤执行 run_once：异常则抛出，其余作为返回值；步骤耗尽时请求停止。"""
        steps = list(steps)
        runner = self.runner

        def fn():
            if not steps:
                runner.stop()
                return None
            step = steps.pop(0)
            if isinstance(step, BaseException):
                raise step
            return step

        runner.bot.run_once = mock.Mock(side_effect=fn)
        return runner.bot.run_once

    def script_probe(self, statuses):
        statuses = list(statuses)

        def fn():
            if not statuses:
                raise AssertionError("探测次数超出脚本")
            st = statuses.pop(0)
            return st, (Screen(st) if st in ("home", "expedition", "sortie", "prepare",
                                             "danger", "unknown", "disconnected", "reconnecting",
                                             "result", "continue_dialog") else None), ""

        self.runner.bot.probe_screen = mock.Mock(side_effect=fn)
        return self.runner.bot.probe_screen

    def states(self, name=None):
        out = [d for k, d in self.events if k == "state"]
        return [d for d in out if d["state"] == name] if name else out


class TransientBackoffTests(RunnerTestBase):
    def test_transient_block_not_counted_as_consecutive_error(self):
        self.make_runner(cfg=base_cfg(max_consecutive_errors=2))
        steps = [BotError("截图失败")]
        steps += [TransientBlock("occluded", "目标位置被其他窗口遮挡")] * 6
        run_once = self.script_run_once(steps)
        self.script_probe(["home"] * 6)

        code = self.runner.run()

        self.assertEqual(code, EXIT_OK)
        self.assertEqual(run_once.call_count, 8)
        self.assertFalse(any("连续失败" in d["message"] for d in self.states("error")))
        self.assertEqual(len(self.states("blocked")), 6)
        self.assertFalse(any(c.get("level") == "error" for c in self.notifier.calls))

    def test_bot_errors_still_stop_after_max_even_with_transient_in_between(self):
        self.make_runner(cfg=base_cfg(max_consecutive_errors=2))
        run_once = self.script_run_once([
            BotError("a"), TransientBlock("occluded", "遮挡"), BotError("b")])
        self.script_probe(["home"])

        code = self.runner.run()

        self.assertEqual(code, EXIT_ERROR)
        self.assertEqual(run_once.call_count, 3)
        self.assertTrue(any("连续失败 2 次" in d["message"] for d in self.states("error")))

    def test_ladder_backoff_and_probe_only_while_blocked(self):
        self.make_runner()
        run_once = self.script_run_once([TransientBlock("occluded", "被遮挡")])
        probe = self.script_probe(["occluded", "window_missing", "unknown", "error", "expedition"])

        code = self.runner.run()

        self.assertEqual(code, EXIT_OK)
        self.assertEqual(self.waits[:5], [10, 20, 30, 30, 30])
        self.assertEqual(probe.call_count, 5)
        # 首次受阻 1 次 + 恢复后 1 次；受阻期间绝不调用 run_once
        self.assertEqual(run_once.call_count, 2)
        blocked = self.states("blocked")
        self.assertEqual(len(blocked), 5)
        self.assertTrue(all(d["next_check"] for d in blocked))

    def test_default_backoff_is_180_300_600(self):
        cfg = base_cfg()
        del cfg["transient_backoff_seconds"]
        self.make_runner(cfg=cfg)
        self.assertEqual(self.runner.backoff, (180.0, 300.0, 600.0))
        self.script_run_once([TransientBlock("game_not_running", "游戏没有运行")])
        self.script_probe(["game_not_running", "game_not_running", "game_not_running", "home"])
        self.runner.run()
        self.assertEqual(self.waits[:4], [180, 300, 600, 600])

    def test_invalid_backoff_config_falls_back_to_default(self):
        for bad in ("abc", [], [-1], [True], ["x"]):
            with self.subTest(value=bad):
                self.make_runner(cfg=base_cfg(transient_backoff_seconds=bad))
                self.assertEqual(self.runner.backoff, (180.0, 300.0, 600.0))

    def test_probe_statuses_never_trigger_run_once(self):
        for status in ("game_not_running", "window_missing", "occluded",
                       "disconnected", "reconnecting", "unknown", "error"):
            with self.subTest(status=status):
                self.make_runner(max_sleeps=4)
                run_once = self.script_run_once([TransientBlock("occluded", "遮挡")])
                probe = self.script_probe([status] * 10)

                code = self.runner.run()

                self.assertEqual(code, EXIT_OK)
                self.assertEqual(run_once.call_count, 1)
                self.assertEqual(probe.call_count, 3)

    def test_recovery_resets_backoff_and_clears_dedup(self):
        self.make_runner()
        run_once = self.script_run_once([
            TransientBlock("occluded", "遮挡"), TransientBlock("window_missing", "找不到窗口")])
        self.script_probe(["occluded", "home", "window_missing", "sortie"])

        code = self.runner.run()

        self.assertEqual(code, EXIT_OK)
        self.assertEqual(run_once.call_count, 3)
        # 第一次受阻 10, 20；换了一种受阻，从 10 重新开始
        self.assertEqual(self.waits[:4], [10, 20, 10, 20])
        self.assertEqual(self.notifier.cleared, ["block:", "block:"])
        keys = [c.get("dedup_key") for c in self.notifier.calls]
        self.assertEqual(keys, ["block:occluded", "block:occluded",
                                "block:window_missing", "block:window_missing"])
        self.assertTrue(all(c["level"] == "warning" for c in self.notifier.calls))
        self.assertTrue(all(c["title"] == "远征助手等待恢复" for c in self.notifier.calls))

    def test_unknown_probe_uses_unknown_screen_dedup_key(self):
        self.make_runner()
        self.script_run_once([TransientBlock("unknown_screen", "无法识别")])
        self.script_probe(["unknown", "home"])
        self.runner.run()
        keys = [c.get("dedup_key") for c in self.notifier.calls]
        self.assertEqual(keys, ["block:unknown_screen", "block:unknown_screen"])

    def test_disconnected_waits_silently_and_notifies_once(self):
        notifier = RecordingNotifier(macos_enabled=True, runner=_quiet_runner,
                                     clock=lambda: 1000.0)
        self.make_runner(notifier=notifier)
        run_once = self.script_run_once([
            TransientBlock("disconnected", "游戏提示账号已在其他设备登录")])
        self.script_probe(["disconnected"] * 4 + ["home"])

        code = self.runner.run()

        self.assertEqual(code, EXIT_OK)
        self.assertEqual(run_once.call_count, 2)
        self.assertEqual([k for k, _ in notifier.results], ["block:disconnected"] * 5)
        self.assertEqual([s for _, s in notifier.results], [True, False, False, False, False])
        self.runner.bot.maybe_relaunch_game.assert_not_called()

    def test_game_not_running_probe_tries_relaunch_each_wake(self):
        self.make_runner()
        self.script_run_once([TransientBlock("game_not_running", "游戏没有运行")])
        self.script_probe(["game_not_running", "game_not_running", "home"])

        self.runner.run()

        self.assertEqual(self.runner.bot.maybe_relaunch_game.call_count, 2)

    def test_once_mode_transient_returns_error_without_sleep(self):
        self.make_runner(once=True)
        self.script_run_once([TransientBlock("occluded", "遮挡")])

        code = self.runner.run()

        self.assertEqual(code, EXIT_ERROR)
        self.assertEqual(self.waits, [])
        self.assertEqual(self.states()[-1]["state"], "error")
        self.runner.bot.probe_screen.assert_not_called()


class SafetyAndNotifyTests(RunnerTestBase):
    def test_probe_danger_stops_with_safety_and_error_notify(self):
        self.make_runner()
        run_once = self.script_run_once([TransientBlock("occluded", "遮挡")])
        self.script_probe(["danger"])

        code = self.runner.run()

        self.assertEqual(code, EXIT_SAFETY)
        self.assertEqual(run_once.call_count, 1)
        errors = [c for c in self.notifier.calls if c.get("level") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIsNone(errors[0].get("dedup_key"))
        self.assertEqual(self.states()[-1]["state"], "error")

    def test_safety_stop_notifies_error_without_dedup(self):
        self.make_runner()
        self.script_run_once([SafetyStop("危险弹窗")])

        code = self.runner.run()

        self.assertEqual(code, EXIT_SAFETY)
        self.assertEqual(len(self.notifier.calls), 1)
        call = self.notifier.calls[0]
        self.assertEqual(call["level"], "error")
        self.assertNotIn("dedup_key", call)
        self.assertIn("危险弹窗", call["message"])

    def test_max_consecutive_errors_notifies_error(self):
        self.make_runner(cfg=base_cfg(max_consecutive_errors=3))
        self.script_run_once([BotError("x")] * 3)

        code = self.runner.run()

        self.assertEqual(code, EXIT_ERROR)
        errors = [c for c in self.notifier.calls if c.get("level") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertNotIn("dedup_key", errors[0])
        self.assertIn("连续失败 3 次", errors[0]["message"])

    def test_default_notifier_built_from_config(self):
        runner = Runner(base_cfg(), Schedule(None))
        self.assertIsInstance(runner.notifier, Notifier)
        self.assertIsNone(runner.stats_store)

    def test_default_stats_store_persisted_under_base_dir(self):
        cfg = base_cfg(_base_dir=self._tmp.name)
        runner = Runner(cfg, Schedule(None), notifier=FakeNotifier())
        self.assertIsInstance(runner.stats_store, StatsStore)
        self.assertEqual(runner.stats_store.path,
                         Path(self._tmp.name) / "logs" / "stats.json")
        self.assertIs(runner.bot.stats_store, runner.stats_store)


class StatsEventTests(RunnerTestBase):
    def test_startup_emits_stats_and_bot_records_emit_stats(self):
        store = StatsStore(Path(self._tmp.name) / "stats.json")
        store.record_collect(outcome="great_success",
                             resources={"fuel": 10, "ammo": 0, "steel": 0, "bauxite": 0})
        self.make_runner(stats_store=store)

        def round_with_dispatch():
            self.runner.bot._record_dispatch()
            self.runner.bot._record_collect({"outcome": "success", "resources": None}, "evt-1")
            self.runner.bot._record_collect({"outcome": "success", "resources": None}, "evt-1")
            self.runner.stop()
            return None

        self.runner.bot.run_once = mock.Mock(side_effect=round_with_dispatch)

        self.runner.run()

        stats = [d for k, d in self.events if k == "stats"]
        self.assertEqual(len(stats), 4)  # 启动 1 次 + 派遣 1 次 + 收取 2 次（第二次被去重但仍上报快照）
        first = stats[0]
        self.assertEqual(first["today"]["collects"], 1)
        self.assertIn("收取 1 次", first["summary"])
        self.assertIn("大成功 1 次", first["summary"])
        self.assertEqual(stats[1]["today"]["dispatches"], 1)
        self.assertEqual(stats[-1]["today"]["collects"], 2)
        self.assertEqual(store.today()["collects"], 2)
        kinds = [k for k, _ in self.events]
        self.assertLess(kinds.index("stats"), kinds.index("status"))

    def test_no_stats_event_without_store(self):
        self.make_runner()
        self.script_run_once([])
        self.runner.run()
        self.assertFalse(any(k == "stats" for k, _ in self.events))


class ValidateConfigTests(unittest.TestCase):
    def test_example_config_is_ready_to_use(self):
        path = Path(__file__).resolve().parent.parent / "config.example.json"
        cfg = runner_mod.load_config(path)
        self.assertEqual([e["fleet"] for e in cfg["expeditions"]], [5, 6, 7, 8])
        for expedition in cfg["expeditions"]:
            self.assertIn(expedition["name"], CHAPTER_EXPEDITIONS[expedition["chapter"]])
        self.assertEqual(cfg["notifications"]["webhook_url"], "")
        form = form_from_config(json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual((form["mode"], form["delay_min"], form["delay_max"]), ("always", 2, 12))

    def test_valid_automation_fields(self):
        cfg = base_cfg(notifications={"webhook_url": "https://api.day.app/abc"},
                       auto_start_on_launch=True, auto_relaunch_game=False,
                       minimize_to_menubar=True)
        validate_config(cfg)
        validate_config(base_cfg(notifications={"webhook_url": ""}))
        validate_config(base_cfg(notifications={}))

    def test_invalid_webhook(self):
        for url in ("ftp://x.com/a", "https://", "http://exa mple.com", 123):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    validate_config(base_cfg(notifications={"webhook_url": url}))
        with self.assertRaises(ValueError):
            validate_config(base_cfg(notifications="https://a.com"))

    def test_bool_fields_must_be_bool(self):
        for key in ("auto_start_on_launch", "auto_relaunch_game", "minimize_to_menubar"):
            for bad in ("true", 1, None):
                with self.subTest(key=key, value=bad):
                    with self.assertRaises(ValueError):
                        validate_config(base_cfg(**{key: bad}))


class RelaunchCooldownTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.now = [1000.0]
        cfg = base_cfg(_base_dir=self._tmp.name, auto_relaunch_game=True)
        self.bot = bot_mod.ExpeditionBot(cfg)
        self.bot.ctl._clock = lambda: self.now[0]

    def test_config_flag_passed_to_controller(self):
        self.assertTrue(self.bot.ctl.auto_relaunch_game)
        off = bot_mod.ExpeditionBot(base_cfg(_base_dir=self._tmp.name))
        self.assertFalse(off.ctl.auto_relaunch_game)

    def test_relaunch_respects_five_minute_cooldown(self):
        ok = types.SimpleNamespace(returncode=0)
        with mock.patch.object(self.bot.ctl, "_game_pid", return_value=None), \
             mock.patch.object(bot_mod.subprocess, "run", return_value=ok) as run:
            self.assertTrue(self.bot.maybe_relaunch_game())
            self.now[0] += 100
            self.assertFalse(self.bot.maybe_relaunch_game())
            self.now[0] += 199
            self.assertFalse(self.bot.maybe_relaunch_game())
            self.now[0] += 1
            self.assertTrue(self.bot.maybe_relaunch_game())
        self.assertEqual(run.call_count, 2)
        args = run.call_args_list[0].args[0]
        self.assertEqual(args, ["/usr/bin/open", "-b", "com.example.test"])

    def test_failed_relaunch_still_counts_cooldown(self):
        for side in ({"return_value": types.SimpleNamespace(returncode=1)},
                     {"side_effect": OSError("boom")}):
            with self.subTest(side=side):
                self.bot.ctl._last_relaunch = None
                with mock.patch.object(self.bot.ctl, "_game_pid", return_value=None), \
                     mock.patch.object(bot_mod.subprocess, "run", **side) as run:
                    self.assertFalse(self.bot.maybe_relaunch_game())
                    self.now[0] += 10
                    self.assertFalse(self.bot.maybe_relaunch_game())
                    self.assertEqual(run.call_count, 1)
                    self.now[0] += 300
                    self.bot.maybe_relaunch_game()
                    self.assertEqual(run.call_count, 2)

    def test_no_relaunch_when_running_disabled_or_dry_run(self):
        with mock.patch.object(bot_mod.subprocess, "run") as run:
            with mock.patch.object(self.bot.ctl, "_game_pid", return_value=123):
                self.assertFalse(self.bot.maybe_relaunch_game())
            with mock.patch.object(self.bot.ctl, "_game_pid", return_value=None):
                self.bot.ctl.dry_run = True
                self.assertFalse(self.bot.maybe_relaunch_game())
                self.bot.ctl.dry_run = False
                self.bot.ctl.auto_relaunch_game = False
                self.assertFalse(self.bot.maybe_relaunch_game())
        run.assert_not_called()


class ControllerTransientTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ctl = Controller("com.example.test", False, Path(self._tmp.name))

    def test_ensure_window_game_not_running(self):
        with mock.patch.object(bot_mod, "find_game_window", return_value=None), \
             mock.patch.object(self.ctl, "_game_pid", return_value=None), \
             mock.patch.object(bot_mod.subprocess, "run") as run:
            with self.assertRaises(TransientBlock) as ctx:
                self.ctl._ensure_window()
        self.assertEqual(ctx.exception.reason, "game_not_running")
        run.assert_not_called()

    def test_ensure_window_game_not_running_with_relaunch(self):
        self.ctl.auto_relaunch_game = True
        with mock.patch.object(bot_mod, "find_game_window", return_value=None), \
             mock.patch.object(self.ctl, "_game_pid", return_value=None), \
             mock.patch.object(self.ctl, "maybe_relaunch_game", return_value=True) as relaunch:
            with self.assertRaises(TransientBlock) as ctx:
                self.ctl._ensure_window()
        self.assertEqual(ctx.exception.reason, "game_not_running")
        relaunch.assert_called_once()

    def test_ensure_window_missing_after_restore(self):
        with mock.patch.object(bot_mod, "find_game_window", return_value=None), \
             mock.patch.object(self.ctl, "_game_pid", return_value=4321), \
             mock.patch.object(bot_mod.subprocess, "run"), \
             mock.patch.object(bot_mod.inputs, "activate_pid", create=True), \
             mock.patch.object(bot_mod.time, "sleep", lambda *_: None):
            with self.assertRaises(TransientBlock) as ctx:
                self.ctl._ensure_window()
        self.assertEqual(ctx.exception.reason, "window_missing")

    def test_look_occluded_becomes_transient(self):
        self.ctl.win = types.SimpleNamespace(pid=4321)
        with mock.patch.object(self.ctl, "_ensure_window", lambda: None), \
             mock.patch.object(bot_mod, "capture",
                               side_effect=CaptureError("目标位置被其他窗口遮挡（X）")):
            with self.assertRaises(TransientBlock) as ctx:
                self.ctl.look()
        self.assertEqual(ctx.exception.reason, "occluded")

    def test_look_other_capture_error_unchanged(self):
        self.ctl.win = types.SimpleNamespace(pid=4321)
        with mock.patch.object(self.ctl, "_ensure_window", lambda: None), \
             mock.patch.object(bot_mod, "capture", side_effect=CaptureError("截图失败")):
            with self.assertRaises(CaptureError) as ctx:
                self.ctl.look()
        self.assertNotIsInstance(ctx.exception, TransientBlock)

    def _tap_patches(self, verify_side_effect):
        return [
            mock.patch.object(bot_mod.human, "think", lambda: None),
            mock.patch.object(bot_mod.human, "point_in_box", return_value=(100, 100)),
            mock.patch.object(bot_mod.human, "glide", lambda *a, **k: None),
            mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321, create=True),
            mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(0, 0), create=True),
            mock.patch.object(bot_mod.inputs, "click", create=True,
                              side_effect=AssertionError("被遮挡时不应点击")),
            mock.patch.object(bot_mod, "verify_target", side_effect=verify_side_effect),
            mock.patch.object(bot_mod.time, "sleep", lambda *_: None),
        ]

    def test_tap_box_occluded_becomes_transient_without_click(self):
        self.ctl.win = types.SimpleNamespace(pid=4321, x=0, y=0)
        self.ctl.img = types.SimpleNamespace(shape=(1500, W, 3))
        box = types.SimpleNamespace(text="出征", x=2031, y=1574, w=50, h=20, conf=1.0)
        for blocker, text in (("「Safari」的窗口", "「出征」被「Safari」的窗口挡住了"), ("", "「出征」被别的窗口挡住了")):
            with self.subTest(blocker=blocker):
                patches = self._tap_patches(CaptureError("目标位置被其他窗口遮挡（Safari）", blocker=blocker))
                for p in patches:
                    p.start()
                try:
                    with self.assertRaises(TransientBlock) as ctx, self.assertLogs("wsgr", "INFO") as logs:
                        self.ctl.tap_box(box, "测试", recheck=False)
                finally:
                    for p in reversed(patches):
                        p.stop()
                self.assertEqual((ctx.exception.reason, str(ctx.exception)), ("occluded", text))
                self.assertIn("目标位置被其他窗口遮挡（Safari）", logs.output[-1])  # 细节留在日志里

    def test_tap_box_disconnected_recheck_becomes_transient_without_click(self):
        from wsgr_bot.parse import classify
        self.ctl.win = types.SimpleNamespace(pid=4321, x=0, y=0)
        self.ctl.img = types.SimpleNamespace(shape=(1500, W, 3))
        boxes = [types.SimpleNamespace(text="您的账号已经在别的设备上登录", x=1052, y=700,
                                       w=50, h=20, conf=1.0)]
        saved = []

        def fake_look(tag=None):
            self.ctl.boxes = boxes
            self.ctl.screen = classify(boxes, W)
            return self.ctl.screen

        self.ctl.look = fake_look
        self.ctl.save = saved.append
        patches = self._tap_patches(AssertionError("不应核对点击坐标"))
        for p in patches:
            p.start()
        try:
            box = types.SimpleNamespace(text="收获奖励", x=1902, y=582, w=50, h=20, conf=1.0)
            with self.assertRaises(TransientBlock) as ctx:
                self.ctl.tap_box(box, "测试", recheck_fn=lambda: box)
        finally:
            for p in reversed(patches):
                p.stop()
        self.assertEqual(ctx.exception.reason, "disconnected")
        self.assertEqual(saved, ["disconnected"])


class ProbeReadOnlyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ctl = Controller("com.example.test", False, Path(self._tmp.name),
                              auto_relaunch_game=True)
        forbid = AssertionError("只读探测不得激活/还原/点击/拉起")
        self.patches = [
            mock.patch.object(bot_mod.subprocess, "run", side_effect=forbid),
            mock.patch.object(bot_mod.inputs, "activate_pid", create=True, side_effect=forbid),
            mock.patch.object(bot_mod.inputs, "click", create=True, side_effect=forbid),
            mock.patch.object(bot_mod.inputs, "move", create=True, side_effect=forbid),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def test_game_not_running(self):
        with mock.patch.object(self.ctl, "_game_pid", return_value=None), \
             mock.patch.object(bot_mod, "find_game_window",
                               side_effect=AssertionError("不应查找窗口")):
            status, screen, detail = self.ctl.probe()
        self.assertEqual(status, "game_not_running")
        self.assertIsNone(screen)
        self.assertTrue(detail)

    def test_window_missing(self):
        with mock.patch.object(self.ctl, "_game_pid", return_value=4321), \
             mock.patch.object(bot_mod, "find_game_window", return_value=None), \
             mock.patch.object(bot_mod, "capture", side_effect=AssertionError("不应截图")):
            status, screen, _ = self.ctl.probe()
        self.assertEqual((status, screen), ("window_missing", None))

    def test_occluded_and_error(self):
        win = types.SimpleNamespace(pid=4321, window_id=1, x=0, y=0, width=1051, height=750)
        for exc, expected in ((CaptureError("被其他窗口遮挡"), "occluded"),
                              (CaptureError("截图失败"), "error"),
                              (OSError("boom"), "error")):
            with self.subTest(expected=expected, exc=str(exc)):
                with mock.patch.object(self.ctl, "_game_pid", return_value=4321), \
                     mock.patch.object(bot_mod, "find_game_window", return_value=win), \
                     mock.patch.object(bot_mod, "capture", side_effect=exc):
                    status, screen, detail = self.ctl.probe()
                self.assertEqual(status, expected)
                self.assertIsNone(screen)

    def test_returns_classified_page(self):
        win = types.SimpleNamespace(pid=4321, window_id=1, x=0, y=0, width=1051, height=750)
        img = types.SimpleNamespace(shape=(1500, W, 3))
        boxes = [types.SimpleNamespace(text=t, x=x, y=y, w=50, h=20, conf=1.0)
                 for t, x, y in (("任务", 1492, 1572), ("船坞", 1729, 1572), ("出征", 2031, 1574))]
        with mock.patch.object(self.ctl, "_game_pid", return_value=4321), \
             mock.patch.object(bot_mod, "find_game_window", return_value=win), \
             mock.patch.object(bot_mod, "capture", return_value=(img, 2.0)), \
             mock.patch.object(bot_mod, "recognize", return_value=boxes):
            status, screen, _ = self.ctl.probe()
        self.assertEqual(status, "home")
        self.assertEqual(screen.page, "home")

    def test_bot_probe_screen_delegates_and_swallows_errors(self):
        bot = bot_mod.ExpeditionBot(base_cfg(_base_dir=self._tmp.name))
        bot.ctl = mock.Mock(probe=mock.Mock(return_value=("home", None, "")))
        self.assertEqual(bot.probe_screen(), ("home", None, ""))
        bot.ctl.probe.side_effect = RuntimeError("x")
        status, screen, detail = bot.probe_screen()
        self.assertEqual((status, screen), ("error", None))

    def test_pages_left_by_a_user_who_is_still_there_are_not_an_alarm(self):
        """用户自己打图、逛商店时也会出现返航、购买，他还在电脑前就继续等。不是自己点开的结算，总是等用户点完。"""
        busy, leftover = "你正在操作游戏，停手后再继续。", bot_mod.LEFTOVER_TEXT + "请到游戏里看一眼，回到正常画面后会自动继续。"
        bot = bot_mod.ExpeditionBot(base_cfg(_base_dir=self._tmp.name))
        for idle_needed, idle, present in ((0, 10, True), (60, 59, True), (60, 61, False), (0, 999, False),
                                           (300, 200, True), (300, 301, False)):
            bot.idle_needed = idle_needed
            for page in ("danger", "result", "continue_dialog", "home", "occluded", "disconnected", "unknown"):
                with self.subTest(idle_needed=idle_needed, idle=idle, page=page), \
                     mock.patch.object(bot_mod, "user_idle_seconds", return_value=float(idle)):
                    bot.ctl = mock.Mock(probe=mock.Mock(return_value=(page, None, "原文")),
                                        idle_seconds=bot_mod.user_idle_seconds)
                    told = busy if present else leftover
                    waits = page in ("result", "continue_dialog") or present and page == "danger"
                    self.assertEqual(bot.probe_screen(), ("unknown", None, told) if waits else (page, None, "原文"))


if __name__ == "__main__":
    unittest.main()
