import contextlib
import importlib
import io
import logging
import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from wsgr_bot.retention import (
    DEFAULT_RETENTION_HOURS,
    RetentionFileHandler,
    cleanup_logs,
    KEEP_ALL_HOURS,
    load_retention_hours,
    parse_retention_hours,
    prune_log_file,
    prune_shots,
    prune_stdout_log,
)

_OPTIONAL_DEPS = ("cv2", "numpy", "Quartz", "Vision", "AppKit")


def _load_runner_module():
    """在缺少 macOS / CV 依赖的环境里也能导入 runner 做配置校验。"""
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

    try:
        return importlib.import_module("wsgr_bot.runner")
    except ModuleNotFoundError:
        restore()
        try:
            for name in _OPTIONAL_DEPS:
                if name not in sys.modules:
                    sys.modules[name] = types.ModuleType(name)
            return importlib.import_module("wsgr_bot.runner")
        finally:
            restore()


runner = _load_runner_module()


def _fmt_std(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S") + f",{dt.microsecond // 1000:03d}"


def _set_mtime(path: Path, ts: float) -> None:
    os.utime(path, (ts, ts))


class ParseRetentionHoursTests(unittest.TestCase):
    def test_accepts_positive_numbers_and_numeric_strings(self):
        cases = [
            (1, 1.0),
            (24, 24.0),
            (0.5, 0.5),
            ("12", 12.0),
            ("2.5", 2.5),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(parse_retention_hours(value), expected)

    def test_none_returns_default(self):
        self.assertEqual(parse_retention_hours(None), DEFAULT_RETENTION_HOURS)
        self.assertEqual(parse_retention_hours(None, 6), 6.0)
        self.assertEqual(parse_retention_hours(None, default=3), 3.0)

    def test_rejects_zero_negative_non_finite_non_numeric_and_bool(self):
        invalid = [
            0,
            0.0,
            -1,
            -0.5,
            "0",
            "-2",
            "abc",
            "",
            float("nan"),
            float("inf"),
            float("-inf"),
            True,
            False,
            [],
            {},
        ]
        for value in invalid:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    parse_retention_hours(value)


class LoadRetentionHoursTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "config.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_file_falls_back_to_default(self):
        self.assertEqual(load_retention_hours(self.path), 24.0)
        self.assertEqual(load_retention_hours(self.path, default=6), 6.0)

    def test_nothing_is_deleted_while_the_file_is_broken(self):
        """不知道用户想保留多久时，按默认的 24 小时清理会删掉他想留的日志。"""
        for raw in ("{not json", "", "[1, 2, 3]", "\"text\""):
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                self.assertEqual(load_retention_hours(self.path), KEEP_ALL_HOURS)
        shots, log_file = self.dir / "shots", self.dir / "wsgr.log"
        shots.mkdir()
        (shots / "old.png").write_bytes(b"png")
        _set_mtime(shots / "old.png", time.time() - 400 * 86400)
        log_file.write_text("2020-01-02 03:04:05 INFO 很久以前\n", encoding="utf-8")
        hours = load_retention_hours(self.path)
        self.assertEqual((prune_shots(shots, hours), prune_log_file(log_file, hours)), (0, 0))
        self.assertIn("很久以前", log_file.read_text(encoding="utf-8"))

    def test_nothing_is_deleted_while_the_value_is_invalid(self):
        for raw in (
            '{"retention_hours": 0}',
            '{"retention_hours": -1}',
            '{"retention_hours": NaN}',
            '{"retention_hours": Infinity}',
            '{"retention_hours": "abc"}',
            '{"retention_hours": true}',
            '{"retention_hours": false}',
            '{"retention_hours": []}',
        ):
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                self.assertEqual(load_retention_hours(self.path, default=5), KEEP_ALL_HOURS)

    def test_valid_values_and_missing_key(self):
        for raw, expected in (
            ('{"retention_hours": 12.5}', 12.5),
            ('{"retention_hours": 6}', 6.0),
            ('{"retention_hours": "8"}', 8.0),
            ('{"other": 1}', 24.0),
            ('{"retention_hours": null}', 24.0),
        ):
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                self.assertEqual(load_retention_hours(self.path), expected)


class PruneShotsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.shots = self.dir / "shots"
        self.shots.mkdir()
        self.now = 1_750_000_000.0

    def tearDown(self):
        self._tmp.cleanup()

    def _make(self, path: Path, age_hours: float, content: bytes = b"png") -> Path:
        path.write_bytes(content)
        _set_mtime(path, self.now - age_hours * 3600)
        return path

    def test_deletes_only_expired_direct_pngs(self):
        old = self._make(self.shots / "old_lower.png", 25)
        old_upper = self._make(self.shots / "old_upper.PNG", 25)
        recent = self._make(self.shots / "recent_lower.png", 23)
        recent_upper = self._make(self.shots / "recent_upper.PNG", 23)
        non_png = self._make(self.shots / "old.txt", 48)
        nested = self.shots / "nested"
        nested.mkdir()
        nested_old = self._make(nested / "inside.png", 48)

        removed = prune_shots(self.shots, 24, now=self.now)

        self.assertEqual(removed, 2)
        self.assertFalse(old.exists())
        self.assertFalse(old_upper.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(recent_upper.exists())
        self.assertTrue(non_png.exists())
        self.assertTrue(nested.is_dir())
        self.assertTrue(nested_old.exists())

    def test_exactly_at_cutoff_is_kept(self):
        edge = self._make(self.shots / "edge.png", 24)
        self.assertEqual(prune_shots(self.shots, 24, now=self.now), 0)
        self.assertTrue(edge.exists())

    def test_symlink_to_old_png_is_not_deleted_nor_target_removed(self):
        target = self._make(self.dir / "outside.png", 48, b"target-data")
        link = self.shots / "link.png"
        os.symlink(target, link)

        removed = prune_shots(self.shots, 24, now=self.now)

        self.assertEqual(removed, 0)
        self.assertTrue(link.is_symlink())
        self.assertTrue(target.exists())
        self.assertEqual(target.read_bytes(), b"target-data")

    def test_missing_directory_or_non_directory_returns_zero(self):
        self.assertEqual(prune_shots(self.dir / "missing", 24, now=self.now), 0)
        not_a_dir = self.dir / "plain.txt"
        not_a_dir.write_text("x", encoding="utf-8")
        self.assertEqual(prune_shots(not_a_dir, 24, now=self.now), 0)

    def test_oserror_on_one_file_is_ignored_and_others_still_removed(self):
        locked = self._make(self.shots / "locked.png", 30)
        other = self._make(self.shots / "other.png", 30)
        real_unlink = os.unlink

        def flaky_unlink(path):
            if os.path.basename(os.fspath(path)) == "locked.png":
                raise OSError("permission denied")
            return real_unlink(path)

        with mock.patch("wsgr_bot.retention.os.unlink", side_effect=flaky_unlink):
            removed = prune_shots(self.shots, 24, now=self.now)

        self.assertEqual(removed, 1)
        self.assertTrue(locked.exists())
        self.assertFalse(other.exists())


class PruneLogFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.log = self.dir / "wsgr.log"

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, text: str) -> None:
        self.log.write_text(text, encoding="utf-8")

    def test_mixed_standard_and_legacy_timestamp_formats(self):
        self._write(
            "2026-06-14 10:00:00,123 OLD_STD\n"
            "2026-06-14 13:00:00,123 NEW_STD\n"
            "06-14 10:00:00 OLD_LEGACY\n"
            "06-14 13:00:00 NEW_LEGACY\n"
        )
        dropped = prune_log_file(self.log, 24, now=datetime(2026, 6, 15, 12, 0, 0))
        self.assertEqual(dropped, 2)
        self.assertEqual(
            self.log.read_text(encoding="utf-8"),
            "2026-06-14 13:00:00,123 NEW_STD\n"
            "06-14 13:00:00 NEW_LEGACY\n",
        )

    def test_legacy_timestamp_cross_year_boundary(self):
        self._write(
            "12-31 20:00:00 RECENT_LEGACY\n"
            "12-30 20:00:00 OLD_LEGACY\n"
            "2027-01-01 04:00:00,000 RECENT_STD\n"
        )
        dropped = prune_log_file(self.log, 24, now=datetime(2027, 1, 1, 5, 0, 0))
        self.assertEqual(dropped, 1)
        self.assertEqual(
            self.log.read_text(encoding="utf-8"),
            "12-31 20:00:00 RECENT_LEGACY\n"
            "2027-01-01 04:00:00,000 RECENT_STD\n",
        )

    def test_legacy_leap_day_in_non_leap_year_is_safe(self):
        self._write(
            "02-29 12:00:00 LEAP_OUT\n"
            "01-01 04:00:00 RECENT\n"
        )
        dropped = prune_log_file(self.log, 24, now=datetime(2027, 1, 1, 5, 0, 0))
        self.assertEqual(dropped, 1)
        self.assertEqual(self.log.read_text(encoding="utf-8"), "01-01 04:00:00 RECENT\n")

    def test_legacy_leap_day_in_leap_year_year_inference(self):
        self._write(
            "02-29 12:00:00 KEEP\n"
            "02-29 03:00:00 DROP\n"
        )
        dropped = prune_log_file(self.log, 24, now=datetime(2024, 3, 1, 5, 0, 0))
        self.assertEqual(dropped, 1)
        self.assertEqual(self.log.read_text(encoding="utf-8"), "02-29 12:00:00 KEEP\n")

    def test_traceback_continuations_and_blank_lines_follow_previous_record(self):
        self._write(
            "2026-06-14 10:00:00,000 ERROR old boom\n"
            "Traceback (most recent call last):\n"
            "  File \"x.py\", line 1, in <module>\n"
            "\n"
            "2026-06-14 13:00:00,000 INFO recovered\n"
            "  continuation of new record\n"
            "\n"
            "2026-06-15 11:00:00,000 INFO latest\n"
        )
        dropped = prune_log_file(self.log, 24, now=datetime(2026, 6, 15, 12, 0, 0))
        self.assertEqual(dropped, 4)
        self.assertEqual(
            self.log.read_text(encoding="utf-8"),
            "2026-06-14 13:00:00,000 INFO recovered\n"
            "  continuation of new record\n"
            "\n"
            "2026-06-15 11:00:00,000 INFO latest\n",
        )

    def test_all_records_fresh_does_not_rewrite_file(self):
        text = (
            "2026-06-15 11:00:00,000 ONE\n"
            "06-15 10:00:00 TWO\n"
        )
        self._write(text)
        _set_mtime(self.log, 1_600_000_000.0)
        before = os.stat(self.log)

        dropped = prune_log_file(self.log, 24, now=datetime(2026, 6, 15, 12, 0, 0))

        after = os.stat(self.log)
        self.assertEqual(dropped, 0)
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        self.assertEqual(self.log.read_text(encoding="utf-8"), text)

    def test_symlink_and_missing_file_return_zero_without_touching_target(self):
        target = self.dir / "real.log"
        target_text = "2026-06-14 10:00:00,000 OLD\n"
        target.write_text(target_text, encoding="utf-8")
        _set_mtime(target, 1_600_000_000.0)
        before = os.stat(target)
        link = self.dir / "link.log"
        os.symlink(target, link)

        self.assertEqual(
            prune_log_file(link, 24, now=datetime(2026, 6, 15, 12, 0, 0)), 0
        )
        after = os.stat(target)
        self.assertEqual(target.read_text(encoding="utf-8"), target_text)
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        self.assertEqual(
            prune_log_file(self.dir / "missing.log", 24, now=datetime(2026, 6, 15, 12, 0, 0)),
            0,
        )


class PruneStdoutLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "gui-stdout.log"
        self.now = 1_750_000_000.0

    def tearDown(self):
        self._tmp.cleanup()

    def _make(self, content: bytes, age_hours: float) -> Path:
        self.path.write_bytes(content)
        _set_mtime(self.path, self.now - age_hours * 3600)
        return self.path

    def test_expired_nonempty_file_truncated_in_place_and_open_append_fd_keeps_working(self):
        self._make(b"old output\n", 30)
        before = os.stat(self.path)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND)
        try:
            result = prune_stdout_log(self.path, 24, now=self.now)
            self.assertTrue(result)
            after = os.stat(self.path)
            self.assertEqual(before.st_ino, after.st_ino)
            self.assertEqual(after.st_size, 0)
            os.write(fd, b"new output from launcher\n")
        finally:
            os.close(fd)
        self.assertEqual(self.path.read_bytes(), b"new output from launcher\n")

    def test_fresh_but_oversized_file_truncated_in_place(self):
        self._make(b"x" * 20, 1)
        before = os.stat(self.path)
        result = prune_stdout_log(self.path, 24, max_bytes=10, now=self.now)
        after = os.stat(self.path)
        self.assertTrue(result)
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(after.st_size, 0)
        self.assertEqual(self.path.read_bytes(), b"")

    def test_fresh_within_limit_is_untouched(self):
        self._make(b"small\n", 1)
        before = os.stat(self.path)
        result = prune_stdout_log(self.path, 24, max_bytes=1024, now=self.now)
        after = os.stat(self.path)
        self.assertFalse(result)
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        self.assertEqual(self.path.read_bytes(), b"small\n")

    def test_empty_symlink_and_missing_are_untouched(self):
        self._make(b"", 48)
        before = os.stat(self.path)
        self.assertFalse(prune_stdout_log(self.path, 24, now=self.now))
        after = os.stat(self.path)
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(after.st_size, 0)

        target = self.dir / "target.log"
        target.write_bytes(b"target old\n")
        _set_mtime(target, self.now - 48 * 3600)
        before_target = os.stat(target)
        link = self.dir / "link.log"
        os.symlink(target, link)
        self.assertFalse(prune_stdout_log(link, 24, now=self.now))
        after_target = os.stat(target)
        self.assertEqual(target.read_bytes(), b"target old\n")
        self.assertEqual(before_target.st_ino, after_target.st_ino)
        self.assertEqual(before_target.st_mtime_ns, after_target.st_mtime_ns)

        self.assertFalse(prune_stdout_log(self.dir / "missing.log", 24, now=self.now))


class RetentionFileHandlerTests(unittest.TestCase):
    def _new_logger(self, label: str) -> logging.Logger:
        logger = logging.getLogger(f"tests.retention.{label}.{time.time_ns()}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        return logger

    def test_init_prunes_old_records_automatically(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "wsgr.log"
            now = datetime.now()
            old_ts = now - timedelta(hours=30)
            recent_ts = now - timedelta(hours=1)
            path.write_text(
                f"{_fmt_std(old_ts)} OLD_INIT\n{_fmt_std(recent_ts)} RECENT_INIT\n",
                encoding="utf-8",
            )
            handler = None
            try:
                handler = RetentionFileHandler(
                    str(path), max_age_hours=24, prune_interval_seconds=3600
                )
                content = path.read_text(encoding="utf-8")
                self.assertNotIn("OLD_INIT", content)
                self.assertIn("RECENT_INIT", content)
            finally:
                if handler is not None:
                    handler.close()

    def test_runtime_prune_is_throttled_and_keeps_new_writes(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "wsgr.log"
            logger = self._new_logger("throttle")
            handler = RetentionFileHandler(
                str(path), max_age_hours=24, prune_interval_seconds=0.05
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(message)s")
            )
            logger.addHandler(handler)
            try:
                logger.info("BEFORE_PRUNE")
                handler.flush()
                stale_ts = datetime.now() - timedelta(hours=30)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(f"{_fmt_std(stale_ts)} STALE_RUNTIME\n")
                time.sleep(0.15)
                logger.info("AFTER_PRUNE")
                handler.flush()
                content = path.read_text(encoding="utf-8")
                self.assertIn("BEFORE_PRUNE", content)
                self.assertIn("AFTER_PRUNE", content)
                self.assertNotIn("STALE_RUNTIME", content)
            finally:
                logger.removeHandler(handler)
                handler.close()

    def test_prune_failure_does_not_break_logging_and_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "wsgr.log"
            logger = self._new_logger("failure")
            handler = RetentionFileHandler(
                str(path), max_age_hours=24, prune_interval_seconds=0.05
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(message)s")
            )
            logger.addHandler(handler)
            try:
                logger.info("PRECRASH")
                handler.flush()
                with contextlib.redirect_stderr(io.StringIO()):
                    with mock.patch(
                        "wsgr_bot.retention.prune_log_file",
                        side_effect=RuntimeError("boom"),
                    ) as mocked:
                        time.sleep(0.15)
                        logger.info("DURING_FAILURE")
                        handler.flush()
                        self.assertEqual(handler.prune_now(), 0)
                        self.assertGreaterEqual(mocked.call_count, 1)

                content = path.read_text(encoding="utf-8")
                self.assertIn("PRECRASH", content)
                self.assertIn("DURING_FAILURE", content)

                stale_ts = datetime.now() - timedelta(hours=30)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(f"{_fmt_std(stale_ts)} STALE_RECOVER\n")
                time.sleep(0.15)
                logger.info("AFTER_RECOVERY")
                handler.flush()
                content = path.read_text(encoding="utf-8")
                self.assertIn("PRECRASH", content)
                self.assertIn("DURING_FAILURE", content)
                self.assertIn("AFTER_RECOVERY", content)
                self.assertNotIn("STALE_RECOVER", content)
            finally:
                logger.removeHandler(handler)
                handler.close()


class ConfigValidationTests(unittest.TestCase):
    def _cfg(self, **extra) -> dict:
        cfg = {"expeditions": [{"chapter": "第一章", "name": "远征", "fleet": 5}]}
        cfg.update(extra)
        return cfg

    def test_accepts_valid_positive_retention_hours(self):
        for value in (1, 24, 0.5, 2.5, "12", "0.5"):
            with self.subTest(value=value):
                runner.validate_config(self._cfg(retention_hours=value))
        runner.validate_config(self._cfg())

    def test_rejects_invalid_retention_hours(self):
        invalid = [
            0,
            0.0,
            -1,
            float("inf"),
            float("-inf"),
            float("nan"),
            "abc",
            "",
            True,
            False,
        ]
        for value in invalid:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    runner.validate_config(self._cfg(retention_hours=value))


class CleanupLogsTests(unittest.TestCase):
    def test_cleanup_logs_aggregates_shots_stdout_and_wsgr_log(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            logs = base / "logs"
            shots = logs / "shots"
            shots.mkdir(parents=True)
            now = time.time()

            old_shot = shots / "old.png"
            old_shot.write_bytes(b"old")
            _set_mtime(old_shot, now - 30 * 3600)
            recent_shot = shots / "recent.png"
            recent_shot.write_bytes(b"recent")
            _set_mtime(recent_shot, now - 1 * 3600)

            stdout_log = logs / "gui-stdout.log"
            stdout_log.write_bytes(b"old stdout\n")
            _set_mtime(stdout_log, now - 30 * 3600)

            now_dt = datetime.fromtimestamp(now)
            wsgr_log = logs / "wsgr.log"
            old_line = f"{_fmt_std(now_dt - timedelta(hours=30))} OLD_CLEANUP\n"
            recent_line = f"{_fmt_std(now_dt - timedelta(hours=1))} RECENT_CLEANUP\n"
            wsgr_log.write_text(old_line + recent_line, encoding="utf-8")

            stats = cleanup_logs(base, 24, now=now)

            self.assertEqual(stats["errors"], [])
            self.assertEqual(stats["shots_removed"], 1)
            self.assertTrue(stats["stdout_truncated"])
            self.assertEqual(stats["log_lines_dropped"], 1)

            self.assertFalse(old_shot.exists())
            self.assertTrue(recent_shot.exists())
            self.assertEqual(stdout_log.read_bytes(), b"")
            log_text = wsgr_log.read_text(encoding="utf-8")
            self.assertNotIn("OLD_CLEANUP", log_text)
            self.assertIn("RECENT_CLEANUP", log_text)
            self.assertEqual(list(logs.glob(".wsgr-log-*.tmp")), [])

    def test_cleanup_logs_on_missing_directories_returns_zero_stats(self):
        with tempfile.TemporaryDirectory() as d:
            stats = cleanup_logs(Path(d), 24, now=time.time())
            self.assertEqual(stats["errors"], [])
            self.assertEqual(stats["shots_removed"], 0)
            self.assertFalse(stats["stdout_truncated"])
            self.assertEqual(stats["log_lines_dropped"], 0)


if __name__ == "__main__":
    unittest.main()
