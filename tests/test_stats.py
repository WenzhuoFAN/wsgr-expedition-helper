"""每日远征统计模块的离线单元测试（全部使用固定时间，不依赖系统时钟）。"""
import json
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from wsgr_bot.stats import (
    DAILY_SUMMARY_FILENAME,
    DEFAULT_STATS_DAYS,
    RESOURCE_KEYS,
    StatsStore,
    format_daily_summary,
    format_day_log_line,
    render_summary_log,
)

NOW = datetime(2025, 3, 15, 10, 30, 0)


def expected_empty() -> dict:
    return {
        "collects": 0,
        "great_successes": 0,
        "successes": 0,
        "fails": 0,
        "dispatches": 0,
        "resources": {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0},
    }


class StatsTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "stats.json"

    def new_store(self, **kwargs) -> StatsStore:
        return StatsStore(self.path, **kwargs)

    def write_raw(self, content: str) -> None:
        self.path.write_text(content, encoding="utf-8")

    def leftover_entries(self) -> list[str]:
        return sorted(p.name for p in self.dir.iterdir() if p.name != self.path.name)


class ConstantsAndStructureTests(StatsTestBase):
    def test_constants(self):
        self.assertEqual(DEFAULT_STATS_DAYS, 365)
        self.assertEqual(DAILY_SUMMARY_FILENAME, "daily-summary.log")
        self.assertEqual(RESOURCE_KEYS, ("fuel", "ammo", "steel", "bauxite"))

    def test_initial_today_has_full_zero_structure(self):
        store = self.new_store()
        self.assertEqual(store.today(now=NOW), expected_empty())
        self.assertEqual(store.summary_text(now=NOW), "今日：尚未收取")

    def test_today_does_not_create_file(self):
        store = self.new_store()
        store.today(now=NOW)
        self.assertFalse(self.path.exists())

    def test_keep_days_invalid_raises(self):
        for bad in (0, -1, True, "30", 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.new_store(keep_days=bad)


class SafeLoadTests(StatsTestBase):
    def test_missing_file_initializes_empty(self):
        store = self.new_store()
        self.assertEqual(store.today(now=NOW), expected_empty())
        self.assertEqual(store.summary_text(now=NOW), "今日：尚未收取")

    def test_empty_file_initializes_empty(self):
        for content in ("", "   \n\t"):
            with self.subTest(content=repr(content)):
                self.write_raw(content)
                store = self.new_store()
                self.assertEqual(store.today(now=NOW), expected_empty())

    def test_bad_json_initializes_empty_and_can_still_record(self):
        for content in ("{bad json", "null", "[]", '"text"', "123", "[1, 2]"):
            with self.subTest(content=content):
                self.write_raw(content)
                store = self.new_store()
                self.assertEqual(store.today(now=NOW), expected_empty())
                snap = store.record_dispatch(now=NOW)
                self.assertEqual(snap["dispatches"], 1)
                self.assertEqual(store.today(now=NOW)["dispatches"], 1)

    def test_unreadable_history_is_kept_under_another_name(self):
        """文件坏了（比如手工改错一个逗号），里面可能是几个月的记录：第一次记账前改名留着，不覆盖。"""
        summary = self.path.with_name("daily-summary.log")
        for content, record in (("{bad json", "record_dispatch"), ("[1, 2]", "record_collect")):
            with self.subTest(content=content), self.assertLogs("wsgr", "WARNING") as logs:
                self.write_raw(content)
                summary.write_text("以前的汇总", encoding="utf-8")
                store = StatsStore(self.path, summary_log_path=summary)
                self.assertIsNone(store.sync_summary_log())
                self.assertEqual((self.path.read_text(encoding="utf-8"), summary.read_text(encoding="utf-8")), (content, "以前的汇总"))
                getattr(store, record)(now=NOW)
                getattr(store, record)(now=NOW)
                kept, = self.path.parent.glob("stats.json.bad-*")
                self.assertRegex(kept.name, r"bad-\d{8}-\d{6}$")
                self.assertEqual(kept.read_text(encoding="utf-8"), content)
                self.assertIn(kept.name, logs.output[0])
                self.assertEqual(sum(store.today(now=NOW)[key] for key in ("dispatches", "collects")), 2)
                kept.unlink()

    def test_history_that_could_not_be_read_for_a_moment_is_not_lost(self):
        """打开的文件太多一类的一时读不出来：记账前再读一次，接着原来的记。"""
        self.new_store().record_dispatch(now=NOW)
        with mock.patch.object(Path, "read_text", side_effect=OSError("too many open files")):
            store = self.new_store()
        self.assertEqual(store.today(now=NOW)["dispatches"], 0)
        self.assertEqual(store.record_dispatch(now=NOW)["dispatches"], 2)
        self.assertEqual([path.name for path in self.path.parent.iterdir()], [self.path.name])

    def test_abnormal_structure_is_sanitized(self):
        self.write_raw(json.dumps({
            "2025-03-14": "not-a-dict",
            "not-a-date": {"collects": 5},
            "2025-02-30": {"collects": 5},
            "2025-3-1": {"collects": 5},
            "2025-03-15": {
                "collects": 4,
                "great_successes": -2,
                "successes": "3",
                "fails": True,
                "dispatches": None,
                "resources": {
                    "fuel": 10,
                    "ammo": -5,
                    "steel": "7",
                    "bauxite": True,
                    "unknown": 99,
                },
            },
        }))
        store = self.new_store()
        self.assertEqual(
            store.today(now=NOW),
            {
                "collects": 4,
                "great_successes": 0,
                "successes": 0,
                "fails": 0,
                "dispatches": 0,
                "resources": {"fuel": 10, "ammo": 0, "steel": 0, "bauxite": 0},
            },
        )
        self.assertEqual(store.summary_text(now=NOW), "今日：收取 4 次｜油 10 弹 0 钢 0 铝 0")

    def test_binary_garbage_does_not_crash(self):
        self.path.write_bytes(b"\xff\xfe\x00\x01garbage")
        store = self.new_store()
        self.assertEqual(store.today(now=NOW), expected_empty())

    def test_wrapped_days_structure_is_accepted(self):
        self.write_raw(json.dumps({
            "version": 1,
            "days": {
                "2025-03-15": {
                    "collects": 1,
                    "great_successes": 1,
                    "resources": {"fuel": 50},
                }
            },
        }))
        store = self.new_store()
        self.assertEqual(store.today(now=NOW)["collects"], 1)
        self.assertEqual(store.today(now=NOW)["great_successes"], 1)
        self.assertEqual(store.today(now=NOW)["resources"]["fuel"], 50)

    def test_loaded_missing_fields_default_to_zero(self):
        self.write_raw(json.dumps({"2025-03-15": {"collects": 2}}))
        store = self.new_store()
        snap = store.today(now=NOW)
        self.assertEqual(snap["collects"], 2)
        self.assertEqual(snap["resources"], {k: 0 for k in RESOURCE_KEYS})


class RecordCollectTests(StatsTestBase):
    def test_outcomes_are_counted_separately(self):
        store = self.new_store()
        store.record_collect(outcome="great_success", now=NOW)
        store.record_collect(outcome="success", now=NOW)
        store.record_collect(outcome="success", now=NOW)
        store.record_collect(outcome="fail", now=NOW)
        store.record_collect(now=NOW)  # 默认 unknown
        store.record_collect(outcome="weird", now=NOW)
        snap = store.today(now=NOW)
        self.assertEqual(snap["collects"], 6)
        self.assertEqual(snap["great_successes"], 1)
        self.assertEqual(snap["successes"], 2)
        self.assertEqual(snap["fails"], 1)
        self.assertEqual(snap["dispatches"], 0)

    def test_resources_accumulate_only_positive_valid_keys(self):
        store = self.new_store()
        store.record_collect(
            outcome="great_success",
            resources={"fuel": 1000, "ammo": 1200, "steel": 200, "bauxite": 300},
            now=NOW,
        )
        store.record_collect(
            outcome="success",
            resources={
                "fuel": 450,
                "ammo": None,          # 漏读：None 忽略
                "steel": 40,
                # bauxite 缺失：忽略
                "unknown": 9999,       # 非合法键忽略
            },
            now=NOW,
        )
        snap = store.today(now=NOW)
        self.assertEqual(
            snap["resources"],
            {"fuel": 1450, "ammo": 1200, "steel": 240, "bauxite": 300},
        )
        self.assertEqual(snap["collects"], 2)
        self.assertEqual(snap["great_successes"], 1)
        self.assertEqual(snap["successes"], 1)

    def test_invalid_resource_values_are_ignored(self):
        store = self.new_store()
        store.record_collect(
            resources={
                "fuel": 0,
                "ammo": -50,
                "steel": True,
                "bauxite": "100",
            },
            now=NOW,
        )
        store.record_collect(resources=None, now=NOW)
        store.record_collect(resources={}, now=NOW)
        store.record_collect(resources={"fuel": None}, now=NOW)
        snap = store.today(now=NOW)
        self.assertEqual(snap["collects"], 4)
        self.assertEqual(snap["resources"], {k: 0 for k in RESOURCE_KEYS})

    def test_event_id_deduplicates_retries(self):
        store = self.new_store()
        first = store.record_collect(
            outcome="great_success",
            resources={"fuel": 100},
            event_id="evt-1",
            now=NOW,
        )
        second = store.record_collect(
            outcome="great_success",
            resources={"fuel": 100},
            event_id="evt-1",
            now=NOW,
        )
        self.assertEqual(first, second)
        self.assertEqual(second["collects"], 1)
        self.assertEqual(second["great_successes"], 1)
        self.assertEqual(second["resources"]["fuel"], 100)

        store.record_collect(outcome="fail", event_id="evt-2", now=NOW)
        snap = store.today(now=NOW)
        self.assertEqual(snap["collects"], 2)
        self.assertEqual(snap["fails"], 1)
        self.assertEqual(snap["resources"]["fuel"], 100)

    def test_event_id_retry_does_not_write_file_again(self):
        store = self.new_store()
        store.record_collect(outcome="success", event_id="same", now=NOW)
        with mock.patch.object(store, "_save_locked") as save_mock:
            snap = store.record_collect(outcome="success", event_id="same", now=NOW)
        save_mock.assert_not_called()
        self.assertEqual(snap["collects"], 1)

    def test_event_id_retry_without_existing_today_returns_empty_snapshot(self):
        store = self.new_store()
        store.record_collect(event_id="evt-y", now=NOW)
        other_day = NOW + timedelta(days=1)
        snap = store.record_collect(event_id="evt-y", now=other_day)
        self.assertEqual(snap, expected_empty())

    def test_event_id_memory_is_limited_to_latest_64(self):
        store = self.new_store()
        for i in range(64):
            store.record_collect(event_id=f"e{i}", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 64)

        # 第 65 个不同 id 挤掉最早写入的 e0
        store.record_collect(event_id="e64", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 65)

        # e0 已不在内存集合中，可再次入账
        store.record_collect(event_id="e0", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 66)

        # 较新的 e64 仍然去重
        store.record_collect(event_id="e64", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 66)

    def test_event_id_duplicate_refreshes_recency(self):
        store = self.new_store()
        for i in range(64):
            store.record_collect(event_id=f"e{i}", now=NOW)
        # 重复的 e0 被刷新为最近使用，仍去重
        store.record_collect(event_id="e0", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 64)
        # 新 id 挤掉的是次早的 e1
        store.record_collect(event_id="e64", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 65)
        store.record_collect(event_id="e1", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 66)
        store.record_collect(event_id="e0", now=NOW)
        self.assertEqual(store.today(now=NOW)["collects"], 66)

    def test_record_collect_returns_snapshot_copy(self):
        store = self.new_store()
        snap = store.record_collect(
            outcome="great_success", resources={"fuel": 10}, now=NOW,
        )
        snap["collects"] = 999
        snap["resources"]["fuel"] = 999
        fresh = store.today(now=NOW)
        self.assertEqual(fresh["collects"], 1)
        self.assertEqual(fresh["resources"]["fuel"], 10)

    def test_today_returns_snapshot_copy(self):
        store = self.new_store()
        store.record_collect(resources={"ammo": 20}, now=NOW)
        snap = store.today(now=NOW)
        snap["collects"] = 0
        snap["resources"]["ammo"] = 0
        again = store.today(now=NOW)
        self.assertEqual(again["collects"], 1)
        self.assertEqual(again["resources"]["ammo"], 20)

    def test_timezone_aware_now_is_supported(self):
        store = self.new_store()
        aware = datetime(2025, 3, 15, 10, 30, tzinfo=timezone.utc)
        snap = store.record_collect(now=aware)
        self.assertEqual(snap["collects"], 1)


class RecordDispatchAndPersistenceTests(StatsTestBase):
    def test_record_dispatch_increments_and_returns_snapshot(self):
        store = self.new_store()
        first = store.record_dispatch(now=NOW)
        second = store.record_dispatch(now=NOW)
        self.assertEqual(first["dispatches"], 1)
        self.assertEqual(second["dispatches"], 2)
        self.assertEqual(second["collects"], 0)
        self.assertEqual(store.today(now=NOW)["dispatches"], 2)

    def test_persisted_data_reloads_consistently(self):
        store = self.new_store()
        store.record_collect(
            outcome="great_success",
            resources={"fuel": 500, "ammo": 600, "steel": 100, "bauxite": 200},
            event_id="evt-a",
            now=NOW,
        )
        store.record_collect(
            outcome="success",
            resources={"fuel": 100},
            event_id="evt-b",
            now=NOW,
        )
        store.record_collect(outcome="fail", event_id="evt-c", now=NOW)
        store.record_dispatch(now=NOW)
        expected = store.today(now=NOW)
        self.assertEqual(expected["collects"], 3)
        self.assertEqual(expected["great_successes"], 1)
        self.assertEqual(expected["successes"], 1)
        self.assertEqual(expected["fails"], 1)
        self.assertEqual(expected["dispatches"], 1)
        self.assertEqual(
            expected["resources"],
            {"fuel": 600, "ammo": 600, "steel": 100, "bauxite": 200},
        )

        reloaded = self.new_store()
        self.assertEqual(reloaded.today(now=NOW), expected)
        self.assertEqual(reloaded.summary_text(now=NOW), store.summary_text(now=NOW))

    def test_file_is_valid_json_mapping_dates_to_day_records(self):
        store = self.new_store()
        store.record_collect(
            outcome="great_success", resources={"fuel": 5}, now=NOW,
        )
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertIn("2025-03-15", data)
        self.assertEqual(data["2025-03-15"]["collects"], 1)
        self.assertEqual(data["2025-03-15"]["resources"]["fuel"], 5)

    def test_save_leaves_no_temporary_files(self):
        store = self.new_store()
        store.record_collect(resources={"fuel": 1}, event_id="x", now=NOW)
        store.record_dispatch(now=NOW)
        self.assertEqual(self.leftover_entries(), [])
        self.assertEqual([p.name for p in self.dir.iterdir()], ["stats.json"])

    def test_save_uses_fsync_and_replace(self):
        store = self.new_store()
        with mock.patch("wsgr_bot.stats.os.fsync", wraps=os.fsync) as fsync_mock, \
                mock.patch("wsgr_bot.stats.os.replace", wraps=os.replace) as replace_mock:
            store.record_dispatch(now=NOW)
        self.assertGreaterEqual(fsync_mock.call_count, 1)
        self.assertEqual(replace_mock.call_count, 1)
        self.assertEqual(self.leftover_entries(), [])

    def test_failed_replace_cleans_temp_file_and_keeps_previous_content(self):
        store = self.new_store()
        store.record_dispatch(now=NOW)
        before = self.path.read_text(encoding="utf-8")
        with mock.patch("wsgr_bot.stats.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                store.record_dispatch(now=NOW)
        self.assertEqual(self.leftover_entries(), [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        # 原文件仍可正常加载
        reloaded = self.new_store()
        self.assertEqual(reloaded.today(now=NOW)["dispatches"], 1)

    def test_parent_directory_is_created_on_save(self):
        nested = self.dir / "sub" / "dir" / "stats.json"
        store = StatsStore(nested)
        store.record_dispatch(now=NOW)
        self.assertTrue(nested.is_file())
        self.assertEqual(StatsStore(nested).today(now=NOW)["dispatches"], 1)

    def test_concurrent_records_are_not_lost(self):
        store = self.new_store()
        threads = 8
        per_thread = 25
        errors: list[BaseException] = []

        def worker(index: int):
            try:
                for i in range(per_thread):
                    store.record_collect(
                        outcome="great_success" if i % 2 == 0 else "fail",
                        resources={"fuel": 1},
                        event_id=f"t{index}-{i}",
                        now=NOW,
                    )
            except BaseException as exc:  # pragma: no cover - 失败时显式报告
                errors.append(exc)

        workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        self.assertEqual(errors, [])
        expected_total = threads * per_thread
        greats_per_thread = sum(1 for i in range(per_thread) if i % 2 == 0)
        snap = store.today(now=NOW)
        self.assertEqual(snap["collects"], expected_total)
        self.assertEqual(snap["great_successes"], threads * greats_per_thread)
        self.assertEqual(snap["fails"], expected_total - threads * greats_per_thread)
        self.assertEqual(snap["resources"]["fuel"], expected_total)
        self.assertEqual(
            StatsStore(self.path).today(now=NOW), snap,
        )
        self.assertEqual(self.leftover_entries(), [])


class DaySwitchAndPruneTests(StatsTestBase):
    def test_cross_day_creates_separate_buckets(self):
        store = self.new_store()
        day1 = datetime(2025, 3, 15, 23, 59, 59)
        day2 = datetime(2025, 3, 16, 0, 0, 1)
        store.record_collect(
            outcome="great_success", resources={"fuel": 100}, now=day1,
        )
        store.record_collect(
            outcome="fail", resources={"fuel": 5}, now=day2,
        )
        store.record_dispatch(now=day2)

        snap1 = store.today(now=day1)
        snap2 = store.today(now=day2)
        self.assertEqual(snap1["collects"], 1)
        self.assertEqual(snap1["great_successes"], 1)
        self.assertEqual(snap1["fails"], 0)
        self.assertEqual(snap1["resources"]["fuel"], 100)
        self.assertEqual(snap1["dispatches"], 0)
        self.assertEqual(snap2["collects"], 1)
        self.assertEqual(snap2["great_successes"], 0)
        self.assertEqual(snap2["fails"], 1)
        self.assertEqual(snap2["resources"]["fuel"], 5)
        self.assertEqual(snap2["dispatches"], 1)

        self.assertEqual(store.summary_text(now=day1), "今日：收取 1 次（大成功 1 次）｜油 100 弹 0 钢 0 铝 0")
        self.assertEqual(store.summary_text(now=day2), "今日：收取 1 次｜油 5 弹 0 钢 0 铝 0")

        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(data), ["2025-03-15", "2025-03-16"])
        reloaded = self.new_store()
        self.assertEqual(reloaded.today(now=day1), snap1)
        self.assertEqual(reloaded.today(now=day2), snap2)

    def test_records_older_than_keep_days_are_pruned_on_save(self):
        old_45 = (NOW - timedelta(days=45)).strftime("%Y-%m-%d")
        old_31 = (NOW - timedelta(days=31)).strftime("%Y-%m-%d")
        edge_30 = (NOW - timedelta(days=30)).strftime("%Y-%m-%d")
        recent = (NOW - timedelta(days=29)).strftime("%Y-%m-%d")
        today = NOW.strftime("%Y-%m-%d")
        data = {}
        for key in (old_45, old_31, edge_30, recent, today):
            data[key] = {
                "collects": 1,
                "great_successes": 0,
                "successes": 0,
                "fails": 0,
                "dispatches": 0,
                "resources": {"fuel": 10, "ammo": 0, "steel": 0, "bauxite": 0},
            }
        self.write_raw(json.dumps(data))

        store = self.new_store(keep_days=30)
        # 加载时不丢数据
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))), 5)

        store.record_dispatch(now=NOW)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn(old_45, saved)
        self.assertNotIn(old_31, saved)
        self.assertIn(edge_30, saved)
        self.assertIn(recent, saved)
        self.assertIn(today, saved)
        self.assertEqual(saved[today]["dispatches"], 1)

        reloaded = self.new_store()
        self.assertEqual(
            reloaded.today(now=datetime(2025, 2, 13))["collects"], 1,
        )
        self.assertEqual(
            reloaded.today(now=datetime(2025, 2, 12)),
            expected_empty(),
        )
        self.assertEqual(reloaded.today(now=NOW - timedelta(days=29))["collects"], 1)

    def test_records_seeded_via_api_older_than_30_days_are_pruned(self):
        store = self.new_store(keep_days=30)
        store.record_collect(now=NOW - timedelta(days=40))
        store.record_collect(now=NOW - timedelta(days=20))
        store.record_collect(now=NOW)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(data),
            [
                (NOW - timedelta(days=20)).strftime("%Y-%m-%d"),
                NOW.strftime("%Y-%m-%d"),
            ],
        )

    def test_invalid_date_keys_removed_on_save(self):
        self.write_raw(json.dumps({
            "garbage": {"collects": 1},
            "2025-03-15": {"collects": 2},
        }))
        store = self.new_store()
        store.record_dispatch(now=NOW)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(saved), ["2025-03-15"])

    def test_custom_keep_days(self):
        store = self.new_store(keep_days=3)
        store.record_collect(now=NOW - timedelta(days=5))
        store.record_collect(now=NOW - timedelta(days=2))
        store.record_collect(now=NOW)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(saved),
            [
                (NOW - timedelta(days=2)).strftime("%Y-%m-%d"),
                NOW.strftime("%Y-%m-%d"),
            ],
        )

    def test_cross_year_boundary_pruning(self):
        base = datetime(2025, 1, 2, 9, 0, 0)
        store = self.new_store(keep_days=30)
        store.record_collect(now=datetime(2024, 12, 20, 9, 0, 0))  # 13 天前，保留
        store.record_collect(now=datetime(2024, 11, 1, 9, 0, 0))   # 62 天前，裁剪
        store.record_dispatch(now=base)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(saved), ["2024-12-20", "2025-01-02"])

    def test_default_keep_days_keeps_full_year_history(self):
        store = self.new_store()
        store.record_collect(now=NOW - timedelta(days=300))
        store.record_collect(now=NOW)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(saved),
            [
                (NOW - timedelta(days=300)).strftime("%Y-%m-%d"),
                NOW.strftime("%Y-%m-%d"),
            ],
        )



class SummaryLogTests(StatsTestBase):
    def test_no_summary_file_written_by_default(self):
        store = self.new_store()
        store.record_collect(resources={"fuel": 10}, now=NOW)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["stats.json"])

    def test_summary_log_written_on_save_with_all_days_sorted(self):
        summary_path = self.dir / DAILY_SUMMARY_FILENAME
        store = self.new_store(summary_log_path=summary_path)
        store.record_collect(
            outcome="great_success",
            resources={"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30},
            now=NOW,
        )
        store.record_collect(
            outcome="success",
            resources={"fuel": 10},
            now=NOW,
        )
        store.record_dispatch(now=datetime(2025, 3, 14, 9, 0, 0))
        text = summary_path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# "))
        self.assertIn("自动更新", text)
        self.assertIn("升序", text)
        lines = [line for line in text.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("2025-03-14 | "))
        self.assertTrue(lines[1].startswith("2025-03-15 | "))
        self.assertIn("收取 2 次（大成功 1 / 成功 1 / 失败 0）", lines[1])
        self.assertIn("油 235 弹 263 钢 30 铝 30", lines[1])
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()),
            [DAILY_SUMMARY_FILENAME, "stats.json"],
        )

    def test_summary_log_empty_content_after_first_save(self):
        summary_path = self.dir / DAILY_SUMMARY_FILENAME
        store = self.new_store(summary_log_path=summary_path)
        store.record_dispatch(now=datetime(1970, 1, 1, 0, 0, 0))
        store.record_dispatch(now=datetime(2025, 3, 15, 0, 0, 0))
        # keep_days 默认 365，旧记录被裁剪后仍会写出当前剩余日期
        text = summary_path.read_text(encoding="utf-8")
        self.assertIn("# 暂无远征收取记录", render_summary_log({}))
        self.assertIn("2025-03-15", text)
        self.assertNotIn("1970-01-01", text)

    def test_summary_log_atomic_uses_fsync_and_replace(self):
        summary_path = self.dir / DAILY_SUMMARY_FILENAME
        store = self.new_store(summary_log_path=summary_path)
        with mock.patch("wsgr_bot.stats.os.fsync", wraps=os.fsync) as fsync_mock, \
                mock.patch("wsgr_bot.stats.os.replace", wraps=os.replace) as replace_mock:
            store.record_dispatch(now=NOW)
        self.assertGreaterEqual(fsync_mock.call_count, 2)
        self.assertEqual(replace_mock.call_count, 2)
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()),
            [DAILY_SUMMARY_FILENAME, "stats.json"],
        )

    def test_summary_log_failure_does_not_break_stats_save(self):
        summary_path = self.dir / DAILY_SUMMARY_FILENAME
        store = self.new_store(summary_log_path=summary_path)
        with mock.patch.object(
            store, "_write_summary_log_locked", side_effect=OSError("disk full"),
        ):
            snap = store.record_collect(resources={"fuel": 50}, now=NOW)
        self.assertEqual(snap["collects"], 1)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["2025-03-15"]["resources"]["fuel"], 50)
        self.assertFalse(summary_path.exists())
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()), ["stats.json"],
        )

    def test_sync_summary_log_explicit_and_configured(self):
        summary_path = self.dir / DAILY_SUMMARY_FILENAME
        store = self.new_store()
        self.assertIsNone(store.sync_summary_log())
        store.record_collect(resources={"ammo": 20}, now=NOW)
        result = store.sync_summary_log(summary_path)
        self.assertEqual(result, summary_path)
        self.assertIn("油 0 弹 20 钢 0 铝 0", summary_path.read_text(encoding="utf-8"))

        configured = self.dir / "other.log"
        store2 = self.new_store(summary_log_path=configured)
        store2.record_collect(resources={"steel": 5}, now=NOW)
        self.assertTrue(configured.is_file())
        explicit = self.dir / "explicit.log"
        self.assertEqual(store2.sync_summary_log(explicit), explicit)
        self.assertIn("钢 5", explicit.read_text(encoding="utf-8"))


class ReloadAndQueryTests(StatsTestBase):
    def _sample_day(self, collects=3, great=3, successes=0, fails=0,
                    dispatches=0, fuel=225, ammo=263, steel=30, bauxite=30):
        return {
            "collects": collects,
            "great_successes": great,
            "successes": successes,
            "fails": fails,
            "dispatches": dispatches,
            "resources": {
                "fuel": fuel,
                "ammo": ammo,
                "steel": steel,
                "bauxite": bauxite,
            },
        }

    def test_reload_picks_up_external_writes(self):
        writer = self.new_store()
        reader = self.new_store()
        self.assertEqual(reader.get_day("2025-03-15"), expected_empty())
        writer.record_collect(resources={"fuel": 100}, now=NOW)
        self.assertEqual(reader.get_day("2025-03-15"), expected_empty())
        reader.reload()
        self.assertEqual(reader.get_day("2025-03-15")["collects"], 1)
        self.assertEqual(reader.get_day("2025-03-15")["resources"]["fuel"], 100)

    def test_get_day_accepts_date_datetime_and_string(self):
        self.write_raw(json.dumps({"2025-03-15": self._sample_day()}))
        store = self.new_store()
        expected = self._sample_day()
        self.assertEqual(store.get_day(date(2025, 3, 15)), expected)
        self.assertEqual(store.get_day(datetime(2025, 3, 15, 12, 0, 0)), expected)
        self.assertEqual(store.get_day("2025-03-15"), expected)
        self.assertEqual(store.get_day("2025-03-16"), expected_empty())
        self.assertEqual(store.get_day("invalid"), expected_empty())

    def test_get_day_returns_deep_copy(self):
        self.write_raw(json.dumps({"2025-03-15": self._sample_day()}))
        store = self.new_store()
        snap = store.get_day("2025-03-15")
        snap["collects"] = 999
        snap["resources"]["fuel"] = 999
        fresh = store.get_day("2025-03-15")
        self.assertEqual(fresh["collects"], 3)
        self.assertEqual(fresh["resources"]["fuel"], 225)

    def test_all_days_sorted_and_deep_copied(self):
        self.write_raw(json.dumps({
            "2025-03-16": self._sample_day(collects=1),
            "2025-03-14": self._sample_day(collects=2),
            "2025-03-15": self._sample_day(collects=3),
        }))
        store = self.new_store()
        days = store.all_days()
        self.assertEqual(
            list(days), ["2025-03-14", "2025-03-15", "2025-03-16"],
        )
        days["2025-03-14"]["resources"]["fuel"] = 0
        self.assertEqual(store.get_day("2025-03-14")["resources"]["fuel"], 225)

    def test_month_days_filters_and_sorts(self):
        self.write_raw(json.dumps({
            "2025-03-16": self._sample_day(collects=1),
            "2025-02-28": self._sample_day(collects=2),
            "2025-03-01": self._sample_day(collects=4),
            "2025-04-01": self._sample_day(collects=5),
        }))
        store = self.new_store()
        march = store.month_days(2025, 3)
        self.assertEqual(list(march), ["2025-03-01", "2025-03-16"])
        self.assertEqual(march["2025-03-01"]["collects"], 4)
        self.assertEqual(store.month_days(2025, 5), {})
        self.assertEqual(store.month_days(2025, 13), {})

    def test_month_totals_aggregates_active_days_and_resources(self):
        self.write_raw(json.dumps({
            "2025-12-01": self._sample_day(
                collects=1, great=1, successes=0, fails=0, dispatches=0,
                fuel=100, ammo=200, steel=10, bauxite=20,
            ),
            "2025-12-02": self._sample_day(
                collects=2, great=2, successes=0, fails=0, dispatches=3,
                fuel=125, ammo=63, steel=20, bauxite=10,
            ),
            "2025-12-03": self._sample_day(
                collects=0, great=0, successes=0, fails=0, dispatches=2,
                fuel=0, ammo=0, steel=0, bauxite=0,
            ),
            "2025-11-30": self._sample_day(collects=9),
        }))
        store = self.new_store(keep_days=3650)
        totals = store.month_totals(2025, 12)
        self.assertEqual(
            totals,
            {
                "year": 2025,
                "month": 12,
                "active_days": 3,
                "collects": 3,
                "great_successes": 3,
                "successes": 0,
                "fails": 0,
                "dispatches": 5,
                "resources": {
                    "fuel": 225,
                    "ammo": 263,
                    "steel": 30,
                    "bauxite": 30,
                },
            },
        )

    def test_month_totals_empty_month(self):
        store = self.new_store()
        self.assertEqual(
            store.month_totals(2025, 1),
            {
                "year": 2025,
                "month": 1,
                "active_days": 0,
                "collects": 0,
                "great_successes": 0,
                "successes": 0,
                "fails": 0,
                "dispatches": 0,
                "resources": {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0},
            },
        )


class SummaryFormattingTests(unittest.TestCase):
    def test_format_day_log_line_exact(self):
        day_stats = {
            "collects": 3,
            "great_successes": 3,
            "successes": 0,
            "fails": 0,
            "dispatches": 0,
            "resources": {"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30},
        }
        self.assertEqual(
            format_day_log_line("2026-12-23", day_stats),
            "2026-12-23 | 收取 3 次（大成功 3 / 成功 0 / 失败 0）| 出征 0 次"
            " | 油 225 弹 263 钢 30 铝 30",
        )

    def test_format_day_log_line_tolerates_bad_values(self):
        self.assertEqual(
            format_day_log_line("2026-12-23", None),
            "2026-12-23 | 收取 0 次（大成功 0 / 成功 0 / 失败 0）| 出征 0 次"
            " | 油 0 弹 0 钢 0 铝 0",
        )

    def test_render_summary_log_empty_mentions_no_records(self):
        text = render_summary_log({})
        self.assertTrue(text.startswith("# "))
        self.assertIn("# 暂无远征收取记录\n", text)
        self.assertTrue(text.endswith("\n"))

    def test_render_summary_log_sorted_lines(self):
        days = {
            "2026-12-25": {
                "collects": 1, "great_successes": 0, "successes": 0,
                "fails": 1, "dispatches": 0,
                "resources": {"fuel": 1, "ammo": 2, "steel": 3, "bauxite": 4},
            },
            "2026-12-23": {
                "collects": 3, "great_successes": 3, "successes": 0,
                "fails": 0, "dispatches": 0,
                "resources": {"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30},
            },
        }
        text = render_summary_log(days)
        self.assertTrue(text.startswith("# "))
        self.assertTrue(text.endswith("\n"))
        lines = text.splitlines()
        body = [line for line in lines if not line.startswith("#")]
        self.assertEqual(len(body), 2)
        self.assertTrue(body[0].startswith("2026-12-23 | "))
        self.assertTrue(body[1].startswith("2026-12-25 | "))


class FormatDailySummaryTests(unittest.TestCase):
    def test_none_and_non_dict(self):
        for bad in (None, [], "x", 0):
            with self.subTest(bad=bad):
                self.assertEqual(format_daily_summary(bad), "今日：尚未收取")

    def test_empty_or_no_collects(self):
        self.assertEqual(format_daily_summary({}), "今日：尚未收取")
        self.assertEqual(
            format_daily_summary({"collects": 0, "great_successes": 3}),
            "今日：尚未收取",
        )
        self.assertEqual(
            format_daily_summary({
                "collects": 0,
                "dispatches": 5,
                "resources": {"fuel": 100},
            }),
            "今日：尚未收取",
        )

    def test_collects_only_without_great_or_resources(self):
        self.assertEqual(
            format_daily_summary({"collects": 2, "great_successes": 0}),
            "今日：收取 2 次",
        )
        self.assertEqual(
            format_daily_summary({
                "collects": 2,
                "resources": {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0},
            }),
            "今日：收取 2 次",
        )
        self.assertEqual(
            format_daily_summary({"collects": 2}),
            "今日：收取 2 次",
        )

    def test_collects_with_great_without_resources(self):
        self.assertEqual(
            format_daily_summary({
                "collects": 3,
                "great_successes": 2,
                "resources": {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0},
            }),
            "今日：收取 3 次（大成功 2 次）",
        )

    def test_full_example_format(self):
        self.assertEqual(
            format_daily_summary({
                "collects": 8,
                "great_successes": 5,
                "successes": 2,
                "fails": 1,
                "dispatches": 8,
                "resources": {"fuel": 1450, "ammo": 1680, "steel": 240, "bauxite": 320},
            }),
            "今日：收取 8 次（大成功 5 次）｜油 1450 弹 1680 钢 240 铝 320",
        )

    def test_partial_resources_show_all_four_with_zero(self):
        self.assertEqual(
            format_daily_summary({
                "collects": 1,
                "resources": {"fuel": 10, "steel": 20},
            }),
            "今日：收取 1 次｜油 10 弹 0 钢 20 铝 0",
        )

    def test_abnormal_values_are_tolerated(self):
        self.assertEqual(
            format_daily_summary({
                "collects": "8",
                "great_successes": True,
                "resources": None,
            }),
            "今日：尚未收取",
        )
        self.assertEqual(
            format_daily_summary({
                "collects": 2,
                "great_successes": "5",
                "resources": {"fuel": -1, "ammo": "9", "steel": True, "bauxite": None},
            }),
            "今日：收取 2 次",
        )
        self.assertEqual(
            format_daily_summary({
                "collects": 2,
                "great_successes": -1,
                "resources": {"fuel": 3, "unknown": 50},
            }),
            "今日：收取 2 次｜油 3 弹 0 钢 0 铝 0",
        )

    def test_does_not_mutate_input(self):
        snapshot = {
            "collects": 3,
            "great_successes": 1,
            "successes": 1,
            "fails": 1,
            "dispatches": 2,
            "resources": {"fuel": 10, "ammo": 20, "steel": 30, "bauxite": 40},
        }
        copy_before = json.loads(json.dumps(snapshot))
        format_daily_summary(snapshot)
        self.assertEqual(snapshot, copy_before)


class SummaryTextTests(StatsTestBase):
    def test_summary_text_branches(self):
        store = self.new_store()
        self.assertEqual(store.summary_text(now=NOW), "今日：尚未收取")

        # 仅出征仍视为尚未收取
        store.record_dispatch(now=NOW)
        self.assertEqual(store.summary_text(now=NOW), "今日：尚未收取")

        store.record_collect(outcome="success", now=NOW)
        store.record_collect(outcome="success", now=NOW)
        self.assertEqual(store.summary_text(now=NOW), "今日：收取 2 次")

        store.record_collect(
            outcome="great_success",
            resources={"fuel": 100, "ammo": 50},
            now=NOW,
        )
        self.assertEqual(
            store.summary_text(now=NOW),
            "今日：收取 3 次（大成功 1 次）｜油 100 弹 50 钢 0 铝 0",
        )

    def test_summary_text_example_numbers(self):
        store = self.new_store()
        resources = {"fuel": 1450, "ammo": 1680, "steel": 240, "bauxite": 320}
        for _ in range(5):
            store.record_collect(outcome="great_success", resources=resources, now=NOW)
        for _ in range(2):
            store.record_collect(outcome="success", now=NOW)
        store.record_collect(outcome="fail", now=NOW)
        self.assertEqual(
            store.summary_text(now=NOW),
            "今日：收取 8 次（大成功 5 次）｜油 7250 弹 8400 钢 1200 铝 1600",
        )

    def test_summary_text_for_day_without_records(self):
        store = self.new_store()
        store.record_collect(outcome="great_success", resources={"fuel": 5}, now=NOW)
        other = NOW + timedelta(days=1)
        self.assertEqual(store.summary_text(now=other), "今日：尚未收取")
        self.assertEqual(
            store.summary_text(now=NOW),
            "今日：收取 1 次（大成功 1 次）｜油 5 弹 0 钢 0 铝 0",
        )

    def test_summary_text_uses_default_now_when_omitted(self):
        store = self.new_store()
        store.record_dispatch()
        self.assertIsInstance(store.summary_text(), str)


if __name__ == "__main__":
    unittest.main()
