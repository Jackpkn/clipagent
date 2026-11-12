from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shutil
import subprocess
from typing import Any

from clipagent.appbundle import build_companion_app_bundle

LAUNCH_AGENT_LABEL = "app.tori.companion"


def launch_agent_plist_path(home: Path | None = None) -> Path:
    base = (home or Path.home()).expanduser()
    return base / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def is_autostart_enabled(home: Path | None = None) -> bool:
    plist_file = launch_agent_plist_path(home)
    if not plist_file.is_file():
        return False
    try:
        payload = plistlib.loads(plist_file.read_bytes())
        return bool(payload.get("RunAtLoad", False))
    except Exception:
        return False


def build_launch_agent_plist(app_bundle: Path) -> dict[str, Any]:
    resolved_app = app_bundle.expanduser().resolve()
    exec_path = resolved_app / "Contents" / "MacOS" / "Tori"
    return {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [str(exec_path)],
        "RunAtLoad": True,
        "KeepAlive": False,
        "ProcessType": "Interactive",
    }


def enable_autostart(
    app_bundle: Path,
    *,
    home: Path | None = None,
    run_launchctl: bool = False,
) -> Path:
    plist_file = launch_agent_plist_path(home)
    plist_file.parent.mkdir(parents=True, exist_ok=True)
    payload = build_launch_agent_plist(app_bundle)
    plist_file.write_bytes(plistlib.dumps(payload))

    if run_launchctl and Path("/bin/launchctl").is_file():
        uid = os.getuid()
        subprocess.run(
            ["/bin/launchctl", "bootout", f"gui/{uid}", str(plist_file)],
            capture_output=True,
            check=False,
        )
        subprocess.run(
            ["/bin/launchctl", "bootstrap", f"gui/{uid}", str(plist_file)],
            capture_output=True,
            check=False,
        )
    return plist_file


def disable_autostart(
    *,
    home: Path | None = None,
    run_launchctl: bool = True,
) -> bool:
    plist_file = launch_agent_plist_path(home)
    existed = plist_file.exists()
    if run_launchctl and existed and Path("/bin/launchctl").is_file():
        uid = os.getuid()
        subprocess.run(
            ["/bin/launchctl", "bootout", f"gui/{uid}", str(plist_file)],
            capture_output=True,
            check=False,
        )
    plist_file.unlink(missing_ok=True)
    return existed


def default_installed_or_local_app(repo_root: Path | None = None) -> Path:
    installed = Path("/Applications/Tori.app")
    if installed.is_dir():
        return installed
    root = repo_root or Path(__file__).resolve().parents[2]
    return root / "Tori.app"


def install_tori_app(
    *,
    dest_dir: Path | None = None,
    enable_login_item: bool = True,
    home: Path | None = None,
    run_launchctl: bool = False,
) -> dict[str, Any]:
    target_dir = (dest_dir or Path("/Applications")).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_app = target_dir / "Tori.app"

    built_local = build_companion_app_bundle()
    if built_local.resolve() != target_app.resolve():
        if target_app.exists():
            shutil.rmtree(target_app)
        shutil.copytree(built_local, target_app, symlinks=True)

    # Sync repo .env to ~/.tori/.env if missing so standalone /Applications/Tori.app stays configured
    repo_env = Path(__file__).resolve().parents[2] / ".env"
    user_tori_env = ((home or Path.home()).expanduser()) / ".tori" / ".env"
    if repo_env.is_file() and not user_tori_env.is_file():
        try:
            user_tori_env.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo_env, user_tori_env)
            os.chmod(user_tori_env, 0o600)
        except OSError:
            pass

    plist_path: Path | None = None
    if enable_login_item:
        plist_path = enable_autostart(
            target_app,
            home=home,
            run_launchctl=run_launchctl,
        )
    return {
        "installed_app": str(target_app),
        "launch_at_login": bool(enable_login_item),
        "launch_agent_plist": str(plist_path) if plist_path else "",
    }


def uninstall_tori_app(
    *,
    dest_dir: Path | None = None,
    home: Path | None = None,
    run_launchctl: bool = True,
) -> dict[str, Any]:
    removed_login = disable_autostart(home=home, run_launchctl=run_launchctl)
    target_app = ((dest_dir or Path("/Applications")).expanduser()) / "Tori.app"
    removed_app = False
    if target_app.exists():
        shutil.rmtree(target_app)
        removed_app = True
    return {
        "removed_app": removed_app,
        "app_path": str(target_app),
        "removed_launch_agent": removed_login,
    }
