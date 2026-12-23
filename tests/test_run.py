"""命令行入口的离线测试：不打开游戏，也不写真正的日志。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import run
except ImportError as exc:
    raise unittest.SkipTest(f"没有运行所需的依赖：{exc}")


class ConfigErrorTests(unittest.TestCase):
    def main(self, text=None):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(run, "setup_logging"), \
                mock.patch.object(run, "cleanup_logs"), self.assertLogs("wsgr", "ERROR") as logs:
            path = Path(folder) / "config.json"
            if text is not None:
                path.write_text(text, encoding="utf-8")
            code = run.main(["--config", str(path), "--once"])
        self.assertEqual(code, run.EXIT_CONFIG)
        return logs.output[0]

    def test_missing_config_says_what_to_do(self):
        self.assertIn("把 config.example.json 复制一份，改名为 config.json", self.main())

    def test_unusable_config_is_reported(self):
        self.assertIn("至少要配置一支远征", self.main("{}"))


if __name__ == "__main__":
    unittest.main()
