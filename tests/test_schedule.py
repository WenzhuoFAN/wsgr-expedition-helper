"""运行时段调度的离线单元测试，全部使用固定时间，不读取系统时钟。"""
import re
import unittest
from datetime import datetime, time, timedelta, timezone

from wsgr_bot.schedule import Schedule, ScheduleError, parse_windows

CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")


class ParseWindowsTests(unittest.TestCase):
    def test_parse_valid_specs_normalizes_single_digit_hours(self):
        self.assertEqual(
            parse_windows(["8:00-9:30", "08:00-23:30", "7:05-18:00"]),
            [
                (time(8, 0), time(9, 30)),
                (time(8, 0), time(23, 30)),
                (time(7, 5), time(18, 0)),
            ],
        )

    def test_parse_accepts_optional_spaces_around_dash_and_outer_spaces(self):
        self.assertEqual(
            parse_windows(["  08:00 - 12:00  ", "13:00- 23:30", "08:00 -12:00"]),
            [
                (time(8, 0), time(12, 0)),
                (time(13, 0), time(23, 30)),
                (time(8, 0), time(12, 0)),
            ],
        )

    def test_parse_cross_midnight_window(self):
        self.assertEqual(parse_windows(["22:00-02:00"]), [(time(22, 0), time(2, 0))])

    def test_parse_24_00_end_and_whole_day(self):
        self.assertEqual(parse_windows(["22:00-24:00"]), [(time(22, 0), time(0, 0))])
        self.assertEqual(parse_windows(["00:00-24:00"]), [(time(0, 0), time(0, 0))])
        self.assertEqual(parse_windows(["0:00-24:00"]), [(time(0, 0), time(0, 0))])

    def test_parse_midnight_end_is_end_of_day(self):
        self.assertEqual(parse_windows(["22:00-00:00"]), [(time(22, 0), time(0, 0))])

    def test_parse_empty_list_returns_empty(self):
        self.assertEqual(parse_windows([]), [])

    def test_parse_rejects_equal_start_and_end(self):
        for spec in ["08:00-08:00", "8:00-08:00", "00:00-00:00", "23:59-23:59"]:
            with self.subTest(spec=spec):
                with self.assertRaises(ScheduleError) as ctx:
                    parse_windows([spec])
                self.assertIn(spec, str(ctx.exception))
                self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_parse_rejects_invalid_hours_and_minutes(self):
        bad_specs = [
            "25:00-26:00",
            "08:00-25:00",
            "08:60-09:00",
            "08:00-09:60",
            "08:0-09:00",
            "8-9",
            "08:00:00-09:00",
            "abc-def",
            "-08:00",
            "08:00-",
        ]
        for spec in bad_specs:
            with self.subTest(spec=spec):
                with self.assertRaises(ScheduleError) as ctx:
                    parse_windows([spec])
                self.assertIn(spec, str(ctx.exception))
                self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_parse_rejects_24_00_as_start_or_with_minutes(self):
        for spec in ["24:00-02:00", "24:00-24:00", "08:00-24:01", "08:00-24:30"]:
            with self.subTest(spec=spec):
                with self.assertRaises(ScheduleError) as ctx:
                    parse_windows([spec])
                self.assertIn(spec, str(ctx.exception))
                self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_parse_rejects_empty_and_malformed_structure(self):
        bad_specs = ["", "   ", "08:00", "08:00-09:00-10:00", "08:00--09:00", "  08:00  "]
        for spec in bad_specs:
            with self.subTest(spec=spec):
                with self.assertRaises(ScheduleError) as ctx:
                    parse_windows([spec])
                self.assertRegex(str(ctx.exception), CHINESE_RE)
        with self.assertRaises(ScheduleError):
            parse_windows([""])

    def test_parse_rejects_non_string_entries_with_chinese_message(self):
        with self.assertRaises(ScheduleError) as ctx:
            parse_windows([123])
        self.assertRegex(str(ctx.exception), CHINESE_RE)
        self.assertIn("123", str(ctx.exception))


class AlwaysModeTests(unittest.TestCase):
    def test_none_and_empty_list_mean_always(self):
        for schedule in [Schedule(None), Schedule([]), Schedule.from_config({})]:
            with self.subTest(schedule=schedule):
                self.assertTrue(schedule.always)
                now = datetime(2024, 1, 15, 3, 0)
                self.assertTrue(schedule.is_active(now))
                self.assertEqual(schedule.seconds_until_inactive(now), None)
                self.assertIsNone(schedule.next_start(now))
                self.assertEqual(schedule.describe(), "永久运行")

    def test_from_config_always_mode(self):
        schedule = Schedule.from_config({"mode": "always"})
        self.assertTrue(schedule.always)
        self.assertTrue(schedule.is_active(datetime(2024, 6, 1, 12, 0)))
        self.assertEqual(schedule.describe(), "永久运行")

    def test_from_config_missing_mode_defaults_to_always(self):
        schedule = Schedule.from_config({"windows": ["08:00-12:00"]})
        self.assertTrue(schedule.always)
        # 即使配置里带了 windows，缺少 mode 时也按 always 处理。
        self.assertTrue(schedule.is_active(datetime(2024, 6, 1, 20, 0)))


class IsActiveTests(unittest.TestCase):
    def test_start_inclusive_end_exclusive(self):
        schedule = Schedule(parse_windows(["08:00-12:00"]))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 7, 59, 59)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 8, 0, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 11, 59, 59)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 12, 0, 0)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 20, 0, 0)))

    def test_cross_midnight_window_active_before_and_after_midnight(self):
        schedule = Schedule(parse_windows(["22:00-02:00"]))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 21, 59, 59)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 22, 0, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 23, 0, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 16, 0, 0, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 16, 1, 59, 59)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 16, 2, 0, 0)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 16, 12, 0, 0)))

    def test_window_ending_at_24_00(self):
        schedule = Schedule(parse_windows(["20:00-24:00"]))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 19, 59, 59)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 20, 0, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 23, 59, 59)))

    def test_whole_day_window_is_active_at_any_time(self):
        schedule = Schedule(parse_windows(["00:00-24:00"]))
        self.assertFalse(schedule.always)
        for moment in [
            datetime(2024, 1, 15, 0, 0, 0),
            datetime(2024, 1, 15, 3, 30, 0),
            datetime(2024, 1, 15, 12, 0, 0),
            datetime(2024, 1, 15, 23, 59, 59),
        ]:
            with self.subTest(moment=moment):
                self.assertTrue(schedule.is_active(moment))

    def test_multiple_windows_are_union(self):
        schedule = Schedule(parse_windows(["08:00-12:00", "13:00-17:30"]))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 8, 30)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 12, 30)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 13, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 17, 29, 59)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 17, 30)))


class NextStartTests(unittest.TestCase):
    def test_next_start_returns_now_when_active(self):
        schedule = Schedule(parse_windows(["08:00-12:00"]))
        now = datetime(2024, 1, 15, 10, 0)
        self.assertEqual(schedule.next_start(now), now)

    def test_next_start_later_today(self):
        schedule = Schedule(parse_windows(["08:00-12:00", "13:00-23:30"]))
        self.assertEqual(
            schedule.next_start(datetime(2024, 1, 15, 12, 30)),
            datetime(2024, 1, 15, 13, 0),
        )
        self.assertEqual(
            schedule.next_start(datetime(2024, 1, 15, 6, 0)),
            datetime(2024, 1, 15, 8, 0),
        )

    def test_next_start_tomorrow_after_last_window(self):
        schedule = Schedule(parse_windows(["08:00-12:00", "13:00-23:30"]))
        self.assertEqual(
            schedule.next_start(datetime(2024, 1, 15, 23, 30)),
            datetime(2024, 1, 16, 8, 0),
        )
        self.assertEqual(
            schedule.next_start(datetime(2024, 1, 15, 23, 59)),
            datetime(2024, 1, 16, 8, 0),
        )

    def test_next_start_with_cross_midnight_window(self):
        schedule = Schedule(parse_windows(["22:00-02:00"]))
        self.assertEqual(
            schedule.next_start(datetime(2024, 1, 15, 3, 0)),
            datetime(2024, 1, 15, 22, 0),
        )
        self.assertEqual(
            schedule.next_start(datetime(2024, 1, 16, 2, 0)),
            datetime(2024, 1, 16, 22, 0),
        )
        active = datetime(2024, 1, 16, 1, 0)
        self.assertEqual(schedule.next_start(active), active)

    def test_next_start_preserves_tzinfo(self):
        tz = timezone(timedelta(hours=8))
        schedule = Schedule(parse_windows(["08:00-12:00"]))
        now = datetime(2024, 1, 15, 15, 0, tzinfo=tz)
        result = schedule.next_start(now)
        self.assertEqual(result, datetime(2024, 1, 16, 8, 0, tzinfo=tz))
        self.assertIs(result.tzinfo, tz)

    def test_next_start_always_returns_none(self):
        self.assertIsNone(Schedule(None).next_start(datetime(2024, 1, 15, 10, 0)))
        self.assertIsNone(Schedule([]).next_start(datetime(2024, 1, 15, 10, 0)))


class SecondsUntilInactiveTests(unittest.TestCase):
    def test_inactive_returns_zero(self):
        schedule = Schedule(parse_windows(["08:00-12:00"]))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 12, 0)), 0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 7, 59)), 0)

    def test_simple_window_remaining(self):
        schedule = Schedule(parse_windows(["08:00-12:00"]))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 10, 0)), 7200.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 11, 30)), 1800.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 8, 0)), 14400.0)

    def test_adjacent_windows_are_merged(self):
        schedule = Schedule(parse_windows(["08:00-12:00", "12:00-13:00"]))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 12, 30)))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 11, 30)), 5400.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 12, 30)), 1800.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 13, 0)), 0)

    def test_overlapping_windows_are_merged(self):
        schedule = Schedule(parse_windows(["08:00-12:00", "11:00-14:00"]))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 11, 30)), 9000.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 12, 0)), 7200.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 13, 59)), 60.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 14, 0)), 0)

    def test_cross_midnight_period_ends_next_day(self):
        schedule = Schedule(parse_windows(["22:00-02:00"]))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 23, 0)), 10800.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 16, 1, 0)), 3600.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 16, 1, 59, 59)), 1.0)
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 16, 2, 0)), 0)

    def test_adjacent_windows_across_midnight_are_merged(self):
        schedule = Schedule(parse_windows(["22:00-02:00", "02:00-04:00"]))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 16, 1, 0)), 10800.0)
        schedule2 = Schedule(parse_windows(["20:00-24:00", "00:00-04:00"]))
        self.assertEqual(schedule2.seconds_until_inactive(datetime(2024, 1, 15, 22, 0)), 21600.0)

    def test_window_ending_at_24_00(self):
        schedule = Schedule(parse_windows(["20:00-24:00"]))
        self.assertEqual(schedule.seconds_until_inactive(datetime(2024, 1, 15, 23, 0)), 3600.0)

    def test_always_and_full_day_coverage_return_none(self):
        self.assertIsNone(Schedule(None).seconds_until_inactive(datetime(2024, 1, 15, 10, 0)))
        full_day = Schedule(parse_windows(["00:00-24:00"]))
        self.assertIsNone(full_day.seconds_until_inactive(datetime(2024, 1, 15, 10, 0)))
        split_day = Schedule(parse_windows(["00:00-06:00", "06:00-24:00"]))
        self.assertIsNone(split_day.seconds_until_inactive(datetime(2024, 1, 15, 10, 0)))


class FromConfigTests(unittest.TestCase):
    def test_windows_mode_valid(self):
        schedule = Schedule.from_config(
            {"mode": "windows", "windows": ["08:00-12:00", "13:00-23:30"]}
        )
        self.assertFalse(schedule.always)
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 9, 0)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 15, 12, 30)))
        self.assertEqual(schedule.describe(), "运行时段：08:00-12:00、13:00-23:30")

    def test_windows_mode_empty_list_raises(self):
        with self.assertRaises(ScheduleError) as ctx:
            Schedule.from_config({"mode": "windows", "windows": []})
        self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_windows_mode_missing_windows_raises(self):
        for cfg in [{"mode": "windows"}, {"mode": "windows", "windows": None}]:
            with self.subTest(cfg=cfg):
                with self.assertRaises(ScheduleError) as ctx:
                    Schedule.from_config(cfg)
                self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_unknown_mode_raises(self):
        for mode in ["weekly", "", None, 1]:
            with self.subTest(mode=mode):
                with self.assertRaises(ScheduleError) as ctx:
                    Schedule.from_config({"mode": mode})
                self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_windows_mode_invalid_spec_propagates_error_with_spec(self):
        with self.assertRaises(ScheduleError) as ctx:
            Schedule.from_config({"mode": "windows", "windows": ["08:00-25:00"]})
        self.assertIn("08:00-25:00", str(ctx.exception))
        self.assertRegex(str(ctx.exception), CHINESE_RE)

    def test_windows_mode_non_list_raises(self):
        with self.assertRaises(ScheduleError):
            Schedule.from_config({"mode": "windows", "windows": "08:00-12:00"})


class DescribeAndConstructorTests(unittest.TestCase):
    def test_describe_windows_and_24_hour_end(self):
        self.assertEqual(
            Schedule(parse_windows(["8:00-12:00", "13:00-23:30"])).describe(),
            "运行时段：08:00-12:00、13:00-23:30",
        )
        self.assertEqual(
            Schedule(parse_windows(["22:00-02:00"])).describe(),
            "运行时段：22:00-02:00",
        )
        self.assertEqual(
            Schedule(parse_windows(["22:00-24:00"])).describe(),
            "运行时段：22:00-24:00",
        )
        self.assertEqual(
            Schedule(parse_windows(["00:00-24:00"])).describe(),
            "运行时段：00:00-24:00",
        )

    def test_describe_always(self):
        self.assertEqual(Schedule(None).describe(), "永久运行")
        self.assertEqual(Schedule([]).describe(), "永久运行")

    def test_constructor_rejects_equal_start_and_end_times(self):
        with self.assertRaises(ScheduleError):
            Schedule([(time(8, 0), time(8, 0))])

    def test_constructor_accepts_direct_tuples(self):
        schedule = Schedule([(time(8, 0), time(12, 0)), (time(22, 0), time(2, 0))])
        self.assertTrue(schedule.is_active(datetime(2024, 1, 15, 23, 0)))
        self.assertTrue(schedule.is_active(datetime(2024, 1, 16, 1, 0)))
        self.assertFalse(schedule.is_active(datetime(2024, 1, 16, 12, 0)))


if __name__ == "__main__":
    unittest.main()
