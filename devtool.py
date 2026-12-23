"""窗口调试工具。check 只读权限，shot 只截图，click 执行一次点击并检查画面变化。"""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
import time

import cv2

from wsgr_bot import inputs, permissions
from wsgr_bot.ocr import recognize
from wsgr_bot.window import CaptureError, capture, find_game_window, verify_target

BUNDLE = "com.moefantasy.zhanjianshaonv"
OUT = Path(__file__).resolve().parent / "tmp"


def _output(name: str) -> Path:
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError("请使用文件名，不要包含目录。")
    dest = OUT / f"{name}.png"
    if dest.is_symlink():
        raise ValueError("不能覆盖符号链接。")
    return dest


def _window():
    win = find_game_window(BUNDLE)
    if win is None:
        raise CaptureError("未找到游戏窗口，请确认游戏已打开且没有最小化。")
    return win


def _save(img, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(dest), img):
        raise CaptureError("无法保存截图，请检查目录和磁盘空间。")
    for t in recognize(img):
        print(f"{t.text!r:24} {t.conf:.2f} ({t.x:.0f},{t.y:.0f})")


def shot(name="shot"):
    dest = _output(name)
    permissions.require(permissions.screen_status())
    win = _window()
    img, scale = capture(win)
    _save(img, dest)
    return win, scale


def _restore(pid, previous, original, target):
    """恢复失败时保留最初的错误。用户接管后不改动光标或前台。"""
    try:
        if inputs.frontmost_pid() != pid:
            return
        current = inputs.cursor_pos()
        at_start = inputs.near(current, original)
        if not at_start and (target is None or not inputs.near(current, target)):
            return
    except Exception as exc:
        print(f"未能核实前台和光标，跳过恢复。{exc}", file=sys.stderr)
        return
    if not at_start:
        try:
            inputs.move(*original)
        except Exception as exc:
            print(f"未能恢复光标。{exc}", file=sys.stderr)
    if previous != pid:
        try:
            if inputs.frontmost_pid() == pid:
                inputs.activate_pid(previous)
        except Exception as exc:
            print(f"未能恢复前台应用。{exc}", file=sys.stderr)


def click(px: float, py: float, name="after"):
    dest = _output(name)
    permissions.require(permissions.screen_status() | permissions.input_status())
    win = _window()
    before, scale = capture(win)
    height, width = before.shape[:2]
    if not (0 <= px < width and 0 <= py < height):
        raise ValueError(f"坐标不在截图范围内（{width} × {height}）。")
    if not math.isfinite(scale) or scale <= 0 or max(abs(win.width * scale - width),
                                                   abs(win.height * scale - height)) > 2:
        raise CaptureError("窗口与截图比例不一致，请重新截图。")
    x, y = win.x + px / scale, win.y + py / scale

    def check_target():
        if inputs.frontmost_pid() != win.pid:
            raise CaptureError("目标应用未处于前台，已取消点击。")
        verify_target(win, x, y)

    previous = inputs.frontmost_pid()
    original = inputs.cursor_pos()
    attempted = False
    try:
        if previous != win.pid:
            inputs.activate_pid(win.pid)
        check_target()
        attempted = True
        inputs.click(x, y, jitter=0, before_down=check_target)
        time.sleep(0.2)
    finally:
        _restore(win.pid, previous, original, (x, y) if attempted else None)

    time.sleep(1.5)
    if _window() != win:
        raise CaptureError("点击后窗口发生变化，未确认操作结果，请重新截图。")
    after, _ = capture(win)
    _save(after, dest)
    if before.shape != after.shape or cv2.norm(before, after, cv2.NORM_INF) == 0:
        raise CaptureError("未确认点击生效，已停止，不会自动重试。")
    print("画面发生变化，请根据截图或识别结果核对目标状态。")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="只读权限，不截图、不移动鼠标")
    commands.add_parser("shot", help="保存窗口截图并识别文字").add_argument("name", nargs="?", default="shot")
    action = commands.add_parser("click", help="按截图像素坐标点击一次")
    action.add_argument("x", type=float)
    action.add_argument("y", type=float)
    action.add_argument("name", nargs="?", default="after")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            status = permissions.screen_status() | permissions.input_status()
            permissions.require(status, include_all=True)
            print("当前脚本进程  " + permissions.describe(status))
        elif args.command == "shot":
            shot(args.name)
        else:
            click(args.x, args.y, args.name)
    except (RuntimeError, ValueError, OSError, cv2.error) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
