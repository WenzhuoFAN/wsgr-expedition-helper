"""macOS 开机自启：写入或删除当前用户的 LaunchAgent plist。

不主动调用 launchctl，避免立即重复拉起正在运行的 App；
系统会在下次登录 Aqua 会话时自动加载 ~/Library/LaunchAgents/*.plist。
"""
from __future__ import annotations

import os
import plistlib
import tempfile
from pathlib import Path

AGENT_LABEL = "local.wsgr.expedition-helper"
APP_NAME = "远征助手.app"

# 单独抽出便于测试隔离，不读写宿主机真实的 /Applications。
_APPLICATIONS_DIR = Path("/Applications")


def plist_path(home: Path | None = None, label: str = AGENT_LABEL) -> Path:
    base = Path(home) if home is not None else Path.home()
    return base / "Library" / "LaunchAgents" / f"{label}.plist"


def resolve_app_path(
    project_dir: Path | None = None,
    app_path: Path | None = None,
) -> Path | None:
    if app_path is not None:
        explicit = Path(app_path).expanduser()
        if explicit.exists():
            return explicit.resolve()

    candidates = [_APPLICATIONS_DIR / APP_NAME]
    if project_dir is not None:
        candidates.append(Path(project_dir).expanduser() / "dist" / APP_NAME)

    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return None


def build_plist(app_path: Path, label: str = AGENT_LABEL) -> dict:
    path = Path(app_path)
    if not path.is_absolute():
        raise ValueError(f"App 路径必须是绝对路径：{app_path}")
    return {
        "Label": label,
        "ProgramArguments": ["/usr/bin/open", "-a", str(path)],
        "RunAtLoad": True,
        "KeepAlive": False,
        "LimitLoadToSessionType": "Aqua",
    }


def is_enabled(home: Path | None = None, label: str = AGENT_LABEL) -> bool:
    path = plist_path(home=home, label=label)
    try:
        with path.open("rb") as handle:
            data = plistlib.load(handle)
    except Exception:
        return False

    if not isinstance(data, dict):
        return False
    if data.get("Label") != label:
        return False
    if not bool(data.get("RunAtLoad")):
        return False
    args = data.get("ProgramArguments")
    return isinstance(args, list) and len(args) > 0


def _atomic_write_plist(target: Path, payload: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            plistlib.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def enable(
    app_path: Path | None = None,
    *,
    project_dir: Path | None = None,
    home: Path | None = None,
    label: str = AGENT_LABEL,
) -> tuple[bool, str]:
    resolved = resolve_app_path(project_dir=project_dir, app_path=app_path)
    if resolved is None:
        return False, f"未找到 {APP_NAME}，请先确认已安装到 /Applications/{APP_NAME}"

    target = plist_path(home=home, label=label)
    try:
        payload = build_plist(resolved, label=label)
        _atomic_write_plist(target, payload)
    except (OSError, ValueError, TypeError) as exc:
        return False, f"开启开机自启失败：{exc}"
    return True, "已开启开机自启"


def disable(
    *,
    home: Path | None = None,
    label: str = AGENT_LABEL,
) -> tuple[bool, str]:
    path = plist_path(home=home, label=label)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        return False, f"关闭开机自启失败：{exc}"
    return True, "已关闭开机自启"


def set_enabled(
    enabled: bool,
    *,
    app_path: Path | None = None,
    project_dir: Path | None = None,
    home: Path | None = None,
    label: str = AGENT_LABEL,
) -> tuple[bool, str]:
    if enabled:
        return enable(
            app_path,
            project_dir=project_dir,
            home=home,
            label=label,
        )
    return disable(home=home, label=label)
