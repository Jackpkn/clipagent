from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shutil

from clipagent.menubar import default_menubar_binary_path


def default_app_bundle_path() -> Path:
    return Path(__file__).resolve().parents[2] / "ClipAgent.app"


def default_clipagent_cli_path() -> Path:
    return Path(__file__).resolve().parents[2] / "bin" / "clipagent"


def build_macos_app_bundle(
    app_path: Path | None = None,
    *,
    menubar_bin: Path | None = None,
    clipagent_bin: Path | None = None,
    version: str = "0.3.1",
) -> Path:
    """Packages ClipAgent as a double-clickable macOS Menu Bar .app bundle (LSUIElement=True)."""
    out_app = (app_path or default_app_bundle_path()).expanduser().resolve()
    src_menubar = (menubar_bin or default_menubar_binary_path()).expanduser().resolve()
    src_cli = (clipagent_bin or default_clipagent_cli_path()).expanduser().resolve()

    if not src_menubar.is_file():
        raise FileNotFoundError(f"Native menubar binary not found at {src_menubar}")

    contents_dir = out_app / "Contents"
    macos_dir = contents_dir / "MacOS"
    resources_dir = contents_dir / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    exec_dest = macos_dir / "ClipAgent"
    exec_dest.unlink(missing_ok=True)
    shutil.copy2(src_menubar, exec_dest)
    os.chmod(exec_dest, 0o755)

    info_plist: dict[str, object] = {
        "CFBundleName": "ClipAgent",
        "CFBundleDisplayName": "ClipAgent",
        "CFBundleIdentifier": "com.clipagent.desktop",
        "CFBundleVersion": version,
        "CFBundleShortVersionString": version,
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "ClipAgent",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "ClipAgentBinPath": str(src_cli),
    }
    (contents_dir / "Info.plist").write_bytes(plistlib.dumps(info_plist, sort_keys=True))
    return out_app
