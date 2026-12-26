"""Runner 运行中控制的离线测试：暂停、恢复、立即检查、热更新配置。

时钟是假的，睡眠只推进时钟；机器人也是假的，不截图、不点击、不启动任何进程。
"""
import re
import tempfile
import types
import unittest
from datetime import datetime
from datetime import time as clock_time
from pathlib import Path
from unittest import mock

from tests.test_runner_recovery import (
    EXIT_ERROR, EXIT_OK, EXIT_SAFETY, BotError, FakeNotifier, Runner, Schedule, TransientBlock, base_cfg, bot_mod, runner_mod,
    validate_config,
)

NOON = datetime(2026, 12, 23, 12, 0, 0).timestamp()
ESCORT = {"chapter": "第二章", "name": "护航任务", "fleet": 8}
BLOCKADE = {"chapter": "第四章", "name": "突破封锁线", "fleet": 7}


class FakeClock:
    """替掉 runner 里的 time 和 datetime；等待时推进时间，并在到点时执行安排好的操作。"""

    def __init__(self, start=NOON):
        self.value = start
        self.plan = []
        clock = self

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(clock.value)

        self.datetime = FakeDatetime
        self.time = types.SimpleNamespace(time=lambda: clock.value, monotonic=lambda: clock.value)

    def at(self, seconds, action):
        """从现在起 seconds 秒后执行 action。"""
        self.plan.append((self.value + seconds, action))
        self.plan.sort(key=lambda item: item[0])

    def advance(self, seconds):
        self.value += seconds
        while self.plan and self.plan[0][0] <= self.value:
            self.plan.pop(0)[1]()


class FakeStop:
    """代替 threading.Event：wait 不真的等，只推进假时钟。"""

    def __init__(self, clock):
        self.clock, self.flag = clock, False

    def is_set(self):
        return self.flag

    def set(self):
        self.flag = True

    def wait(self, seconds):
        if not self.flag:
            self.clock.advance(seconds)
        return self.flag


class FakeBot:
    """按脚本返回每轮结果，并记录每轮发生的时间和当时的设置。"""

    script: list = []
    rounds: list = []
    clock: FakeClock = None
    round_seconds = 10
    page, detail = "occluded", ""  # 只读探测看到的界面和说明
    away = False  # 用户不在电脑前
    records: list = []  # 入账的收取

    def __init__(self, cfg, *, dry_run=False, can_act=None, stats_store=None, on_stats=None, game_use=None):
        self.cfg, self.dry_run, self.can_act = cfg, dry_run, can_act
        self.idle_needed = float(cfg.get("require_user_idle_seconds", 60))
        self.exps = [bot_mod.Expedition(e["chapter"], e["name"], e["fleet"]) for e in cfg["expeditions"]]
        self.status = [{**e, "state": None, "remaining": None, "due_at": None, "reason": ""} for e in cfg["expeditions"]]
        self.settlement, self.confirmed, self.unresolved, self.former = None, "", 0, {}
        self.ctl = types.SimpleNamespace(_last_relaunch=None, sequence_active=False, background=False)
        self.probes, self.lent = 0, False

    take_over = bot_mod.ExpeditionBot.take_over

    def run_once(self):
        FakeBot.rounds.append(types.SimpleNamespace(
            at=self.clock.value - NOON, idle=self.idle_needed, lent=self.lent, bot=self, dry_run=self.dry_run))
        self.clock.advance(self.round_seconds)
        step = self.script.pop(0) if self.script else 3600
        if callable(step):
            step = step(self)
        if isinstance(step, Exception):
            raise step
        return step

    def probe_screen(self):
        self.probes += 1
        return self.page, None, self.detail

    def maybe_relaunch_game(self):
        return False

    def user_away(self):
        return self.away

    def _record_collect(self, summary, event_id):
        self.records.append(event_id)


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        FakeBot.clock, FakeBot.rounds, FakeBot.script = self.clock, [], []
        FakeBot.page, FakeBot.detail, FakeBot.away, FakeBot.records = "occluded", "", False, []
        self.popen = mock.Mock()
        for target, value in (("time", self.clock.time), ("datetime", self.clock.datetime), ("ExpeditionBot", FakeBot)):
            patcher = mock.patch.object(runner_mod, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(runner_mod.subprocess, "Popen", self.popen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, cfg=None, schedule=None, **kwargs):
        self.events = []
        self.runner = Runner(
            cfg or base_cfg(collect_delay_minutes=[0, 0], require_user_idle_seconds=60), schedule or Schedule(None),
            on_event=lambda kind, data: self.events.append((self.clock.value - NOON, kind, data)),
            notifier=FakeNotifier(), **kwargs)
        self.runner._stop = FakeStop(self.clock)
        return self.runner

    def run_until(self, seconds):
        """运行到第 seconds 秒时停止。"""
        self.clock.at(seconds - (self.clock.value - NOON), self.runner.stop)
        self.assertEqual(self.runner.run(), EXIT_OK)

    def states(self):
        """（发生的秒数, 状态, 下次检查的秒数或 None），连续相同的状态只留第一次。"""
        out = []
        for at, kind, data in self.events:
            if kind == "state":
                upcoming = data["next_check"]
                out.append((round(at), data["state"], None if upcoming is None else round(upcoming - NOON)))
        return out

    def round_times(self):
        return [round(item.at) for item in FakeBot.rounds]


class RunnerControlTests(RunnerCase):
    # ----- 立即检查 -----
    def test_check_now_runs_a_round_without_waiting_for_idle(self):
        runner = self.make()
        self.clock.at(600, lambda: self.assertTrue(runner.check_now()))
        self.run_until(700)
        self.assertEqual(self.round_times(), [0, 600])
        self.assertEqual([item.idle for item in FakeBot.rounds], [60, 0])
        self.assertEqual(runner.bot.idle_needed, 60)  # 只对这一轮有效

    def test_idle_requirement_is_restored_when_the_forced_round_fails(self):
        runner = self.make()
        FakeBot.script = [3600, BotError("识别失败")]
        self.clock.at(600, runner.check_now)
        self.run_until(620)
        self.assertEqual(runner.bot.idle_needed, 60)

    def test_check_now_is_refused_when_paused_stopped_or_outside_the_window(self):
        runner = self.make()
        runner.pause()
        self.assertFalse(runner.check_now())
        runner.resume()
        self.assertTrue(runner.check_now())
        runner.stop()
        self.assertFalse(runner.check_now())
        night = self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["20:00-23:00"]}))
        self.assertFalse(night.check_now())

    def test_check_now_while_blocked_probes_at_once_and_restarts_the_backoff(self):
        runner = self.make(base_cfg(transient_backoff_seconds=[100, 400, 900]))
        FakeBot.script = [TransientBlock("occluded", "窗口被遮挡")]
        # 第 10 秒受阻，110 秒探测仍受阻，本应等到 510 秒
        self.clock.at(200, runner.check_now)
        self.run_until(250)
        self.assertEqual(runner.bot.probes, 2)
        blocked = [(at, upcoming) for at, state, upcoming in self.states() if state == "blocked"]
        self.assertEqual(blocked, [(10, 110), (110, 510), (200, 300)])
        self.assertEqual(self.round_times(), [0])  # 仍受阻时只探测，不处理远征

    def blocked_waits(self):
        return [upcoming - at for at, state, upcoming in self.states() if state == "blocked"]

    def test_block_that_only_looks_over_keeps_its_backoff_and_its_one_notice(self):
        """按钮被盖住时，只读探测看到的画面是正常的，一去点又被挡住：不能每隔几分钟就重新通知一次。"""
        self.make(base_cfg(transient_backoff_seconds=[100, 400, 900]))
        FakeBot.page = "expedition"
        FakeBot.script = [TransientBlock("occluded", "窗口被遮挡")] * 4
        self.run_until(3000)
        self.assertEqual(self.blocked_waits(), [100, 400, 900, 900])
        self.assertEqual(len(self.round_times()), 5)
        self.assertEqual(self.runner.notifier.cleared, ["block:"])  # 第 5 轮做完了，才算真的恢复

    def test_new_kind_of_block_and_a_finished_round_start_over(self):
        self.make(base_cfg(transient_backoff_seconds=[100, 400, 900]))
        FakeBot.page = "expedition"
        occluded, missing = TransientBlock("occluded", "窗口被遮挡"), TransientBlock("window_missing", "窗口不见了")
        FakeBot.script = [occluded, occluded, missing, 100, 100, missing]
        self.run_until(3500)  # 正常的两轮之间还有几分钟随机延迟
        self.assertEqual(self.blocked_waits(), [100, 400, 100, 100])
        self.assertEqual(self.runner.notifier.cleared, ["block:", "block:", "block:"])

    def test_minimized_game_is_brought_back_once_the_user_has_left(self):
        """最小化的窗口只读探测永远看不到。用户还在时不去还原，离开之后由下一轮还原，不会一直等下去。"""
        self.make(base_cfg(transient_backoff_seconds=[100]))
        FakeBot.page, FakeBot.script = "window_missing", [TransientBlock("window_missing", "窗口不见了")]
        self.clock.at(350, lambda: setattr(FakeBot, "away", True))
        self.run_until(500)
        self.assertEqual(self.round_times(), [0, 410])

    # ----- 暂停与恢复 -----
    def test_timed_pause_resumes_by_itself_and_keeps_the_original_deadline(self):
        runner = self.make()
        self.clock.at(100, lambda: runner.pause(600))
        self.clock.at(200, lambda: self.assertTrue(runner.paused))
        self.run_until(3700)
        self.assertEqual(self.round_times(), [0, 3610])
        self.assertEqual(self.states()[:5], [
            (0, "running", None), (10, "sleeping", 3610), (100, "paused", 700), (700, "sleeping", 3610),
            (3610, "running", None)])
        self.assertFalse(runner.paused)

    def test_pause_past_the_deadline_checks_right_after_resuming(self):
        runner = self.make()
        self.clock.at(100, runner.pause)
        self.clock.at(5000, runner.resume)
        self.run_until(5100)
        self.assertIn((100, "paused", None), self.states())  # 手动恢复的暂停没有预计时间
        self.assertEqual(self.round_times()[0], 0)
        self.assertAlmostEqual(self.round_times()[1], 5000, delta=2)

    def test_pause_during_a_round_takes_effect_after_it_finishes(self):
        runner = self.make()
        self.clock.at(5, lambda: runner.pause(60))
        self.run_until(100)
        self.assertEqual([state for _, state, _ in self.states()],
                         ["running", "sleeping", "paused", "sleeping", "stopped"])
        self.assertEqual(self.round_times(), [0])

    def test_changing_the_pause_length_updates_the_shown_time(self):
        runner = self.make()
        self.clock.at(100, lambda: runner.pause(600))
        self.clock.at(200, lambda: runner.pause(3600))
        self.run_until(300)
        paused = [(at, upcoming) for at, state, upcoming in self.states() if state == "paused"]
        self.assertEqual(paused, [(100, 700), (200, 3800)])

    def test_pausing_drops_an_unhandled_check_request(self):
        runner = self.make()
        self.clock.at(5, runner.check_now)
        self.clock.at(6, lambda: runner.pause(60))
        self.run_until(300)
        self.assertEqual(self.round_times(), [0])

    def test_stop_ends_a_pause(self):
        runner = self.make()
        self.clock.at(100, runner.pause)
        self.run_until(200)
        self.assertEqual([state for _, state, _ in self.states()], ["running", "sleeping", "paused", "stopped"])
        self.assertEqual((self.states()[-1][0], self.events[-1][2]["message"]), (200, "已停止"))

    def test_resuming_after_the_window_closed_waits_for_the_next_window(self):
        runner = self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["08:00-13:00"]}))
        self.clock.at(100, lambda: runner.pause(2 * 3600))  # 14:01 恢复，时段 13:00 已结束
        self.run_until(2 * 3600 + 200)
        self.assertEqual(self.round_times(), [0])
        self.assertEqual([state for _, state, _ in self.states()][-2:], ["waiting_window", "stopped"])

    # ----- 换设置 -----
    def test_same_expeditions_keep_the_current_countdown(self):
        runner = self.make()
        new_cfg = base_cfg(collect_delay_minutes=[5, 5], require_user_idle_seconds=30, retention_hours=48,
                           transient_backoff_seconds=[7])
        self.clock.at(100, lambda: runner.update_config(new_cfg, Schedule(None)))
        self.run_until(3700)
        self.assertEqual(self.round_times(), [0, 3610])
        self.assertEqual(FakeBot.rounds[1].idle, 30)
        self.assertEqual((runner.cfg, runner.retention_hours, runner.backoff), (new_cfg, 48, (7.0,)))
        self.assertIn("status", [kind for _, kind, _ in self.events])

    def test_changed_expeditions_are_checked_at_once_and_known_fleets_keep_their_status(self):
        runner = self.make(base_cfg(collect_delay_minutes=[0, 0], expeditions=[ESCORT]))
        runner.bot.status[0].update(state="running", remaining=500, due_at=NOON + 500)
        self.clock.at(100, lambda: runner.update_config(base_cfg(expeditions=[ESCORT, BLOCKADE]), Schedule(None)))
        self.run_until(150)
        self.assertEqual(self.round_times(), [0, 100])
        shown = next(data for at, kind, data in self.events if kind == "status" and round(at) == 100)["expeditions"]
        self.assertEqual([(s["fleet"], s["state"]) for s in shown], [(8, "running"), (7, None)])

    def test_turning_on_dry_run_checks_at_once_with_the_new_mode(self):
        runner = self.make()
        self.clock.at(100, lambda: runner.update_config(runner.cfg, Schedule(None), dry_run=True))
        self.run_until(150)
        self.assertEqual([(round(item.at), item.dry_run) for item in FakeBot.rounds], [(0, False), (100, True)])
        self.assertTrue(runner.dry_run)

    def test_update_without_dry_run_keeps_the_current_mode(self):
        runner = self.make(dry_run=True)
        self.clock.at(100, lambda: runner.update_config(runner.cfg, Schedule(None)))
        self.run_until(150)
        self.assertTrue(runner.dry_run)
        self.assertEqual(self.round_times(), [0])

    def test_invalid_config_is_rejected_without_touching_the_run(self):
        runner = self.make()
        old_cfg = runner.cfg
        with self.assertRaises(ValueError):
            runner.update_config(base_cfg(expeditions=[]), Schedule(None))
        self.clock.at(100, lambda: None)
        self.run_until(200)
        self.assertIs(runner.cfg, old_cfg)
        self.assertEqual(self.round_times(), [0])

    def test_shorter_window_cuts_the_current_sleep_short(self):
        runner = self.make()
        until_12_10 = Schedule.from_config({"mode": "windows", "windows": ["08:00-12:10"]})
        self.clock.at(100, lambda: runner.update_config(runner.cfg, until_12_10))
        self.run_until(700)
        self.assertEqual(self.round_times(), [0])
        waiting = [at for at, state, _ in self.states() if state == "waiting_window"]
        self.assertAlmostEqual(waiting[0], 600, delta=2)  # 12:10 一到就转为等待

    def test_window_that_closed_during_a_round_is_noticed_at_once(self):
        FakeBot.round_seconds, before = 120, FakeBot.round_seconds
        self.addCleanup(setattr, FakeBot, "round_seconds", before)
        self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["08:00-12:01"]}))
        self.run_until(600)
        waiting = [at for at, state, _ in self.states() if state == "waiting_window"]
        self.assertAlmostEqual(waiting[0], 121, delta=2)

    def test_schedule_that_excludes_the_present_takes_effect_at_once(self):
        runner = self.make()
        evening = Schedule.from_config({"mode": "windows", "windows": ["20:00-23:00"]})
        self.clock.at(100, lambda: runner.update_config(runner.cfg, evening))
        self.run_until(150)
        self.assertEqual(self.round_times(), [0])
        waiting = [at for at, state, _ in self.states() if state == "waiting_window"]
        self.assertAlmostEqual(waiting[0], 101, delta=2)

    def test_waiting_for_a_window_is_one_long_wait(self):
        self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["20:00-23:00"]}))
        self.run_until(3600)
        self.assertEqual([state for _, state, _ in self.states()], ["waiting_window", "stopped"])
        self.assertAlmostEqual(self.states()[0][2], 8 * 3600 + 165, delta=136)  # 20:00 之后 30～300 秒

    def test_next_check_inside_the_window_is_shown_as_it_is(self):
        self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["08:00-13:00"]}))
        FakeBot.script = [600]
        self.run_until(500)
        self.assertEqual(self.states()[1], (10, "sleeping", 610))

    def test_new_schedule_can_end_the_wait_for_a_window(self):
        runner = self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["20:00-23:00"]}))
        self.clock.at(100, lambda: runner.update_config(runner.cfg, Schedule(None)))
        self.run_until(150)
        self.assertEqual(self.round_times(), [100])

    def test_update_while_paused_applies_after_resuming(self):
        runner = self.make(base_cfg(collect_delay_minutes=[0, 0], expeditions=[ESCORT]))
        self.clock.at(100, runner.pause)
        self.clock.at(200, lambda: runner.update_config(base_cfg(expeditions=[BLOCKADE]), Schedule(None)))
        self.clock.at(500, runner.resume)
        self.run_until(550)
        self.assertEqual(self.round_times()[0], 0)
        self.assertAlmostEqual(self.round_times()[1], 500, delta=2)
        self.assertEqual([exp.name for exp in FakeBot.rounds[1].bot.exps], ["突破封锁线"])

    def test_settings_still_waiting_when_stopped_are_left_alone(self):
        runner = self.make()
        bot = runner.bot
        self.clock.at(100, runner.pause)
        self.clock.at(200, lambda: runner.update_config(base_cfg(expeditions=[BLOCKADE]), Schedule(None)))
        self.run_until(300)
        self.assertIs(runner.bot, bot)

    def test_relaunch_cooldown_survives_an_update(self):
        runner = self.make()
        runner.bot.ctl._last_relaunch = 123.0
        self.clock.at(100, lambda: runner.update_config(base_cfg(auto_relaunch_game=True), Schedule(None)))
        self.run_until(150)
        self.assertEqual(runner.bot.ctl._last_relaunch, 123.0)

    def test_notifier_is_rebuilt_only_when_its_settings_change(self):
        runner = self.make()
        old = runner.notifier
        self.clock.at(100, lambda: runner.update_config(base_cfg(retention_hours=48), Schedule(None)))
        self.run_until(150)
        self.assertIs(runner.notifier, old)

        self.clock.value = NOON
        runner = self.make()
        changed = base_cfg(notifications={"macos_enabled": False, "webhook_url": ""})
        self.clock.at(100, lambda: runner.update_config(changed, Schedule(None)))
        self.run_until(150)
        self.assertFalse(runner.notifier.macos_enabled)

    def test_retention_applies_at_once_even_while_paused(self):
        """暂停时后台也在清理日志：改长了保留时间，就不能再按旧的删。"""
        runner = self.make()
        self.clock.at(100, runner.pause)
        self.clock.at(200, lambda: runner.update_config(base_cfg(retention_hours=72), Schedule(None)))
        self.clock.at(201, lambda: self.assertEqual(runner.retention_hours, 72))
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(runner_mod, "cleanup_logs", return_value={}) as clean:
            runner.base_dir = Path(folder)
            self.run_until(2 * 3600)
        self.assertGreaterEqual(clean.call_count, 7)  # 暂停的两小时里每 15 分钟清理一次
        self.assertEqual(clean.call_args.args, (runner.base_dir, 72))

    # ----- 没走完的结算 -----
    def test_own_settlement_page_ends_the_wait_and_is_continued(self):
        self.make(base_cfg(transient_backoff_seconds=[100]))
        FakeBot.script, FakeBot.page = [TransientBlock("occluded", "窗口被遮挡")], "own_settlement"
        self.run_until(150)
        self.assertEqual(self.round_times(), [0, 110])

    def test_unfinished_settlement_survives_new_settings_only_if_the_mission_is_still_configured(self):
        """不再配置的任务，结算就不接着点了；奖励已经领到的，照样记账。只是换了舰队的，按新的舰队号接着核对。"""
        other_fleet = {**ESCORT, "fleet": 6}
        for expeditions, opened, kept, records in (([ESCORT, BLOCKADE], True, 8, []), ([other_fleet], True, 6, []),
                                                   ([BLOCKADE], True, None, ["收取-1"]), ([BLOCKADE], False, None, [])):
            with self.subTest(expeditions=expeditions, opened=opened):
                self.clock.value, FakeBot.records, seen = NOON, [], []
                runner = self.make(base_cfg(expeditions=[ESCORT]))
                runner.bot.settlement = settlement = self.settlement(opened)
                self.clock.at(100, lambda: runner.update_config(base_cfg(expeditions=expeditions), Schedule(None)))
                self.clock.at(140, lambda: seen.extend([runner.bot.settlement, list(FakeBot.records)]))
                self.run_until(150)
                self.assertEqual(seen, [settlement if kept else None, records])
                if kept:
                    self.assertEqual((settlement.exp.fleet, settlement.seen_fleet), (kept, None))

    @staticmethod
    def settlement(opened=True):
        return types.SimpleNamespace(exp=bot_mod.Expedition(**ESCORT), opened=opened, summary=None, event_id="收取-1", seen_fleet=8)

    def test_stopping_with_an_unfinished_settlement_says_so(self):
        """用户可能已经自己点完了：停下来时看一眼画面，真的还开着才提醒。奖励领到了就记账。"""
        for settlement, confirmed, page, warned, records in (
            (self.settlement(), "", "own_settlement", True, 1), (self.settlement(), "", "expedition", False, 1),
            (self.settlement(opened=False), "", "home", False, 0), (self.settlement(opened=False), "", "occluded", True, 0),
            (None, "护航任务", "unknown", True, 0), (None, "护航任务", "expedition", False, 0), (None, "", "occluded", False, 0)):
            with self.subTest(page=page, settlement=settlement, confirmed=confirmed):
                self.clock.value, FakeBot.page, FakeBot.records = NOON, page, []
                runner = self.make()
                runner.bot.settlement, runner.bot.confirmed = settlement, confirmed
                self.run_until(100)
                self.assertEqual("可能还有一次结算没点完" in self.events[-1][2]["message"], warned)
                self.assertEqual(sum(kind == "log" and "可能还有一次结算没点完" in data["message"]
                                     for _, kind, data in self.events), warned)
                self.assertEqual(len(FakeBot.records), records)
                self.assertEqual(runner.bot.probes, settlement is not None or bool(confirmed))

    def test_reward_counts_however_the_watch_ends(self):
        def fails(error):
            def step(bot):
                bot.settlement = self.settlement()
                return error
            return step

        for error, once, code in ((bot_mod.SafetyStop("结算画面不对"), False, EXIT_SAFETY), (BotError("没做完"), False, EXIT_ERROR),
                                  (bot_mod.UserBusy("你正在使用电脑"), True, EXIT_ERROR)):
            with self.subTest(error=str(error)):
                FakeBot.records, FakeBot.script = [], [fails(error)]
                self.make(base_cfg(max_consecutive_errors=1), once=once)
                self.assertEqual(self.runner.run(), code)
                self.assertEqual(FakeBot.records, ["收取-1"])

    def test_waits_while_recorded_clicks_are_running(self):
        hands = runner_mod.inputs.hands
        self.make()
        hands.acquire()
        self.addCleanup(lambda: hands.locked() and hands.release())
        self.clock.at(400, hands.release)
        FakeBot.script = [lambda bot: self.assertTrue(hands.locked()) or 3600]
        self.run_until(1200)
        self.assertEqual(len(self.round_times()), 1)
        self.assertGreaterEqual(self.round_times()[0], 400)
        self.assertFalse(hands.locked())
        self.assertTrue(any("正在录制或执行录好的操作" in data.get("message", "") for _, _, data in self.events))
        self.assertEqual(self.runner.notifier.calls, [])

    def test_screens_from_recorded_clicks_do_not_stop_the_guard(self):
        """受阻等待时也看画面，但执行录好的操作时那是用户让点出来的：打一仗出现「返航」不能当成危险画面停掉。"""
        hands = runner_mod.inputs.hands
        self.make()
        FakeBot.page = "danger"
        self.addCleanup(lambda: hands.locked() and hands.release())
        original = self.runner._run_round

        def run_round(forced):
            try:
                return original(forced)
            except TransientBlock:
                hands.acquire()  # 这一轮刚让开，就开始执行录好的操作
                raise

        FakeBot.script = [TransientBlock("unknown_screen", "认不出的画面")]
        self.runner._run_round = run_round
        self.clock.at(3000, lambda: (setattr(FakeBot, "page", "home"), hands.release()))
        self.run_until(6000)
        self.assertGreater(len(self.round_times()), 1)
        self.assertGreaterEqual(self.round_times()[1], 3000)

    # ----- 出错与停止 -----
    def test_unexpected_error_counts_as_a_failed_round(self):
        self.make(base_cfg(retry_after_error_minutes=1, max_consecutive_errors=2))
        FakeBot.script = [KeyError("x"), 3600, ValueError("y"), TypeError("z")]
        self.clock.at(9000, self.runner.stop)
        self.assertEqual(self.runner.run(), EXIT_ERROR)
        self.assertEqual(len(self.round_times()), 4)
        self.assertEqual(self.events[-1][2]["message"], "连续失败 2 次：z")  # 说清楚最后一次是为什么

    def test_failure_outside_a_round_never_ends_silently(self):
        runner = self.make()
        with mock.patch.object(runner, "_next_wait", side_effect=ZeroDivisionError("算错了")):
            self.assertEqual((runner.run(), runner.exit_code), (EXIT_ERROR, EXIT_ERROR))
        self.assertEqual(self.events[-1][2]["state"], "error")
        self.assertIn("算错了", self.events[-1][2]["message"])
        self.assertEqual([call["level"] for call in runner.notifier.calls], ["error"])

    def test_fleets_seen_before_a_round_failed_are_still_shown(self):
        def fails_halfway(bot):
            bot.status[0].update(state="running", remaining=7200)
            return BotError("第二支舰队识别失败")

        for step, shown in ((fails_halfway, 1), (BotError("一开始就失败"), 0)):
            with self.subTest(shown=shown):
                self.clock.value = NOON
                self.make()
                FakeBot.script = [step]
                self.run_until(50)  # 最早 58 秒重试
                self.assertEqual(sum(kind == "status" for _, kind, _ in self.events), shown)

    def test_fleet_that_needs_the_user_is_reported_once_until_it_recovers(self):
        def round_with(state):
            def step(bot):
                bot.status[0].update(state=state, reason="" if state == "running" else "没能出发")
                return 600
            return step

        cannot_leave, cannot_collect = "第 8 舰队派不出去", "第 8 舰队的远征收不了"
        for states, titles in ((("stuck", "stuck", "stuck", "running", "stuck", "stuck"), [cannot_leave] * 2),
                               (("uncollected", "uncollected", "stuck", "stuck", "running", "uncollected"),
                                [cannot_collect, cannot_leave, cannot_collect])):
            with self.subTest(states=states):
                self.clock.value, FakeBot.rounds = NOON, []
                runner = self.make()
                FakeBot.script = [round_with(state) for state in states]
                self.run_until(3500)
                self.assertEqual(len(self.round_times()), 6)
                self.assertEqual([call["title"] for call in runner.notifier.calls], titles)
                self.assertEqual(runner.notifier.calls[0]["message"], "没能出发（任务：护航任务）")

    def test_pause_or_stop_while_looking_prevents_the_next_round(self):
        """受阻时正在看画面的那一两秒里点了「暂停」「停止」：画面正常也不能再开始一轮；恢复之后才继续。"""
        for action, rounds in (("pause", [0, 200]), ("stop", [0])):
            with self.subTest(action=action):
                self.clock.value, FakeBot.rounds, FakeBot.page = NOON, [], "expedition"
                runner = self.make(base_cfg(transient_backoff_seconds=[100]))
                FakeBot.script = [TransientBlock("occluded", "窗口被遮挡")]
                asked = []

                def probe(bot):
                    if not asked:
                        asked.append(runner.check_now())
                        getattr(runner, action)()
                    return "expedition", None, ""

                self.clock.at(200, runner.resume)
                with mock.patch.object(FakeBot, "probe_screen", probe):
                    self.run_until(300)
                self.assertEqual([round(at, -1) for at in self.round_times()], rounds)
                self.assertEqual(asked, [True])

    def test_stop_during_an_interrupted_round_ends_without_another_wait(self):
        for error in (bot_mod.UserBusy("停止点击"), TransientBlock("occluded", "窗口被遮挡")):
            with self.subTest(error=type(error).__name__):
                self.clock.value = NOON
                runner = self.make()
                FakeBot.script = [error]
                self.run_until(5)
                self.assertEqual([state for _, state, _ in self.states()], ["running", "stopped"])
                self.assertEqual(runner.notifier.calls, [])

    def test_single_check_explains_why_nothing_happened(self):
        evening = Schedule.from_config({"mode": "windows", "windows": ["20:00-23:00"]})
        for schedule, script, code, state, reason in (
                (evening, [], EXIT_OK, "stopped", "不在运行时段"),
                (None, [bot_mod.UserBusy("游戏不在前台")], EXIT_ERROR, "error", "游戏不在前台")):
            with self.subTest(reason=reason):
                self.make(schedule=schedule, once=True)
                FakeBot.script = script
                self.assertEqual(self.runner.run(), code)
                last = self.events[-1][2]
                self.assertEqual(last["state"], state)
                self.assertIn(reason, last["message"])

    def test_single_check_promises_no_retry(self):
        """「只检查一次」之后不会自己再来，不能让用户等着它「自动恢复」。"""
        again = "这次没有检查完，处理好后可以再点「只检查一次」"
        for error, settlement, shown in (
            (TransientBlock("disconnected", "连接断开，等待重新登录后自动恢复。"), None, f"连接断开。{again}"),
            (TransientBlock("window_missing", "找不到游戏窗口：请确认它在当前桌面上。"), None,
             f"找不到游戏窗口：请确认它在当前桌面上。{again}"),
            (bot_mod.UserBusy("你正在操作游戏，稍后再看。"), None, f"你正在操作游戏。{again}"),
            (BotError("切换到 第八章 失败。"), None, f"切换到 第八章 失败。{again}"),
            (bot_mod._unknown_screen("画面一直没有变，已截图。"), None, f"画面一直没有变，已截图。{again}"),
            (bot_mod.UserBusy("你正在使用电脑，结算还没点完。"), self.settlement(),
             "你正在使用电脑，结算还没点完。可能还有一次结算没点完，开始之前先到游戏里看一眼"),
        ):
            with self.subTest(error=str(error)):
                self.make(once=True)
                self.runner.bot.settlement = settlement
                FakeBot.script = [error]
                self.assertEqual(self.runner.run(), EXIT_ERROR)
                self.assertEqual((self.events[-1][2]["state"], self.events[-1][2]["message"]), ("error", shown))

    # ----- 受阻 -----
    def blocked_texts(self, page, detail=""):
        """受阻之后又探测到 page：返回界面和日志里出现的全部文字。"""
        self.clock.value = NOON
        self.make(base_cfg(transient_backoff_seconds=[100]))
        FakeBot.script, FakeBot.page, FakeBot.detail = [TransientBlock("occluded", "窗口被遮挡")], page, detail
        self.clock.at(250, self.runner.stop)
        with self.assertLogs(runner_mod.log, "INFO"):  # 运行日志里 INFO 也会显示
            code = self.runner.run()
        return code, [data["message"] for _, kind, data in self.events if kind in ("state", "log")]

    def test_waiting_says_what_it_waits_for(self):
        """界面和日志里是人话，没有 unknown、disconnected 这类内部代号。"""
        for page, detail, shown in (
            ("disconnected", "", "账号还没有重新登录，登录后会自动继续。"),
            ("reconnecting", "", "游戏还在重新连接服务器，连上后会自动继续。一直连不上的话，请重新打开游戏。"),
            ("unknown", "", "游戏停在认不出的画面，回到港口或远征页后会自动继续。"),
            ("unknown", "你正在操作游戏，停手后再继续。", "你正在操作游戏，停手后再继续。"),
            ("error", "截图命令未完成", "截图命令未完成"),
            ("game_not_running", "", "游戏还没有恢复，过一会儿再看。"),
        ):
            with self.subTest(page=page, detail=detail):
                code, texts = self.blocked_texts(page, detail)
                self.assertEqual(code, EXIT_OK)
                self.assertIn(shown, texts)
                self.assertIn(f"还没有恢复：{shown}", texts)
                self.assertFalse([text for text in texts if re.search("[a-z]{4,}", text)])

    def test_recovery_and_stop_are_described_in_words(self):
        for page in runner_mod.RECOVERED_PAGES:
            with self.subTest(page=page):
                _, texts = self.blocked_texts(page)
                name = bot_mod.PAGE_NAMES[page]
                self.assertIn(f"✅ 已从临时受阻中恢复（当前画面：{name}），继续处理远征", texts)
        code, texts = self.blocked_texts("danger")
        self.assertEqual((code, texts[-1]), (EXIT_SAFETY, f"安全停止：{bot_mod.DANGER_TEXT}"))
        self.assertEqual(self.runner.notifier.calls[-1]["message"], bot_mod.DANGER_TEXT)

    def test_collect_delay_holds_however_soon_the_fleet_returns(self):
        """设了 10～12 分钟的延迟，快回港的舰队也要等这么久；只有没认出来时才提前再看。"""
        runner = self.make(base_cfg(collect_delay_minutes=[10, 12]))
        for remaining in (5, 100, 180, 181, 3600):
            with self.subTest(remaining=remaining):
                waits = [runner._next_wait(remaining) - remaining for _ in range(200)]
                self.assertTrue(600 <= min(waits) and max(waits) <= 720, (min(waits), max(waits)))
        runner.bot.unresolved = 1
        waits = [runner._next_wait(120) for _ in range(200)]
        self.assertTrue(180 <= min(waits) and max(waits) <= 270, (min(waits), max(waits)))

    def test_rounds_are_at_least_a_minute_apart(self):
        runner = self.make(base_cfg(collect_delay_minutes=[0, 0]))
        self.assertEqual([runner._next_wait(remaining) for remaining in (0, 5, 60, 61)], [60, 60, 60, 61])

    def test_single_check_neither_waits_for_idle_nor_keeps_the_mac_awake(self):
        self.make(base_cfg(require_user_idle_seconds=60, keep_awake=True), once=True)
        self.assertEqual(self.runner.run(), EXIT_OK)
        self.assertEqual([item.idle for item in FakeBot.rounds], [0])
        self.popen.assert_not_called()

    def test_unusable_numbers_are_refused_by_name(self):
        for key, bad in (("retry_after_error_minutes", "五"), ("max_sleep_minutes", -1), ("max_sleep_minutes", float("nan")),
                         ("max_sleep_minutes", float("inf")),
                         ("max_consecutive_errors", None), ("max_consecutive_errors", float("inf"))):
            with self.subTest(key=key, value=bad), self.assertRaisesRegex(ValueError, key):
                validate_config(base_cfg(**{key: bad}))
        for bad in (5, [1], [1, 2, 3], ["a", 2], [3, 1], [0, float("inf")]):
            with self.subTest(delay=bad), self.assertRaisesRegex(ValueError, "延迟收取"):
                validate_config(base_cfg(collect_delay_minutes=bad))
        validate_config(base_cfg(retry_after_error_minutes=0, max_sleep_minutes=30.5, max_consecutive_errors=1,
                                 collect_delay_minutes=[0, 0]))

    # ----- 防休眠与睡眠时长 -----
    def test_keep_awake_follows_config_and_dry_run(self):
        runner = self.make(base_cfg(keep_awake=True))
        awake = self.popen.return_value
        self.clock.at(100, lambda: runner.update_config(runner.cfg, Schedule(None), dry_run=True))
        self.clock.at(200, lambda: self.assertEqual((self.popen.call_count, awake.terminate.call_count), (1, 1)))
        self.clock.at(300, lambda: runner.update_config(runner.cfg, Schedule(None), dry_run=False))
        self.run_until(400)
        self.assertEqual((self.popen.call_count, awake.terminate.call_count), (2, 2))  # 停止后也关掉

    def test_keep_awake_is_on_by_default_and_started_only_once(self):
        cfg = base_cfg()
        del cfg["keep_awake"]
        for config, started in ((cfg, 1), (base_cfg(keep_awake=False), 0)):
            with self.subTest(started=started):
                self.clock.value = NOON
                self.popen.reset_mock()
                runner = self.make(config)
                self.clock.at(100, lambda: runner.update_config(runner.cfg, Schedule(None)))  # 换设置时不再起一个
                self.clock.at(150, lambda: self.assertFalse(self.popen.return_value.terminate.called))
                self.run_until(200)
                self.assertEqual((self.popen.call_count, self.popen.return_value.terminate.call_count), (started, started))

    def test_sleep_never_runs_past_the_end_of_the_window(self):
        self.make(schedule=Schedule.from_config({"mode": "windows", "windows": ["08:00-12:30"]}))
        self.run_until(2000)
        self.assertEqual(self.round_times(), [0])
        waiting = [at for at, state, _ in self.states() if state == "waiting_window"]
        self.assertAlmostEqual(waiting[0], 1800, delta=2)
        sleeping = [upcoming for _, state, upcoming in self.states() if state == "sleeping"]
        self.assertEqual(sleeping, [20 * 3600])  # 显示的是明天 08:00，不是永远等不到的 13:00


class OfferedRoundTests(RunnerCase):
    """重复执行录好的操作时，两次之间会让值守来收远征。执行的人由时钟上的安排来扮演。"""

    def setUp(self):
        super().setUp()
        self.hands = runner_mod.inputs.Hands()
        self.enterContext(mock.patch.object(runner_mod.inputs, "hands", self.hands))
        self.hands.acquire()
        self.hands.lends = True

    def offer(self, seconds=20.0):
        self.asked = self.hands.wanted.is_set()
        self.hands.offered.set()
        self.hands.release()
        self.clock.at(seconds, self.take_back)

    def take_back(self):
        self.hands.offered.clear()
        self.back = self.hands.acquire(blocking=False)


    def messages(self):
        return [data["message"] for _, kind, data in self.events if kind == "state"]

    def test_comes_as_soon_as_it_is_offered(self):
        self.make()
        self.runner.bot.ctl.background = True
        self.clock.at(500, self.offer)
        self.run_until(700)
        self.assertTrue(self.asked and self.back)
        self.assertEqual(len(self.round_times()), 1)
        self.assertTrue(500 <= self.round_times()[0] <= 501)
        self.assertEqual((FakeBot.rounds[0].idle, FakeBot.rounds[0].lent), (60, True))  # 不用先等用户停手，但收到一半照样让开
        self.assertFalse(self.runner.bot.lent)
        self.assertIn("推迟：正在执行录好的操作，做完这一次就去收远征。", self.messages())
        self.assertFalse(self.hands.wanted.is_set())

    def test_ordinary_round_in_the_background_still_waits_for_an_idle_user(self):
        self.hands.release()
        self.make()
        self.runner.bot.ctl.background = True
        self.run_until(100)
        self.assertEqual(FakeBot.rounds[0].idle, 60)

    def test_playback_that_simply_ends_is_not_an_offer(self):
        """执行完了或者被你停了，不马上去点：照旧过几分钟再来。"""
        self.make()
        self.clock.at(20, self.hands.release)
        self.run_until(400)
        self.assertGreaterEqual(self.round_times()[0], 90)

    def test_still_waits_for_an_idle_user_when_it_needs_the_mouse(self):
        self.make()
        self.clock.at(500, self.offer)
        self.run_until(700)
        self.assertEqual((FakeBot.rounds[0].idle, FakeBot.rounds[0].lent), (60, False))

    def test_check_now_is_kept_until_it_is_offered(self):
        for background in (False, True):
            with self.subTest(background=background):
                self.clock.value, FakeBot.rounds = NOON, []
                self.make()
                self.runner.bot.ctl.background = background
                self.clock.at(100, lambda: self.assertTrue(self.runner.check_now()))
                self.clock.at(150, self.offer)
                self.clock.at(171, self.hands.release)
                self.clock.at(300, self.runner.check_now)
                self.clock.at(400, self.hands.acquire)
                self.run_until(500)
                self.assertEqual([(item.idle, item.lent) for item in FakeBot.rounds], [(0, background), (0, False)])

    def test_check_now_waits_for_a_long_run_and_counts_once(self):
        """这一次要打很久，值守来问了好几回：还记得你要的是立即检查；查过一次就算数，之后照旧等你停手。"""
        FakeBot.script = [100, 100]
        self.make()
        self.clock.at(100, self.runner.check_now)
        self.clock.at(1500, self.offer)
        self.clock.at(2200, self.offer)
        self.run_until(2300)
        self.assertEqual([item.idle for item in FakeBot.rounds], [0, 60])

    def test_check_now_that_was_postponed_ends_with_a_pause_or_with_the_playback(self):
        """你后来按了暂停，或者执行已经结束：过几分钟才轮到它，不能突然抢你的鼠标。"""
        for pause in (True, False):
            with self.subTest(pause=pause):
                self.clock.value, FakeBot.rounds = NOON, []
                self.hands.acquire(blocking=False)
                self.make()
                self.clock.at(100, self.runner.check_now)
                if pause:
                    self.clock.at(110, self.runner.pause)
                    self.clock.at(120, self.runner.resume)
                self.clock.at(150, self.offer if pause else self.hands.release)
                self.run_until(600)
                self.assertEqual([item.idle for item in FakeBot.rounds][:1], [60])

    def test_short_pause_does_not_lose_the_turn(self):
        self.make()
        self.clock.at(5, self.runner.pause)
        self.clock.at(8, self.runner.resume)
        self.clock.at(20, self.offer)
        self.run_until(60)
        self.assertEqual((self.asked, self.round_times()), (True, [20]))

    def test_pause_does_not_ask_when_nothing_was_due(self):
        self.hands.release()
        self.make()
        self.clock.at(100, self.runner.pause)
        self.clock.at(110, self.runner.resume)
        asked = []
        self.clock.at(150, lambda: asked.append(self.hands.wanted.is_set()))
        self.run_until(200)
        self.assertEqual((asked, len(self.round_times())), ([False], 1))

    def test_offer_taken_by_someone_else_is_not_tried_again_and_again(self):
        self.make()
        tried, acquire = [], self.hands.acquire
        self.hands.acquire = lambda **how: tried.append(1) or acquire(**how)
        self.clock.at(100, self.hands.offered.set)
        self.clock.at(150, self.hands.offered.clear)
        self.run_until(300)
        self.assertLess(len(tried), 6)

    def test_a_failed_round_also_gives_the_game_back(self):
        for error in (bot_mod.UserBusy("你正在操作游戏"), TransientBlock("unknown_screen", "认不出"), KeyError("x")):
            with self.subTest(error=repr(error)):
                self.clock.value, FakeBot.rounds, FakeBot.script = NOON, [], [error]
                self.make()
                rounds = self.hands._rounds
                self.clock.at(500, lambda: self.offer(15))
                self.run_until(600)
                self.assertEqual((len(self.round_times()), self.hands._rounds - rounds, self.back), (1, 1, True))

    def test_nothing_happens_without_a_round_to_do(self):
        """还没到收的时候，让出来也不来。"""
        self.hands.release()
        self.make()
        self.clock.at(400, self.hands.acquire)
        self.clock.at(500, self.offer)
        self.run_until(1000)
        self.assertEqual((self.asked, len(self.round_times())), (False, 1))

    def test_paused_guard_does_not_come(self):
        self.make()
        self.clock.at(300, self.runner.pause)
        self.clock.at(500, self.offer)
        self.run_until(1000)
        self.assertEqual((self.asked, self.round_times()), (False, []))

    def test_outside_the_schedule_it_does_not_come_or_spin(self):
        self.make(schedule=Schedule([(clock_time(11), clock_time(12, 5))]))
        self.clock.at(301, self.offer)
        self.run_until(1000)
        self.assertEqual(self.round_times(), [])
        self.assertLess(len([1 for _, kind, data in self.events if kind == "log" and "不在运行时段" in data["message"]]), 3)

    def test_still_blocked_only_looks_once(self):
        """受阻时先看一眼恢复了没有；没恢复就接着等，不能因为让出来了就一直看。"""
        self.hands.release()
        FakeBot.script = [TransientBlock("unknown_screen", "认不出")]
        self.make(base_cfg(transient_backoff_seconds=[180], require_user_idle_seconds=60))
        self.clock.at(100, self.hands.acquire)
        self.clock.at(400, self.offer)
        self.run_until(500)
        self.assertEqual((self.asked, len(self.round_times()), self.runner.bot.probes), (True, 1, 1))

    def test_checking_once_does_not_keep_asking(self):
        self.make(once=True)
        self.runner.run()
        self.assertFalse(self.hands.wanted.is_set())
        self.assertIn("先不收远征", self.messages()[-1])
        self.assertNotIn("就去收", self.messages()[-1])

    def test_stops_asking_when_it_ends(self):
        self.make()
        self.run_until(100)
        self.assertFalse(self.hands.wanted.is_set())


if __name__ == "__main__":
    unittest.main()
