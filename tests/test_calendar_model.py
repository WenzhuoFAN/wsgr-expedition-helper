"""纯逻辑日历数据模型的离线单元测试。"""
import unittest
from datetime import date

from wsgr_bot.calendar_model import (
    WEEKDAY_HEADERS,
    CalendarCell,
    build_month_grid,
    format_day_detail,
    shift_month,
)


def sample_day(**overrides) -> dict:
    data = {
        "collects": 0,
        "great_successes": 0,
        "successes": 0,
        "fails": 0,
        "dispatches": 0,
        "resources": {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0},
    }
    data.update(overrides)
    return data


class ShiftMonthTests(unittest.TestCase):
    def test_normal_shift(self):
        self.assertEqual(shift_month(2026, 12, 0), (2026, 12))
        self.assertEqual(shift_month(2026, 1, 1), (2026, 2))
        self.assertEqual(shift_month(2026, 5, -1), (2026, 4))

    def test_cross_year_forward(self):
        self.assertEqual(shift_month(2026, 12, 1), (2027, 1))
        self.assertEqual(shift_month(2026, 11, 3), (2027, 2))
        self.assertEqual(shift_month(2026, 1, 25), (2028, 2))

    def test_cross_year_backward(self):
        self.assertEqual(shift_month(2026, 1, -1), (2025, 12))
        self.assertEqual(shift_month(2026, 2, -3), (2025, 11))
        self.assertEqual(shift_month(2026, 12, -24), (2024, 12))


class MonthGridTests(unittest.TestCase):
    def test_grid_is_always_six_rows_by_seven_columns(self):
        for year, month in ((2026, 2), (2026, 12), (2024, 2), (2025, 6)):
            with self.subTest(year=year, month=month):
                grid = build_month_grid(year, month)
                self.assertEqual(len(grid), 6)
                for row in grid:
                    self.assertEqual(len(row), 7)
                    for cell in row:
                        self.assertIsInstance(cell, CalendarCell)

    def test_monday_first_column_alignment(self):
        # 2026-12-01 是周二，因此第一格应是周一 2026-11-30
        grid = build_month_grid(2026, 12)
        self.assertEqual(grid[0][0].day_key, "2026-11-30")
        self.assertEqual(grid[0][0].day, 30)
        self.assertFalse(grid[0][0].in_month)
        self.assertEqual(grid[0][1].day_key, "2026-12-01")
        self.assertTrue(grid[0][1].in_month)
        self.assertEqual(grid[0][6].day_key, "2026-12-06")
        self.assertEqual(grid[-1][-1].day_key, "2027-01-10")
        self.assertFalse(grid[-1][-1].in_month)

    def test_grid_contains_every_day_of_month_once(self):
        grid = build_month_grid(2026, 12)
        in_month = [cell.day_key for row in grid for cell in row if cell.in_month]
        self.assertEqual(len(in_month), 31)
        self.assertEqual(in_month[0], "2026-12-01")
        self.assertEqual(in_month[-1], "2026-12-31")
        self.assertEqual(len(set(in_month)), 31)

    def test_leap_year_february_has_29_days(self):
        grid = build_month_grid(2024, 2)
        in_month = [cell for row in grid for cell in row if cell.in_month]
        self.assertEqual(len(in_month), 29)
        self.assertEqual(in_month[-1].day_key, "2024-02-29")
        self.assertEqual(in_month[-1].day, 29)
        # 2024-02-01 是周四
        self.assertEqual(grid[0][0].day_key, "2024-01-29")
        self.assertEqual(grid[0][3].day_key, "2024-02-01")

    def test_common_year_february_has_28_days(self):
        grid = build_month_grid(2026, 2)
        in_month = [cell for row in grid for cell in row if cell.in_month]
        self.assertEqual(len(in_month), 28)
        self.assertEqual(in_month[-1].day_key, "2026-02-28")

    def test_today_and_selected_markers(self):
        grid = build_month_grid(
            2026,
            12,
            today=date(2026, 12, 23),
            selected=date(2026, 12, 5),
        )
        cells = {cell.day_key: cell for row in grid for cell in row}
        self.assertTrue(cells["2026-12-23"].is_today)
        self.assertFalse(cells["2026-12-23"].is_selected)
        self.assertTrue(cells["2026-12-05"].is_selected)
        self.assertFalse(cells["2026-12-05"].is_today)
        today_count = sum(1 for cell in cells.values() if cell.is_today)
        selected_count = sum(1 for cell in cells.values() if cell.is_selected)
        self.assertEqual(today_count, 1)
        self.assertEqual(selected_count, 1)

    def test_today_and_selected_default_to_none(self):
        grid = build_month_grid(2026, 12)
        self.assertFalse(any(cell.is_today or cell.is_selected for row in grid for cell in row))

    def test_weekday_headers(self):
        self.assertEqual(WEEKDAY_HEADERS, ("一", "二", "三", "四", "五", "六", "日"))


class DayDetailTests(unittest.TestCase):
    def test_detail_with_data_has_three_lines_and_weekday(self):
        stats = sample_day(
            collects=3,
            great_successes=2,
            successes=1,
            fails=0,
            dispatches=4,
            resources={"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30},
        )
        text = format_day_detail("2026-12-23", stats)
        lines = text.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "2026-12-23（周三）")
        self.assertIn("收取 3 次", lines[1])
        self.assertIn("大成功 2", lines[1])
        self.assertIn("成功 1", lines[1])
        self.assertIn("失败 0", lines[1])
        self.assertIn("出征 4 次", lines[1])
        self.assertIn("油 225", lines[2])
        self.assertIn("弹 263", lines[2])
        self.assertIn("钢 30", lines[2])
        self.assertIn("铝 30", lines[2])
        self.assertIn("548", lines[2])

    def test_detail_without_data(self):
        self.assertEqual(
            format_day_detail("2026-12-23", sample_day()),
            "2026-12-23（周三）\n当日无远征收取记录",
        )
        self.assertEqual(
            format_day_detail("2026-12-23", None),
            "2026-12-23（周三）\n当日无远征收取记录",
        )

    def test_detail_with_only_dispatch_or_resources_counts_as_data(self):
        dispatch_text = format_day_detail("2026-12-23", sample_day(dispatches=2))
        self.assertEqual(len(dispatch_text.splitlines()), 3)
        self.assertIn("出征 2 次", dispatch_text)
        resource_text = format_day_detail(
            "2026-12-23", sample_day(resources={"fuel": 50}),
        )
        self.assertEqual(len(resource_text.splitlines()), 3)
        self.assertIn("油 50", resource_text)
        self.assertNotIn("出征", resource_text)
        self.assertIn("50", resource_text.splitlines()[2])

    def test_detail_weekday_for_sunday_and_leap_day(self):
        self.assertTrue(format_day_detail("2026-12-27", sample_day()).startswith("2026-12-27（周日）\n"))
        self.assertTrue(format_day_detail("2024-02-29", sample_day()).startswith("2024-02-29（周四）\n"))


if __name__ == "__main__":
    unittest.main()
