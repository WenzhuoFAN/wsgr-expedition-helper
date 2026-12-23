"""战舰少女R 远征自动收取 / 再派遣（命令行版；图形界面见 gui.py）。

用法：
  python run.py                    按 config.json 运行（schedule.mode: always=永久 / windows=时段）
  python run.py --forever          永久运行（忽略配置里的时段）
  python run.py --windows 08:00-12:00,22:00-02:00   只在这些时段运行
  python run.py --once             只处理一轮就退出
  python run.py --dry-run          演练：只识别、打印将要点击的位置，不点击
按 Ctrl+C 停止。
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from wsgr_bot.retention import (
    DEFAULT_RETENTION_HOURS,
    RetentionFileHandler,
    cleanup_logs,
    load_retention_hours,
)
from wsgr_bot.runner import EXIT_CONFIG, Runner, load_config
from wsgr_bot.schedule import Schedule, ScheduleError, parse_windows

BASE = Path(__file__).resolve().parent
log = logging.getLogger("wsgr")


def setup_logging(base: Path = BASE, retention_hours: float = DEFAULT_RETENTION_HOURS):
    (base / "logs").mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(sys.stdout),
              RetentionFileHandler(base / "logs" / "wsgr.log", max_age_hours=retention_hours)):
        h.setFormatter(fmt)
        root.addHandler(h)


def build_schedule(cfg: dict, forever: bool, windows: str | None) -> Schedule:
    if forever:
        return Schedule(None)
    if windows is not None:
        specs = [s for s in windows.split(",") if s.strip()]
        if not specs:
            raise ScheduleError("--windows 至少要给一个时段")
        return Schedule(parse_windows(specs))
    return Schedule.from_config(cfg.get("schedule", {}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(BASE / "config.json"))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--forever", action="store_true", help="永久运行")
    g.add_argument("--windows", help="运行时段，逗号分隔，如 08:00-12:00,22:00-02:00")
    ap.add_argument("--once", action="store_true", help="只运行一轮")
    ap.add_argument("--dry-run", action="store_true", help="演练模式，不点击")
    args = ap.parse_args(argv)

    retention_hours = load_retention_hours(Path(args.config))
    setup_logging(BASE, retention_hours)
    cleanup_logs(BASE, retention_hours)
    try:
        cfg = load_config(args.config)
        cfg["_base_dir"] = str(BASE)
        runner = Runner(cfg, build_schedule(cfg, args.forever, args.windows),
                        dry_run=args.dry_run, once=args.once)
    except FileNotFoundError:
        log.error("找不到配置文件 %s。第一次使用时，把 config.example.json 复制一份，改名为 config.json。", args.config)
        return EXIT_CONFIG
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.error("配置错误：%s", e)
        return EXIT_CONFIG
    try:
        return runner.run()
    except KeyboardInterrupt:
        runner.stop()
        log.info("已停止。")
        return 0


if __name__ == "__main__":
    sys.exit(main())
