"""总览、收益、日志页面数据模型的离线测试。"""
import csv
import io
import unittest
from datetime import date, datetime

from wsgr_bot.dashboard_model import (
    LOG_FILTERS, METRICS, LogEntry, MissionDurations, available_actions, compact_number, current_status, describe_fleet,
    describe_state, earning_details, earning_texts, fmt_wait, great_rate, metric_value, next_return_text,
    parse_log_text, recent_bars, stats_csv,
)

NOW = datetime(2026, 12, 23, 18, 0, 0).timestamp()


def day(collects=0, great=0, fails=0, fuel=0, ammo=0, steel=0, bauxite=0):
    return {"collects": collects, "great_successes": great, "successes": collects - great - fails, "fails": fails,
            "dispatches": 0, "resources": {"fuel": fuel, "ammo": ammo, "steel": steel, "bauxite": bauxite}}


class StateTests(unittest.TestCase):
    def view(self, *args, **kwargs):
        return describe_state(*args, now=NOW, **kwargs)

    def test_sleeping_shows_time_and_wait(self):
        view = self.view("sleeping", "等待舰队回港", NOW + 1500)
        self.assertEqual((view.title, view.detail, view.tone), ("等待舰队回港", "18:25 检查 · 还有 25 分钟", "ok"))
        self.assertEqual((self.view("sleeping").title, self.view("sleeping").detail), ("等待舰队回港", ""))
        self.assertEqual(self.view("sleeping", "先歇一会儿").title, "先歇一会儿")

    def test_postponed_and_retry_reasons_are_readable(self):
        view = self.view("sleeping", "推迟：用户正在使用电脑，稍后再试。", NOW + 120)
        self.assertEqual((view.title, view.detail), ("稍后再处理", "用户正在使用电脑 · 18:02 再试 · 还有 2 分钟"))
        self.assertEqual(self.view("sleeping", "推迟：你正在操作游戏，稍后再看。").detail, "你正在操作游戏")
        self.assertEqual(self.view("sleeping", "推迟：窗口刚被挡住。").detail, "窗口刚被挡住")
        view = self.view("sleeping", "失败后重试：没有识别到章节。", NOW + 300)
        self.assertEqual((view.title, view.detail, view.tone),
                         ("这一轮没成功，稍后重试", "18:05 重试 · 还有 5 分钟 · 没有识别到章节", "warn"))

    def test_running_details(self):
        self.assertEqual(self.view("running", "正在处理远征").detail, "正在操作游戏窗口，请先别动鼠标")
        self.assertEqual(self.view("running", "正在处理远征", background=True).detail, "在后台操作，可以照常用电脑，先别在游戏里点")
        self.assertEqual(self.view("running", "", dry_run=True, background=True).detail, "演练模式：只识别，不点击")
        self.assertEqual(self.view("running", "", pausing=True, dry_run=True).detail, "这一轮处理完就暂停")
        self.assertEqual(self.view("running", "正在停止…").title, "正在停止…")
        self.assertEqual({self.view("running", message).title for message in ("", "运行中")}, {"正在处理远征"})

    def test_dry_run_is_visible_while_waiting(self):
        """演练模式忘了关就一直不收取，等待时也要看得出来。"""
        for state, title in (("sleeping", "等待舰队回港（演练模式）"), ("paused", "已暂停（演练模式）"),
                             ("waiting_window", "等待运行时段（演练模式）"),
                             ("blocked", "暂时受阻，恢复后自动继续（演练模式）"),
                             ("stopped", "未在值守"), ("error", "已停止，需要你处理")):
            with self.subTest(state=state):
                self.assertEqual(self.view(state, dry_run=True).title, title)
                self.assertNotIn("演练", self.view(state).title)

    def test_paused_with_and_without_a_resume_time(self):
        self.assertEqual(self.view("paused", next_check=NOW + 1800).detail, "18:30 自动恢复 · 还有 30 分钟")
        self.assertEqual(self.view("paused").detail, "点「继续」恢复值守")

    def test_blocked_and_window_states(self):
        view = self.view("blocked", "游戏窗口被遮挡。", NOW + 180)
        self.assertEqual((view.title, view.detail, view.tone),
                         ("暂时受阻，恢复后自动继续", "18:03 再看一次 · 还有 3 分钟 · 游戏窗口被遮挡", "warn"))
        self.assertEqual(self.view("waiting_window", "等待运行时段", NOW + 86400).detail, "明天 18:00 开始 · 还有 24 小时")

    def test_stopped_and_error(self):
        self.assertEqual(self.view("stopped", "已停止").detail, "点「开始值守」，自动收取远征并再次派遣")
        self.assertEqual(self.view("stopped", "已完成一轮").detail, "已完成一轮")
        self.assertEqual(self.view("error", "安全停止：出现危险对话框").detail, "出现危险对话框")
        self.assertEqual(self.view("error").detail, "请到「日志」页查看原因")

    def test_wait_text(self):
        self.assertEqual([fmt_wait(value) for value in (-5, 0, 0.2, 59.1, 60, 61, 3600)],
                         ["0 秒", "0 秒", "1 秒", "60 秒", "1 分钟", "2 分钟", "1 小时"])


class ActionTests(unittest.TestCase):
    def test_buttons_for_each_situation(self):
        busy = {"check": False, "pause": True, "stop": True}
        ready = {"check": True, "pause": True, "stop": True}
        for name, args, expected in (
            ("没有运行", dict(state="stopped", running=False), {"once": True, "start": True}),
            ("出错停止", dict(state="error", running=False), {"once": True, "start": True}),
            ("单次检查", dict(state="running", running=True, once=True), {"stop": True}),
            ("处理中", dict(state="running", running=True), busy),
            ("等待回港", dict(state="sleeping", running=True), ready),
            ("受阻", dict(state="blocked", running=True), ready),
            ("等待时段", dict(state="waiting_window", running=True), busy),
            ("处理完就暂停", dict(state="running", running=True, pausing=True), {"resume": True, "stop": True}),
            ("已暂停", dict(state="paused", running=True), {"resume": True, "stop": True}),
            ("正在停止", dict(state="running", running=True, stopping=True),
             {"check": False, "pause": False, "stop": False}),
            ("等待时停止", dict(state="sleeping", running=True, stopping=True),
             {"check": False, "pause": False, "stop": False}),
            ("暂停中停止", dict(state="paused", running=True, stopping=True), {"resume": False, "stop": False}),
        ):
            with self.subTest(name):
                self.assertEqual(available_actions(**args), expected)


class FleetTests(unittest.TestCase):
    ROW = {"fleet": 6, "chapter": "第五章", "name": "航空援护", "enabled": True}

    def view(self, total=3600, row=None, **status):
        full = {"name": "航空援护", "chapter": "第五章", **status} if status else None
        return describe_fleet({**self.ROW, **(row or {})}, full, total, now=NOW)

    def test_running_counts_down_with_progress(self):
        view = self.view(state="running", remaining=9999, due_at=NOW + 900)
        self.assertEqual((view.mission, view.tag, view.time_text, view.note),
                         ("航空援护", "远征中", "00:15:00", "18:15 回港"))
        self.assertAlmostEqual(view.progress, 0.75)

    def test_running_without_known_duration_or_timer(self):
        self.assertIsNone(self.view(total=None, state="running", due_at=NOW + 900).progress)
        self.assertEqual(self.view(state="running", remaining=None, due_at=None).note, "没有识别到倒计时")

    def test_progress_stays_in_range_when_the_known_duration_is_too_short(self):
        self.assertEqual(self.view(total=600, state="running", due_at=NOW + 900).progress, 0.0)

    def test_other_states(self):
        for view in (self.view(state="running", due_at=NOW - 1), self.view(state="running", due_at=NOW), self.view(state="done")):
            self.assertEqual((view.tag, view.time_text, view.progress), ("已回港", "等待收取", 1.0))
        self.assertEqual(self.view(state="idle").tag, "空闲")
        self.assertEqual(self.view(state="unknown").tag, "未识别")
        for view in (self.view(), self.view(state=None)):  # 还没有结果；这一轮做到一半，还没轮到它
            self.assertEqual((view.tag, view.tone, view.note), ("尚未检查", "idle", "检查后显示"))
        self.assertEqual(self.view(row={"enabled": False}, state="done").tag, "未启用")
        self.assertEqual(self.view(row={"name": "", "enabled": False}).mission, "未设置任务")

    def test_fleet_that_cannot_leave_says_why(self):
        view = self.view(state="stuck", reason="没能出发，请检查大破、补给和舰队条件")
        self.assertEqual((view.tag, view.tone, view.time_text, view.note),
                         ("派不出去", "warn", "需要处理", "没能出发，请检查大破、补给和舰队条件"))
        view = self.view(state="uncollected", reason="「收获奖励」被系统对话框挡住了")
        self.assertEqual((view.tag, view.tone, view.time_text, view.note),
                         ("收不了", "warn", "需要处理", "「收获奖励」被系统对话框挡住了"))

    def test_trip_of_the_former_fleet_is_marked(self):
        view = self.view(state="running", due_at=NOW + 900, reason="这次还是第 6 舰队")
        self.assertEqual((view.tag, view.note), ("远征中", "18:15 回港，这次还是第 6 舰队"))

    def test_status_of_a_replaced_mission_is_not_shown(self):
        self.assertEqual(self.view(row={"name": "武装侦察"}, state="running", due_at=NOW + 900).tag, "尚未检查")
        status = {"name": "航空援护", "chapter": "第五章", "state": "running"}
        self.assertIs(current_status(self.ROW, status), status)
        for change in ({"name": "武装侦察"}, {"chapter": "第四章"}, {"enabled": False}):
            self.assertIsNone(current_status({**self.ROW, **change}, status))
        self.assertIsNone(current_status(self.ROW, None))

    def test_menu_bar_countdown_uses_the_earliest_fleet(self):
        def fleets(*seconds):
            return [{"state": "running", "due_at": NOW + value} for value in seconds]

        self.assertEqual(next_return_text(fleets(7200, 3500), now=NOW), "59分")
        self.assertEqual(next_return_text(fleets(3901), now=NOW), "1时06分")
        self.assertEqual([next_return_text(fleets(value, 500), now=NOW) for value in (-3, 0, 1)], ["回港", "回港", "1分"])
        self.assertEqual(next_return_text([{"state": "done", "due_at": None}, {"state": "running"}], now=NOW), "")


class DurationTests(unittest.TestCase):
    def test_measured_times_win_and_others_are_learned(self):
        durations = MissionDurations({"航空援护": 3600})
        durations.learn("航空援护", 9000)
        durations.learn("武装侦察", 1790)
        durations.learn("武装侦察", 600)
        for nothing in (None, 0):
            durations.learn("武装侦察", nothing)
            durations.learn("没见过", nothing)
        self.assertEqual((durations.get("航空援护"), durations.get("武装侦察"), durations.get("没见过")),
                         (3600, 1800, None))

    def test_learns_from_dispatch_log_lines(self):
        durations = MissionDurations({})
        durations.learn_from_log("✅ 已通过「继续远征」续派 特遣舰队巡航（第 5 舰队），07:59:58 后回港")
        durations.learn_from_log("下次检查：12-23 09:00:00")
        self.assertEqual(durations.get("特遣舰队巡航"), 8 * 3600)


class EarningTests(unittest.TestCase):
    def test_metrics(self):
        stats = day(4, 3, fuel=100, ammo=20, steel=3, bauxite=4)
        self.assertEqual({key: metric_value(stats, key) for key, _ in METRICS},
                         {"collects": 4, "total": 127, "fuel": 100, "ammo": 20, "steel": 3, "bauxite": 4})
        self.assertEqual((great_rate(stats), great_rate(day())), ("75%", "—"))

    def test_compact_numbers(self):
        self.assertEqual([compact_number(value) for value in (0, 950, 9999, 10000, 10940, 109_400)],
                         ["0", "950", "9,999", "1万", "1.1万", "10.9万"])

    def test_texts_use_the_names_on_screen(self):
        self.assertEqual(earning_texts(day(1200, 600, fuel=20000, ammo=5)),
                         {"收取次数": "1,200", "大成功率": "50%", "油": "2万", "弹": "5", "钢": "0", "铝": "0"})

    def test_exact_numbers_are_available_for_every_text(self):
        stats = day(1660, 462, fuel=76285, ammo=5)
        details = earning_details(stats)
        self.assertEqual(details, {"收取次数": "1,660 次", "大成功率": "大成功 462 次，共收取 1,660 次",
                                   "油": "76,285", "弹": "5", "钢": "0", "铝": "0"})
        self.assertEqual(list(details), list(earning_texts(stats)))
        self.assertEqual(earning_details({**stats, "active_days": 22})["收取次数"], "1,660 次，22 天有远征记录")

    def test_recent_bars_cover_missing_days_and_month_ends(self):
        bars = recent_bars({"2026-12-31": day(2, 1, fuel=300), "2027-01-02": day(1, 1, ammo=50)}, date(2027, 1, 2), 4)
        self.assertEqual([(bar.label, bar.value) for bar in bars],
                         [("12/30", 0), ("12/31", 300), ("1/1", 0), ("今天", 50)])
        self.assertEqual(bars[0].tooltip, "12 月 30 日：没有记录")
        self.assertIn("收取 2 次，合计 300", bars[1].tooltip)

    def test_csv_is_sorted_with_one_row_per_day(self):
        text = stats_csv({"2026-12-23": day(3, 2, fails=1, fuel=10, ammo=20, steel=30, bauxite=40), "2026-12-09": day(1)})
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["日期", "收取", "大成功", "成功", "失败", "油", "弹", "钢", "铝", "资源合计"])
        self.assertEqual(rows[1], ["2026-12-09", "1", "0", "1", "0", "0", "0", "0", "0", "0"])
        self.assertEqual(rows[2], ["2026-12-23", "3", "2", "0", "1", "10", "20", "30", "40", "100"])


class LogTests(unittest.TestCase):
    TEXT = """接着上一段的堆栈
2026-12-22 23:59:58 INFO 下次检查：12-23 00:20:00
2026-12-23 08:00:00 INFO ✅ 已通过「继续远征」续派 航空援护
2026-12-23 08:01:00 ERROR 界面操作出错
Traceback (most recent call last):
ValueError: 坏了
2026-12-23 08:02:00 WARNING 临时受阻（occluded）：窗口被遮挡
"""

    def test_parses_lines_and_joins_tracebacks(self):
        entries = parse_log_text(self.TEXT, 100)
        self.assertEqual([entry.level for entry in entries], ["INFO", "INFO", "ERROR", "WARNING"])
        self.assertEqual(entries[2].message, "界面操作出错\nTraceback (most recent call last):\nValueError: 坏了")
        self.assertEqual([entry.clock(date(2026, 12, 23)) for entry in entries[:2]], ["12-22 23:59:58", "08:00:00"])

    def test_keeps_only_the_latest_entries(self):
        self.assertEqual([entry.level for entry in parse_log_text(self.TEXT, 2)], ["ERROR", "WARNING"])
        self.assertEqual(parse_log_text("", 5), [])

    def test_filters_and_search(self):
        entries = parse_log_text(self.TEXT, 100)
        shown = {mode: [entry.message[:2] for entry in entries if entry.matches(mode)] for mode, _ in LOG_FILTERS}
        self.assertEqual(shown, {"all": ["下次", "✅ ", "界面", "临时"], "key": ["✅ ", "界面", "临时"],
                                 "alert": ["界面", "临时"]})
        self.assertEqual([entry.message[:2] for entry in entries if entry.matches("all", "OCCLUDED")], ["临时"])
        self.assertFalse(LogEntry(NOW, "INFO", "航空援护").matches("alert", "航空"))
        for message, key in (("游戏未运行，已尝试拉起游戏（com.example）", True), ("不在运行时段，约 12-24 08:00 开始", True),
                             ("推迟：你正在使用电脑（3s 前有操作），稍后再试。", False)):
            self.assertEqual(LogEntry(NOW, "INFO", message).matches("key"), key, message)


if __name__ == "__main__":
    unittest.main()
