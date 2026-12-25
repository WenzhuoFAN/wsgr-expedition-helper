import unittest
from copy import deepcopy
from datetime import datetime

from wsgr_bot.gui_model import (
    CHAPTERS, DEFAULT_END_TIME, DEFAULT_START_TIME, FLEETS, STATE_LABELS, TIME_OPTIONS,
    auto_window_spec, build_schedule, build_window_spec, config_from_form, describe_row, describe_window,
    fmt_clock, fmt_remaining, fmt_span, format_status_line, form_from_config, known_missions, mission_hint,
    split_window_spec, window_fields, window_pairs,
)
from wsgr_bot.parse import CHAPTER_EXPEDITIONS, EXPEDITION_REWARDS, EXPEDITION_SECONDS
from wsgr_bot.schedule import ScheduleError


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "bundle_id": "com.example.game",
            "expeditions": [
                {"fleet": 8, "chapter": "第二章", "name": "护航任务"},
                {"fleet": 6, "chapter": "第四章", "name": "联合登陆行动", "enabled": False},
            ],
            "schedule": {"mode": "windows", "windows": ["08:00-12:00", "22:00-02:00"]},
            "collect_delay_minutes": [2, 12.5],
            "ui": {"done_words": ["远征完成"]},
            "_base_dir": "/example/project",
        }
        self.form = form_from_config(self.cfg)

    def test_form_fills_missing_fleets_and_sorts_rows(self):
        self.assertEqual([row["fleet"] for row in self.form["rows"]], FLEETS)
        self.assertEqual(self.form["rows"][0], {
            "fleet": 5, "enabled": False, "chapter": CHAPTERS[0], "name": "",
        })
        self.assertFalse(self.form["rows"][1]["enabled"])
        self.assertTrue(self.form["rows"][3]["enabled"])

    def test_defaults_for_missing_schedule_and_delays(self):
        form = form_from_config({})
        self.assertEqual(form["mode"], "always")
        self.assertEqual(form["start_time"], DEFAULT_START_TIME)
        self.assertEqual(form["end_time"], DEFAULT_END_TIME)
        self.assertFalse(form["end_next_day"])
        self.assertEqual(form["extra_windows"], [])
        self.assertEqual((form["delay_min"], form["delay_max"]), (2.0, 12.0))
        self.assertFalse(form["menubar_countdown"])
        self.assertTrue(form["background_clicks"])  # 没写就是在后台点击
        self.assertFalse(form_from_config({"background_clicks": False})["background_clicks"])

    def test_config_form_round_trip(self):
        self.assertEqual(self.form["start_time"], "08:00")
        self.assertEqual(self.form["end_time"], "12:00")
        self.assertFalse(self.form["end_next_day"])
        self.assertEqual(self.form["extra_windows"], ["22:00-02:00"])
        new = config_from_form(self.form, self.cfg)
        self.assertEqual(new["expeditions"], self.form["rows"])
        self.assertEqual(new["schedule"], self.cfg["schedule"])
        self.assertEqual(new["collect_delay_minutes"], [2.0, 12.5])
        self.assertIsInstance(new["collect_delay_minutes"][0], float)
        self.assertEqual(form_from_config(new), self.form)
        self.assertEqual([(row["chapter"], row["name"]) for row in self.form["rows"]],
                         [(CHAPTERS[0], ""), ("第四章", "联合登陆行动"), (CHAPTERS[0], ""), ("第二章", "护航任务")])

    def test_parses_first_window_and_keeps_extra_windows(self):
        cfg = deepcopy(self.cfg)
        cfg["schedule"]["windows"] = ["08:00-12:00", "13:00-23:30"]
        form = form_from_config(cfg)
        self.assertEqual(
            (form["start_time"], form["end_time"], form["end_next_day"]),
            ("08:00", "12:00", False),
        )
        self.assertEqual(form["extra_windows"], ["13:00-23:30"])
        form.update(start_time="09:15", end_time="11:45", end_next_day=False)
        new = config_from_form(form, cfg)
        self.assertEqual(new["schedule"]["mode"], "windows")
        self.assertEqual(new["schedule"]["windows"], ["09:15-11:45", "13:00-23:30"])
        self.assertEqual(form_from_config(new), form)

    def test_preserves_unknown_keys_without_mutating_base(self):
        self.cfg["schedule"]["extra"] = {"source": "user"}
        self.cfg["expeditions"][0]["extra"] = ["keep"]
        original = deepcopy(self.cfg)
        new = config_from_form(self.form, self.cfg)
        self.assertNotIn("_base_dir", new)
        self.assertEqual(new["bundle_id"], original["bundle_id"])
        self.assertEqual(new["ui"], original["ui"])
        self.assertEqual(new["schedule"]["extra"], original["schedule"]["extra"])
        self.assertEqual(new["expeditions"][3]["extra"], original["expeditions"][0]["extra"])
        new["ui"]["done_words"].append("已完成")
        new["schedule"]["extra"]["source"] = "other"
        new["expeditions"][3]["extra"].clear()
        self.assertEqual(self.cfg, original)

    def test_strips_mission_names(self):
        self.form["rows"][3]["name"] = "  护航任务 \t"
        new = config_from_form(self.form, self.cfg)
        self.assertEqual(new["expeditions"][3]["name"], "护航任务")
        self.assertEqual(self.form["rows"][3]["name"], "  护航任务 \t")

    def test_requires_an_enabled_fleet(self):
        self.form["rows"][3]["enabled"] = False
        with self.assertRaisesRegex(ValueError, "至少启用"):
            config_from_form(self.form, self.cfg)

    def test_requires_name_for_enabled_fleet(self):
        self.form["rows"][3]["name"] = " \t"
        with self.assertRaisesRegex(ValueError, "第8舰队缺少任务名"):
            config_from_form(self.form, self.cfg)

    def test_rejects_invalid_time_fields_in_windows_mode(self):
        original = deepcopy(self.cfg)
        for start, end, next_day in (
            ("", "23:30", False),
            ("08:00", "", False),
            ("25:00", "23:30", False),
            ("08:00", "08:60", False),
            ("08:00", "08:00", False),
            ("22:00", "02:00", False),
            ("08:00", "24:00", True),
            ("08:00", "10:00", True),
            ("无效", "23:30", False),
        ):
            with self.subTest(start=start, end=end, next_day=next_day):
                self.form.update(start_time=start, end_time=end, end_next_day=next_day)
                with self.assertRaises(ValueError) as context:
                    config_from_form(self.form, self.cfg)
                self.assertIs(type(context.exception), ValueError)
        self.assertEqual(self.cfg, original)

    def test_rejects_invalid_extra_windows_in_windows_mode(self):
        self.form["extra_windows"] = ["08:00-08:00"]
        with self.assertRaisesRegex(ValueError, "运行时段") as context:
            config_from_form(self.form, self.cfg)
        self.assertIs(type(context.exception), ValueError)
        self.assertIsInstance(context.exception.__cause__, ScheduleError)

    def test_valid_time_form_updates_first_window_in_always_mode(self):
        self.form.update(mode="always", start_time="09:00", end_time="18:00", end_next_day=False)
        new = config_from_form(self.form, self.cfg)
        self.assertEqual(new["schedule"]["mode"], "always")
        self.assertEqual(new["schedule"]["windows"], ["09:00-18:00", "22:00-02:00"])
        self.assertTrue(build_schedule(new).always)

    def test_invalid_time_form_keeps_base_windows_in_always_mode(self):
        original = deepcopy(self.cfg)
        for start, end, next_day in (
            ("25:00", "10:00", False),
            ("08:00", "08:00", False),
            ("", "", False),
            ("次日 24:00", "02:00", True),
        ):
            with self.subTest(start=start, end=end, next_day=next_day):
                self.form.update(mode="always", start_time=start, end_time=end, end_next_day=next_day)
                new = config_from_form(self.form, self.cfg)
                self.assertEqual(new["schedule"]["windows"], self.cfg["schedule"]["windows"])
                self.assertTrue(build_schedule(new).always)
        self.assertEqual(self.cfg, original)

    def test_builds_schedule_with_overnight_window(self):
        schedule = build_schedule(self.cfg)
        self.assertFalse(schedule.always)
        self.assertTrue(schedule.is_active(datetime(2026, 1, 16, 1, 30)))
        self.assertFalse(schedule.is_active(datetime(2026, 1, 16, 2, 0)))

    def test_rejects_invalid_delay_bounds_or_values(self):
        for lower, upper in ((-1, 5), (5, 4), ("", 4), ("NaN", 4), (0, "inf")):
            with self.subTest(lower=lower, upper=upper):
                self.form.update(delay_min=lower, delay_max=upper)
                with self.assertRaisesRegex(ValueError, "延迟收取"):
                    config_from_form(self.form, self.cfg)

    def test_accepts_equal_zero_delays(self):
        self.form.update(delay_min="0", delay_max="0")
        new = config_from_form(self.form, self.cfg)
        self.assertEqual(new["collect_delay_minutes"], [0.0, 0.0])

    def test_automation_fields_defaults(self):
        form = form_from_config({})
        self.assertFalse(form["auto_start_on_launch"])
        self.assertFalse(form["auto_relaunch_game"])
        self.assertTrue(form["minimize_to_menubar"])
        self.assertTrue(form["macos_notify"])
        self.assertEqual(form["webhook_url"], "")

    def test_automation_fields_backfill_from_config(self):
        cfg = deepcopy(self.cfg)
        cfg.update(
            auto_start_on_launch=True,
            auto_relaunch_game=True,
            minimize_to_menubar=False,
            notifications={
                "macos_enabled": False,
                "webhook_url": "https://api.day.app/key",
                "cooldown_sec": 600,
            },
        )
        form = form_from_config(cfg)
        self.assertTrue(form["auto_start_on_launch"])
        self.assertTrue(form["auto_relaunch_game"])
        self.assertFalse(form["minimize_to_menubar"])
        self.assertFalse(form["macos_notify"])
        self.assertEqual(form["webhook_url"], "https://api.day.app/key")

    def test_automation_fields_handle_non_dict_notifications_and_empty_url(self):
        for broken in ("bad", ["x"], 123, None):
            with self.subTest(notifications=broken):
                form = form_from_config({"notifications": broken})
                self.assertTrue(form["macos_notify"])
                self.assertEqual(form["webhook_url"], "")
        form = form_from_config({"notifications": {"webhook_url": None}})
        self.assertEqual(form["webhook_url"], "")

    def test_automation_fields_save_and_preserve_unknown_notification_keys(self):
        cfg = deepcopy(self.cfg)
        cfg["notifications"] = {"cooldown_sec": 900, "extra": {"keep": True}}
        original = deepcopy(cfg)
        form = form_from_config(cfg)
        form.update(
            auto_start_on_launch=True,
            auto_relaunch_game=True,
            minimize_to_menubar=False,
            macos_notify=False,
            webhook_url="  https://api.day.app/key  ",
        )
        new = config_from_form(form, cfg)
        self.assertTrue(new["auto_start_on_launch"])
        self.assertTrue(new["auto_relaunch_game"])
        self.assertFalse(new["minimize_to_menubar"])
        self.assertEqual(new["notifications"], {
            "cooldown_sec": 900,
            "extra": {"keep": True},
            "macos_enabled": False,
            "webhook_url": "https://api.day.app/key",
        })
        self.assertEqual(cfg, original)
        self.assertEqual(form_from_config(new), {
            **form,
            "webhook_url": "https://api.day.app/key",
        })

    def test_automation_fields_create_notifications_dict_when_missing_or_invalid(self):
        form = dict(self.form)
        form.update(macos_notify=False, webhook_url="https://example.com/hook")
        new = config_from_form(form, {**deepcopy(self.cfg), "notifications": "bad"})
        self.assertEqual(new["notifications"], {
            "macos_enabled": False,
            "webhook_url": "https://example.com/hook",
        })
        form["macos_notify"] = True
        form["webhook_url"] = ""
        new = config_from_form(form, deepcopy(self.cfg))
        self.assertEqual(new["notifications"], {
            "macos_enabled": True,
            "webhook_url": "",
        })

    def test_rejects_invalid_webhook_url(self):
        original = deepcopy(self.cfg)
        for bad_url in ("ftp://example.com/hook", "not a url", "https://", "javascript:alert(1)"):
            with self.subTest(url=bad_url):
                form = dict(self.form)
                form["webhook_url"] = bad_url
                with self.assertRaises(ValueError) as context:
                    config_from_form(form, self.cfg)
                self.assertIs(type(context.exception), ValueError)
                self.assertRegex(str(context.exception), r"^Webhook 地址无效：.+")
        self.assertEqual(self.cfg, original)

    def test_idle_retention_and_countdown_round_trip(self):
        form = {**self.form, "idle_seconds": "90", "retention_hours": "36.5", "menubar_countdown": True}
        cfg = config_from_form(form, self.cfg)
        self.assertEqual((cfg["require_user_idle_seconds"], cfg["retention_hours"], cfg["menubar_countdown"]),
                         (90, 36.5, True))
        self.assertIsInstance(cfg["require_user_idle_seconds"], int)
        again = form_from_config(cfg)
        self.assertEqual((again["idle_seconds"], again["retention_hours"], again["menubar_countdown"]),
                         (90.0, 36.5, True))

    def test_default_idle_and_retention_are_not_written_into_a_config_without_them(self):
        cfg = config_from_form(self.form, self.cfg)
        self.assertNotIn("require_user_idle_seconds", cfg)
        self.assertNotIn("retention_hours", cfg)
        kept = config_from_form(self.form, {**self.cfg, "retention_hours": 72})
        self.assertEqual(kept["retention_hours"], self.form["retention_hours"])

    def test_rejects_invalid_idle_and_retention(self):
        for field, values in (("idle_seconds", ("", "abc", "-1", "nan", "inf", None)),
                              ("retention_hours", ("", "abc", "0", "-3", "nan"))):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    config_from_form({**self.form, field: value}, self.cfg)
        self.assertEqual(config_from_form({**self.form, "idle_seconds": "0"}, self.cfg)["require_user_idle_seconds"], 0)

    def test_mistakes_made_by_hand_name_the_setting(self):
        good = {"expeditions": [{"fleet": 8, "chapter": "第二章", "name": "护航任务"}]}
        for change, text in (
            ({"schedule": {"mode": "window"}}, "schedule.mode 应为 always 或 windows，现在是 window"),
            ({"schedule": {"mode": None}}, "schedule.mode"),
            ({"expeditions": [{"chapter": "第二章"}]}, "expeditions 的每一项都要写明 fleet"),
            ({"expeditions": ["护航任务"]}, "expeditions"), ({"expeditions": 5}, "expeditions"),
            ({"expeditions": None}, "expeditions"), ({"expeditions": [{"fleet": "五"}]}, "expeditions"),
            ({"collect_delay_minutes": 5}, "collect_delay_minutes 应为两个数字"),
            ({"collect_delay_minutes": [1]}, "collect_delay_minutes"),
            ({"collect_delay_minutes": ["一", 2]}, "collect_delay_minutes"),
            ({"collect_delay_minutes": None}, "collect_delay_minutes"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, text):
                form_from_config({**good, **change})
        for cfg in ([], None, "文字"):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(ValueError, "花括号"):
                form_from_config(cfg)

    def test_harmless_gaps_in_a_hand_edited_config_are_filled(self):
        form = form_from_config({
            "expeditions": [{"fleet": 8, "chapter": None, "name": None, "enabled": 0}, {"fleet": "5", "name": 12}],
            "schedule": None, "require_user_idle_seconds": "60秒", "notifications": None,
        })
        rows = {row["fleet"]: row for row in form["rows"]}
        self.assertEqual((rows[8]["chapter"], rows[8]["name"], rows[8]["enabled"]), ("第一章", "", False))
        self.assertEqual((rows[5]["name"], rows[5]["enabled"], rows[6]["enabled"]), ("12", True, False))
        self.assertEqual((form["mode"], form["idle_seconds"], form["start_time"]), ("always", 60, "08:00"))
        self.assertEqual(form_from_config({"require_user_idle_seconds": None})["idle_seconds"], 60)

    def test_unreadable_retention_in_config_falls_back_to_the_default(self):
        self.assertEqual(form_from_config({"retention_hours": "很久"})["retention_hours"],
                         form_from_config({})["retention_hours"])

    def test_form_without_automation_fields_keeps_base_values(self):
        cfg = deepcopy(self.cfg)
        cfg.update(
            auto_start_on_launch=True,
            auto_relaunch_game=True,
            minimize_to_menubar=False,
            notifications={"macos_enabled": False, "webhook_url": "https://example.com/hook"},
        )
        partial_form = {
            key: value for key, value in self.form.items()
            if key not in {
                "auto_start_on_launch", "auto_relaunch_game", "minimize_to_menubar",
                "macos_notify", "webhook_url",
            }
        }
        new = config_from_form(partial_form, cfg)
        self.assertTrue(new["auto_start_on_launch"])
        self.assertTrue(new["auto_relaunch_game"])
        self.assertFalse(new["minimize_to_menubar"])
        self.assertEqual(new["notifications"], cfg["notifications"])


class WindowSpecTests(unittest.TestCase):
    def test_time_options_are_half_hour_steps(self):
        expected = [f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in (0, 30)]
        self.assertEqual(len(TIME_OPTIONS), 48)
        self.assertEqual(TIME_OPTIONS, expected)
        self.assertEqual(TIME_OPTIONS[0], "00:00")
        self.assertEqual(TIME_OPTIONS[-1], "23:30")
        self.assertTrue(all(a < b for a, b in zip(TIME_OPTIONS, TIME_OPTIONS[1:])))
        self.assertIn(DEFAULT_START_TIME, TIME_OPTIONS)
        self.assertIn(DEFAULT_END_TIME, TIME_OPTIONS)

    def test_builds_same_day_windows(self):
        cases = (
            ("08:00", "23:30", False, "08:00-23:30"),
            ("07:05", "22:15", False, "07:05-22:15"),
            ("8:05", "22:15", False, "08:05-22:15"),
            ("8:05", "9:30", False, "08:05-09:30"),
            (" 22：15 ", " 23：45 ", False, "22:15-23:45"),
            (" 7：05 ", " 22：15 ", False, "07:05-22:15"),
        )
        for start, end, next_day, expected in cases:
            with self.subTest(start=start, end=end, next_day=next_day):
                self.assertEqual(build_window_spec(start, end, next_day), expected)

    def test_builds_overnight_windows(self):
        cases = (
            ("22:00", "02:00", True, "22:00-02:00"),
            ("22:00", "次日 02:00", False, "22:00-02:00"),
            ("22:00", "次日02:00", False, "22:00-02:00"),
            ("22:00", "明天 01:30", False, "22:00-01:30"),
            ("22：00", "次日 02：00", False, "22:00-02:00"),
            ("22:05", "次日 02:15", True, "22:05-02:15"),
        )
        for start, end, next_day, expected in cases:
            with self.subTest(start=start, end=end, next_day=next_day):
                self.assertEqual(build_window_spec(start, end, next_day), expected)

    def test_builds_windows_until_midnight(self):
        cases = (
            ("08:00", "00:00", True, "08:00-24:00"),
            ("00:00", "00:00", True, "00:00-24:00"),
            ("00:00", "24:00", False, "00:00-24:00"),
            ("08:00", "次日 00:00", False, "08:00-24:00"),
            ("08:00", "次日00:00", False, "08:00-24:00"),
            ("22:00", "明天 00:00", True, "22:00-24:00"),
        )
        for start, end, next_day, expected in cases:
            with self.subTest(start=start, end=end, next_day=next_day):
                self.assertEqual(build_window_spec(start, end, next_day), expected)

    def test_form_backfills_window_fields(self):
        cases = (
            ("08:00-24:00", ("08:00", "00:00", True)),
            ("00:00-24:00", ("00:00", "00:00", True)),
            ("22:00-02:00", ("22:00", "02:00", True)),
            ("08:00-23:30", ("08:00", "23:30", False)),
        )
        for spec, expected in cases:
            with self.subTest(spec=spec):
                cfg = {"schedule": {"mode": "windows", "windows": [spec]}}
                form = form_from_config(cfg)
                self.assertEqual(
                    (form["start_time"], form["end_time"], form["end_next_day"]),
                    expected,
                )
                self.assertEqual(form["extra_windows"], [])

    def test_rejects_next_day_midnight(self):
        for start, end, next_day in (
            ("08:00", "24:00", True),
            ("08:00", "次日 24:00", False),
            ("08:00", "次日24:00", False),
            ("08:00", "明天 24:00", False),
            ("00:00", "24:00", True),
        ):
            with self.subTest(start=start, end=end, next_day=next_day):
                with self.assertRaises(ValueError):
                    build_window_spec(start, end, next_day)

    def test_rejects_same_day_end_not_after_start(self):
        for start, end in (
            ("22:00", "02:00"),
            ("08:00", "08:00"),
            ("12:00", "08:00"),
            ("08:00", "00:00"),
        ):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    build_window_spec(start, end, False)

    def test_rejects_next_day_end_not_before_start(self):
        for start, end in (
            ("08:00", "10:00"),
            ("08:00", "08:00"),
            ("22:00", "23:00"),
            ("00:00", "00:30"),
        ):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    build_window_spec(start, end, True)

    def test_rejects_malformed_times(self):
        cases = (
            ("", "08:00", False),
            ("08:00", "", False),
            ("   ", "08:00", False),
            ("08:00", "   ", False),
            ("25:00", "10:00", False),
            ("08:00", "25:00", False),
            ("08:00", "08:60", False),
            ("08:60", "10:00", False),
            ("24:00", "08:00", False),
            ("8:5", "10:00", False),
            ("08:00", "8:5", False),
            ("无效", "10:00", False),
            ("08:00", "无效", False),
        )
        for start, end, next_day in cases:
            with self.subTest(start=start, end=end, next_day=next_day):
                with self.assertRaises(ValueError):
                    build_window_spec(start, end, next_day)

    def test_split_window_spec_handles_midnight_fullwidth_and_invalid(self):
        self.assertEqual(split_window_spec("08:00-24:00"), ("08:00", "00:00", True))
        self.assertEqual(split_window_spec(" 22：00 - 02:00 "), ("22:00", "02:00", True))
        self.assertEqual(split_window_spec("8:05-23:30"), ("08:05", "23:30", False))
        self.assertEqual(split_window_spec("09:00-08:00"), ("09:00", "08:00", True))
        self.assertIsNone(split_window_spec("08:00-08:00"))
        self.assertIsNone(split_window_spec("09:00-25:00"))
        self.assertIsNone(split_window_spec("无效"))
        self.assertIsNone(split_window_spec(None))
        self.assertIsNone(split_window_spec(123))


class WindowRowTests(unittest.TestCase):
    """界面里每段时间一行，只填开始和结束，跨夜自动判断。"""

    def test_end_before_start_means_next_day(self):
        self.assertEqual(auto_window_spec("08:00", "23:30"), "08:00-23:30")
        self.assertEqual(auto_window_spec("22:00", "02:00"), "22:00-02:00")
        self.assertEqual(auto_window_spec(" 8:00 ", "24:00"), "08:00-24:00")
        self.assertEqual(auto_window_spec("18：00", "00:00"), auto_window_spec("18:00", "24:00"))

    def test_same_or_malformed_times_are_rejected(self):
        for pair in (("08:00", "08:00"), ("", "09:00"), ("08:00", ""), ("8点", "9点"), ("24:00", "08:00"), ("08:60", "09:00")):
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                auto_window_spec(*pair)
        for pair, reason in ((("08:00", "8:00"), "不能相同"), (("", ""), "请填写开始时间")):
            with self.assertRaisesRegex(ValueError, reason):
                auto_window_spec(*pair)
        self.assertEqual(auto_window_spec("00:00", "00:00"), "00:00-24:00")  # 全天

    def test_describes_length_and_next_day(self):
        for spec, text in (("06:00-10:00", "共 4 小时"), ("13:00-23:30", "共 10 小时 30 分钟"),
                           ("22:00-02:00", "到次日 02:00，共 4 小时"), ("00:00-24:00", "到当天午夜，共 24 小时"),
                           ("乱写", "")):
            with self.subTest(spec=spec):
                self.assertEqual(describe_window(spec), text)

    def test_formats_spans(self):
        self.assertEqual([fmt_span(value) for value in (0, 45, 60, 61, 600)],
                         ["0 分钟", "45 分钟", "1 小时", "1 小时 1 分钟", "10 小时"])

    def test_pairs_and_fields_round_trip_through_the_config(self):
        windows = ["06:00-10:00", "13:00-23:30", "23:45-00:30", "18:00-24:00"]
        cfg = {"expeditions": [{"fleet": 8, "chapter": "第二章", "name": "护航任务"}],
               "schedule": {"mode": "windows", "windows": windows}}
        form = form_from_config(cfg)
        pairs = window_pairs(form)
        self.assertEqual(len(pairs), 4)
        self.assertEqual(pairs[0], ("06:00", "10:00"))
        saved = config_from_form({**form, **window_fields(pairs, required=True)}, cfg)
        self.assertEqual(saved["schedule"]["windows"], windows)

    def test_unreadable_windows_stay_visible_and_are_never_dropped(self):
        windows = ["13:00–18:00", "08:00-12:00", 5, "20:00-20:00"]  # 第一段用了长横线
        for mode in ("always", "windows"):
            cfg = {"expeditions": [{"fleet": 8, "chapter": "第二章", "name": "护航任务"}],
                   "schedule": {"mode": mode, "windows": windows}}
            form = form_from_config(cfg)
            pairs = window_pairs(form)
            self.assertEqual(pairs, [("13:00–18:00", ""), ("08:00", "12:00"), ("5", ""), ("20:00-20:00", "")])
            fields = {**form, **window_fields(pairs, required=False)}
            if mode == "always":
                self.assertEqual(config_from_form(fields, cfg)["schedule"]["windows"], windows)
            else:
                with self.assertRaisesRegex(ValueError, "请填写结束时间"):
                    config_from_form(fields, cfg)

    def test_first_window_can_be_overnight(self):
        fields = window_fields([("22:00", "02:00"), ("08:00", "09:00")], required=True)
        self.assertEqual(fields, {"start_time": "22:00", "end_time": "02:00", "end_next_day": True,
                                  "extra_windows": ["08:00-09:00"]})

    def test_invalid_rows_only_matter_when_running_by_window(self):
        for pairs in ([], [("08:00", "abc")], [("08:00", "09:00"), ("10:00", "10:00")]):
            with self.subTest(pairs=pairs):
                self.assertEqual(window_fields(pairs, required=False), {})
                with self.assertRaises(ValueError):
                    window_fields(pairs, required=True)


class MissionTests(unittest.TestCase):
    def test_known_missions_have_rewards_and_unique_names(self):
        names = [name for missions in CHAPTER_EXPEDITIONS.values() for name in missions]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(set(names) <= set(EXPEDITION_REWARDS))
        self.assertTrue(set(EXPEDITION_SECONDS) <= set(names))
        self.assertTrue(set(CHAPTER_EXPEDITIONS) <= set(CHAPTERS))
        self.assertEqual(known_missions("第一章"), [])

    def test_hints(self):
        self.assertEqual(mission_hint("第二章", ""), ("请选择或输入任务名", True))
        self.assertEqual(mission_hint("第五章", "护航任务"), ("这个任务在第二章", True))
        self.assertEqual(mission_hint("第二章", "没有这个"), ("第二章没有这个任务，请核对", True))
        self.assertEqual(mission_hint("第三章", "没收录的任务"), ("收益以结算画面为准", False))
        self.assertEqual(mission_hint("第五章", "航空援护"), ("油 60  弹 80", False))
        self.assertEqual(mission_hint("第五章", " 航空援护 "), ("油 60  弹 80", False))

    def test_part_of_a_name_is_fine_when_only_one_mission_matches(self):
        """识别时只要这一章恰好有一个任务包含这段文字就认得出，提示要和它一致。"""
        self.assertEqual(mission_hint("第二章", "护航"), ("会按「护航任务」识别", False))
        for chapter, missions in CHAPTER_EXPEDITIONS.items():
            for text in {mission[start:start + 2] for mission in missions for start in range(len(mission) - 1)}:
                matches = [mission for mission in missions if text in mission]
                with self.subTest(chapter=chapter, text=text):
                    expected = (f"会按「{matches[0]}」识别", False) if len(matches) == 1 else \
                        (f"{chapter}没有这个任务，请核对", True)
                    self.assertEqual(mission_hint(chapter, text), expected)


class StatusTextTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 16, 19, 21, 15).timestamp()
        self.due = datetime(2026, 1, 16, 20, 45).timestamp()

    def test_formats_remaining_and_unknown(self):
        self.assertEqual(fmt_remaining(5025.9), "01:23:45")
        self.assertEqual(fmt_remaining(25 * 3600), "25:00:00")
        self.assertEqual(fmt_remaining(-10), "00:00:00")
        self.assertEqual(fmt_remaining(None), "—")

    def test_formats_local_clock_with_date_only_when_needed(self):
        tomorrow = datetime(2026, 1, 17, 20, 45).timestamp()
        later = datetime(2026, 1, 19, 20, 45).timestamp()
        self.assertEqual(fmt_clock(self.due, now=self.now), "20:45")
        self.assertEqual(fmt_clock(self.due, now=self.now, seconds=True), "20:45:00")
        self.assertEqual(fmt_clock(tomorrow, now=self.now), "明天 20:45")
        self.assertEqual(fmt_clock(later, now=self.now), "01-19 20:45")
        self.assertEqual(fmt_clock(None, now=self.now), "—")

    def test_running_status_uses_due_at_instead_of_stale_remaining(self):
        status = {"state": "running", "due_at": self.due, "remaining": 5}
        self.assertEqual(describe_row(status, self.now), "远征中，剩 01:23:45（约 20:45 回港）")
        self.assertEqual(describe_row(status, self.due + 25), "已回港，等待收取")

    def test_running_status_falls_back_to_remaining(self):
        self.assertEqual(describe_row({"state": "running", "remaining": 75}, self.now), "远征中，剩 00:01:15")
        self.assertEqual(describe_row({"state": "running"}, self.now), "远征中，剩 —")

    def test_static_fleet_statuses(self):
        self.assertEqual(describe_row({"state": "idle"}, self.now), "空闲，等待派遣")
        self.assertEqual(describe_row({"state": "done"}, self.now), "已回港，等待收取")
        self.assertEqual(describe_row({"state": "unknown"}, self.now), "未识别")
        self.assertEqual(describe_row({"state": "stuck"}, self.now), "派不出去，需要处理")
        self.assertEqual(describe_row({"state": "uncollected"}, self.now), "收不了，需要处理")
        self.assertEqual(describe_row({"state": None}, self.now), "尚未检查")

    def test_state_labels_include_blocked(self):
        self.assertEqual(STATE_LABELS["blocked"], "等待恢复")
        self.assertEqual(STATE_LABELS["running"], "运行中")

    def test_format_status_line_basic_and_blocked(self):
        self.assertEqual(format_status_line("running", now=self.now), "运行中")
        self.assertEqual(
            format_status_line("blocked", "窗口被遮挡", now=self.now),
            "等待恢复　窗口被遮挡",
        )
        self.assertEqual(format_status_line("blocked", "等待恢复", now=self.now), "等待恢复")
        self.assertEqual(format_status_line("unknown", "", now=self.now), "unknown")

    def test_dry_run_is_named(self):
        self.assertEqual(format_status_line("sleeping", "等待舰队回港", now=self.now, dry_run=True),
                         "等待中（演练模式）　等待舰队回港")
        self.assertEqual(format_status_line("paused", "已暂停", now=self.now, dry_run=True), "已暂停（演练模式）")

    def test_paused_line_names_the_resume_time(self):
        self.assertEqual(format_status_line("paused", now=self.now), "已暂停")
        self.assertIn("自动恢复", format_status_line("paused", next_check=self.now + 600, now=self.now))
        self.assertNotIn("下次检查", format_status_line("paused", next_check=self.now + 600, now=self.now))

    def test_format_status_line_with_next_check(self):
        self.assertEqual(
            format_status_line("sleeping", "等待中", self.due, now=self.now),
            "等待中　下次检查 20:45:00（还有 84 分钟）",
        )
        soon = self.now + 30
        self.assertEqual(
            format_status_line("blocked", "临时受阻", soon, now=self.now),
            "等待恢复　临时受阻　下次检查 19:21:45（还有 30 秒）",
        )
        past = self.now - 5
        self.assertEqual(
            format_status_line("running", next_check=past, now=self.now),
            "运行中　下次检查 19:21:10（还有 0 秒）",
        )
        exact_minute = self.now + 60
        self.assertEqual(
            format_status_line("sleeping", next_check=exact_minute, now=self.now),
            "等待中　下次检查 19:22:15（还有 1 分钟）",
        )


if __name__ == "__main__":
    unittest.main()
