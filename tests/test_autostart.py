from __future__ import annotations

import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wsgr_bot import autostart
from wsgr_bot.autostart import (
    AGENT_LABEL,
    APP_NAME,
    build_plist,
    disable,
    enable,
    is_enabled,
    plist_path,
    resolve_app_path,
    set_enabled,
)


class _AutostartTestBase(unittest.TestCase):
    """所有用例都只操作临时目录，不触碰宿主机真实的 LaunchAgents。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.apps_dir = self.root / "Applications"
        self.apps_dir.mkdir()
        self.project_dir = self.root / "project"
        self.project_dir.mkdir()

        patcher = mock.patch.object(autostart, "_APPLICATIONS_DIR", self.apps_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_app(self, parent: Path, name: str = APP_NAME) -> Path:
        app = parent / name
        (app / "Contents").mkdir(parents=True, exist_ok=True)
        return app

    def system_app(self) -> Path:
        return self.make_app(self.apps_dir)

    def project_app(self) -> Path:
        return self.make_app(self.project_dir / "dist")

    def launch_agents_dir(self) -> Path:
        return self.home / "Library" / "LaunchAgents"

    def target_plist(self, label: str = AGENT_LABEL) -> Path:
        return plist_path(self.home, label)

    def write_plist(self, payload: object, label: str = AGENT_LABEL) -> Path:
        path = self.target_plist(label)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as handle:
            plistlib.dump(payload, handle)
        return path

    def write_raw(self, data: bytes, label: str = AGENT_LABEL) -> Path:
        path = self.target_plist(label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def valid_payload(self, label: str = AGENT_LABEL) -> dict:
        return {
            "Label": label,
            "ProgramArguments": ["/usr/bin/open", "-a", "/Applications/远征助手.app"],
            "RunAtLoad": True,
            "KeepAlive": False,
            "LimitLoadToSessionType": "Aqua",
        }


class ConstantsTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(AGENT_LABEL, "local.wsgr.expedition-helper")
        self.assertEqual(APP_NAME, "远征助手.app")


class PlistPathTests(_AutostartTestBase):
    def test_default_home_and_label(self):
        fake_home = self.root / "fake-home"
        with mock.patch.object(Path, "home", return_value=fake_home):
            path = plist_path()
        self.assertEqual(
            path,
            fake_home / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist",
        )

    def test_custom_home(self):
        self.assertEqual(
            plist_path(self.home),
            self.home / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist",
        )

    def test_custom_label(self):
        self.assertEqual(
            plist_path(self.home, "local.wsgr.custom"),
            self.home / "Library" / "LaunchAgents" / "local.wsgr.custom.plist",
        )

    def test_does_not_create_anything(self):
        path = plist_path(self.home)
        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())


class ResolveAppPathTests(_AutostartTestBase):
    def test_explicit_app_wins_over_system_and_project(self):
        explicit = self.make_app(self.root / "custom")
        self.system_app()
        self.project_app()
        self.assertEqual(
            resolve_app_path(project_dir=self.project_dir, app_path=explicit),
            explicit.resolve(),
        )

    def test_missing_explicit_app_falls_back_to_system(self):
        self.system_app()
        self.project_app()
        missing = self.root / "nowhere" / APP_NAME
        self.assertEqual(
            resolve_app_path(project_dir=self.project_dir, app_path=missing),
            (self.apps_dir / APP_NAME).resolve(),
        )

    def test_system_preferred_over_project_dist(self):
        self.system_app()
        self.project_app()
        self.assertEqual(
            resolve_app_path(project_dir=self.project_dir),
            (self.apps_dir / APP_NAME).resolve(),
        )

    def test_project_dist_used_when_system_missing(self):
        app = self.project_app()
        self.assertEqual(
            resolve_app_path(project_dir=self.project_dir),
            app.resolve(),
        )

    def test_none_when_everything_missing(self):
        (self.project_dir / "dist").mkdir()
        self.assertIsNone(resolve_app_path(project_dir=self.project_dir))
        self.assertIsNone(resolve_app_path())

    def test_missing_explicit_and_no_other_candidates(self):
        missing = self.root / "nowhere" / APP_NAME
        self.assertIsNone(resolve_app_path(app_path=missing))

    def test_relative_explicit_returns_absolute_path(self):
        app = self.make_app(self.root)
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        resolved = resolve_app_path(app_path=Path(APP_NAME))
        self.assertIsNotNone(resolved)
        self.assertTrue(resolved.is_absolute())
        self.assertEqual(resolved, app.resolve())

    def test_other_app_name_is_ignored(self):
        self.make_app(self.apps_dir, "别的应用.app")
        self.make_app(self.project_dir / "dist", "别的应用.app")
        self.assertIsNone(resolve_app_path(project_dir=self.project_dir))


class BuildPlistTests(_AutostartTestBase):
    def test_fields(self):
        app = self.apps_dir / APP_NAME
        self.assertEqual(
            build_plist(app),
            {
                "Label": AGENT_LABEL,
                "ProgramArguments": ["/usr/bin/open", "-a", str(app)],
                "RunAtLoad": True,
                "KeepAlive": False,
                "LimitLoadToSessionType": "Aqua",
            },
        )

    def test_custom_label(self):
        app = self.apps_dir / APP_NAME
        payload = build_plist(app, label="local.wsgr.custom")
        self.assertEqual(payload["Label"], "local.wsgr.custom")
        self.assertEqual(payload["ProgramArguments"][-1], str(app))

    def test_relative_path_raises_value_error(self):
        for relative in (Path(APP_NAME), Path("dist") / APP_NAME, Path("./x.app")):
            with self.subTest(relative=relative):
                with self.assertRaises(ValueError):
                    build_plist(relative)

    def test_absolute_path_need_not_exist(self):
        app = self.root / "not-created" / APP_NAME
        payload = build_plist(app)
        self.assertEqual(payload["ProgramArguments"][-1], str(app))

    def test_program_arguments_exact(self):
        app = Path("/Applications") / APP_NAME
        payload = build_plist(app)
        self.assertEqual(
            payload["ProgramArguments"],
            ["/usr/bin/open", "-a", "/Applications/远征助手.app"],
        )


class EnableTests(_AutostartTestBase):
    def test_enable_writes_valid_plist(self):
        app = self.make_app(self.root / "custom")
        result = enable(app_path=app, home=self.home)
        self.assertEqual(result, (True, "已开启开机自启"))

        target = self.target_plist()
        self.assertTrue(target.is_file())
        with target.open("rb") as handle:
            loaded = plistlib.load(handle)
        self.assertEqual(loaded, build_plist(app.resolve()))
        self.assertTrue(is_enabled(home=self.home))

    def test_enable_creates_parent_and_leaves_no_temp_files(self):
        app = self.make_app(self.root / "custom")
        self.assertFalse(self.launch_agents_dir().exists())
        self.assertEqual(enable(app_path=app, home=self.home), (True, "已开启开机自启"))
        self.assertTrue(self.launch_agents_dir().is_dir())
        entries = sorted(p.name for p in self.launch_agents_dir().iterdir())
        self.assertEqual(entries, [f"{AGENT_LABEL}.plist"])

    def test_enable_via_project_dir(self):
        app = self.project_app()
        self.assertEqual(
            enable(project_dir=self.project_dir, home=self.home),
            (True, "已开启开机自启"),
        )
        with self.target_plist().open("rb") as handle:
            loaded = plistlib.load(handle)
        self.assertEqual(loaded["ProgramArguments"][-1], str(app.resolve()))
        self.assertTrue(is_enabled(home=self.home))

    def test_enable_missing_app_reports_message_and_writes_nothing(self):
        expected = "未找到 远征助手.app，请先确认已安装到 /Applications/远征助手.app"
        self.assertEqual(enable(home=self.home), (False, expected))
        self.assertFalse(self.target_plist().exists())
        self.assertFalse(self.launch_agents_dir().exists())
        self.assertFalse(is_enabled(home=self.home))

    def test_enable_missing_explicit_falls_back_to_project(self):
        missing = self.root / "nowhere" / APP_NAME
        app = self.project_app()
        self.assertEqual(
            enable(app_path=missing, project_dir=self.project_dir, home=self.home),
            (True, "已开启开机自启"),
        )
        with self.target_plist().open("rb") as handle:
            loaded = plistlib.load(handle)
        self.assertEqual(loaded["ProgramArguments"][-1], str(app.resolve()))

    def test_enable_overwrites_existing_plist(self):
        first = self.make_app(self.root / "first")
        second = self.make_app(self.root / "second")
        enable(app_path=first, home=self.home)
        enable(app_path=second, home=self.home)
        with self.target_plist().open("rb") as handle:
            loaded = plistlib.load(handle)
        self.assertEqual(loaded["ProgramArguments"][-1], str(second.resolve()))
        self.assertEqual(
            sorted(p.name for p in self.launch_agents_dir().iterdir()),
            [f"{AGENT_LABEL}.plist"],
        )

    def test_enable_replaces_corrupted_plist(self):
        self.write_raw(b"not a plist at all")
        self.assertFalse(is_enabled(home=self.home))
        app = self.make_app(self.root / "custom")
        self.assertEqual(enable(app_path=app, home=self.home), (True, "已开启开机自启"))
        self.assertTrue(is_enabled(home=self.home))
        self.assertEqual(
            sorted(p.name for p in self.launch_agents_dir().iterdir()),
            [f"{AGENT_LABEL}.plist"],
        )

    def test_enable_custom_label(self):
        app = self.make_app(self.root / "custom")
        label = "local.wsgr.custom"
        self.assertEqual(
            enable(app_path=app, home=self.home, label=label),
            (True, "已开启开机自启"),
        )
        self.assertTrue(self.target_plist(label).exists())
        self.assertFalse(self.target_plist().exists())
        self.assertTrue(is_enabled(home=self.home, label=label))
        self.assertFalse(is_enabled(home=self.home))

    def test_enable_only_touches_given_home(self):
        other_home = self.root / "other-home"
        other_home.mkdir()
        app = self.make_app(self.root / "custom")
        enable(app_path=app, home=self.home)
        self.assertFalse(plist_path(other_home).exists())
        self.assertFalse(is_enabled(home=other_home))

    def test_enable_write_failure_cleans_temp_file_and_returns_false(self):
        app = self.make_app(self.root / "custom")
        with mock.patch.object(autostart.os, "replace", side_effect=OSError("disk full")):
            ok, message = enable(app_path=app, home=self.home)
        self.assertFalse(ok)
        self.assertIn("开启开机自启失败", message)
        self.assertFalse(self.target_plist().exists())
        self.assertFalse(is_enabled(home=self.home))
        leftovers = list(self.launch_agents_dir().iterdir()) if self.launch_agents_dir().exists() else []
        self.assertEqual(leftovers, [])


class IsEnabledTests(_AutostartTestBase):
    def test_false_when_missing(self):
        self.assertFalse(is_enabled(home=self.home))

    def test_true_for_valid_payload(self):
        self.write_plist(self.valid_payload())
        self.assertTrue(is_enabled(home=self.home))

    def test_false_for_corrupted_files(self):
        self.write_raw(b"this is not a plist")
        self.assertFalse(is_enabled(home=self.home))

    def test_false_for_empty_file(self):
        self.write_raw(b"")
        self.assertFalse(is_enabled(home=self.home))

    def test_false_for_wrong_label(self):
        self.write_plist(self.valid_payload(label="local.wsgr.other"))
        self.assertFalse(is_enabled(home=self.home))
        self.assertFalse(is_enabled(home=self.home, label="local.wsgr.other"))

    def test_false_when_run_at_load_false_or_missing(self):
        payload = self.valid_payload()
        payload["RunAtLoad"] = False
        self.write_plist(payload)
        self.assertFalse(is_enabled(home=self.home))

        payload = self.valid_payload()
        payload.pop("RunAtLoad")
        self.write_plist(payload)
        self.assertFalse(is_enabled(home=self.home))

        payload = self.valid_payload()
        payload["RunAtLoad"] = 0
        self.write_plist(payload)
        self.assertFalse(is_enabled(home=self.home))

    def test_run_at_load_uses_bool_semantics(self):
        payload = self.valid_payload()
        payload["RunAtLoad"] = 1
        self.write_plist(payload)
        self.assertTrue(is_enabled(home=self.home))

        payload = self.valid_payload()
        payload["RunAtLoad"] = "yes"
        self.write_plist(payload)
        self.assertTrue(is_enabled(home=self.home))

    def test_false_when_program_arguments_missing_or_empty_or_not_list(self):
        bad_values = ("missing", [], "open -a app", 123)
        for value in bad_values:
            payload = self.valid_payload()
            if value == "missing":
                payload.pop("ProgramArguments")
            else:
                payload["ProgramArguments"] = value
            with self.subTest(value=value):
                self.write_plist(payload)
                self.assertFalse(is_enabled(home=self.home))

    def test_false_when_root_is_not_dict(self):
        self.write_plist(["Label", AGENT_LABEL, "RunAtLoad", True])
        self.assertFalse(is_enabled(home=self.home))
        with self.target_plist().open("wb") as handle:
            plistlib.dump(AGENT_LABEL, handle)
        self.assertFalse(is_enabled(home=self.home))


class DisableTests(_AutostartTestBase):
    def test_disable_removes_plist(self):
        app = self.make_app(self.root / "custom")
        enable(app_path=app, home=self.home)
        self.assertEqual(disable(home=self.home), (True, "已关闭开机自启"))
        self.assertFalse(self.target_plist().exists())
        self.assertFalse(is_enabled(home=self.home))

    def test_disable_is_idempotent_when_missing(self):
        self.assertEqual(disable(home=self.home), (True, "已关闭开机自启"))
        self.assertEqual(disable(home=self.home), (True, "已关闭开机自启"))
        self.assertFalse(self.target_plist().exists())

    def test_disable_removes_corrupted_plist(self):
        self.write_raw(b"\x00\x01broken")
        self.assertEqual(disable(home=self.home), (True, "已关闭开机自启"))
        self.assertFalse(self.target_plist().exists())

    def test_disable_only_affects_given_label(self):
        app = self.make_app(self.root / "custom")
        custom = "local.wsgr.custom"
        enable(app_path=app, home=self.home)
        enable(app_path=app, home=self.home, label=custom)
        self.assertEqual(disable(home=self.home, label=custom), (True, "已关闭开机自启"))
        self.assertFalse(self.target_plist(custom).exists())
        self.assertTrue(self.target_plist().exists())
        self.assertTrue(is_enabled(home=self.home))
        self.assertFalse(is_enabled(home=self.home, label=custom))


class SetEnabledTests(_AutostartTestBase):
    def test_toggle_roundtrip(self):
        app = self.make_app(self.root / "custom")
        self.assertEqual(
            set_enabled(True, app_path=app, home=self.home),
            (True, "已开启开机自启"),
        )
        self.assertTrue(is_enabled(home=self.home))
        self.assertEqual(
            set_enabled(False, home=self.home),
            (True, "已关闭开机自启"),
        )
        self.assertFalse(is_enabled(home=self.home))
        self.assertEqual(
            set_enabled(False, home=self.home),
            (True, "已关闭开机自启"),
        )
        self.assertEqual(
            set_enabled(True, app_path=app, home=self.home),
            (True, "已开启开机自启"),
        )
        self.assertTrue(is_enabled(home=self.home))

    def test_enable_missing_app_returns_failure(self):
        expected = "未找到 远征助手.app，请先确认已安装到 /Applications/远征助手.app"
        self.assertEqual(set_enabled(True, home=self.home), (False, expected))
        self.assertFalse(is_enabled(home=self.home))

    def test_enable_with_project_dir(self):
        app = self.project_app()
        self.assertEqual(
            set_enabled(True, project_dir=self.project_dir, home=self.home),
            (True, "已开启开机自启"),
        )
        with self.target_plist().open("rb") as handle:
            loaded = plistlib.load(handle)
        self.assertEqual(loaded["ProgramArguments"][-1], str(app.resolve()))


if __name__ == "__main__":
    unittest.main()
