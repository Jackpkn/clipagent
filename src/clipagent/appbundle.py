from __future__ import annotations

from pathlib import Path
import plistlib
import shutil
import subprocess


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def ensure_clipprobe_binary(bin_path: Path | None = None) -> Path:
    root = project_root()
    target = bin_path or (root / "bin" / "clipprobe")
    swift_src = root / "native" / "clipprobe.swift"
    if target.is_file():
        if bin_path is not None or not swift_src.is_file():
            return target
        if target.stat().st_mtime >= swift_src.stat().st_mtime:
            return target
    if not swift_src.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    subprocess.run(
        [
            "/usr/bin/swiftc",
            "-O",
            "-target",
            "arm64-apple-macos14.0",
            "-module-cache-path",
            "/tmp/swift-module-cache",
            str(swift_src),
            "-o",
            str(target),
        ],
        check=True,
    )
    target.chmod(0o755)
    return target


def ensure_companion_binary(bin_path: Path | None = None) -> Path:
    root = project_root()
    target = bin_path or (root / "bin" / "clipagent-companion")
    swift_src = root / "native" / "companion.swift"
    if target.is_file():
        if bin_path is not None or not swift_src.is_file():
            return target
        if target.stat().st_mtime >= swift_src.stat().st_mtime:
            return target
    if not swift_src.is_file():
        raise FileNotFoundError(f"Companion binary missing and {swift_src} not found.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    subprocess.run(
        [
            "/usr/bin/swiftc",
            "-O",
            "-target",
            "arm64-apple-macos14.0",
            "-module-cache-path",
            "/tmp/swift-module-cache",
            str(swift_src),
            "-o",
            str(target),
        ],
        check=True,
    )
    target.chmod(0o755)
    return target


def build_companion_app_bundle(
    app_path: Path | None = None,
    *,
    companion_bin: Path | None = None,
    clipagent_bin: Path | None = None,
    gif_asset: Path | None = None,
    apng_asset: Path | None = None,
) -> Path:
    root = project_root()
    out_app = (app_path or (root / "Tori.app")).expanduser()
    if companion_bin is None:
        ensure_clipprobe_binary()
    src_bin = ensure_companion_binary(companion_bin)
    default_cli = root / "bin" / "tori"
    if not default_cli.is_file():
        default_cli = root / "bin" / "clipagent"
    cli_bin = (clipagent_bin or default_cli).resolve()
    src_gif = gif_asset or (root / "assets" / "companion.gif")
    src_apng = apng_asset or (root / "assets" / "companion.apng")

    contents = out_app / "Contents"
    macos_dir = contents / "MacOS"
    resources_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    # Unlink before copying Mach-O binary so macOS arm64 cs_blob cache never sends SIGKILL (-9).
    exec_dst = macos_dir / "Tori"
    exec_dst.unlink(missing_ok=True)
    shutil.copy2(src_bin, exec_dst)
    exec_dst.chmod(0o755)

    if src_gif.is_file():
        gif_dst = resources_dir / "companion.gif"
        gif_dst.unlink(missing_ok=True)
        shutil.copy2(src_gif, gif_dst)

    if src_apng.is_file():
        apng_dst = resources_dir / "companion.apng"
        apng_dst.unlink(missing_ok=True)
        shutil.copy2(src_apng, apng_dst)

    for extra_name in ("companion_typing.apng", "companion_thinking.apng", "companion_done.apng"):
        extra_src = src_apng.parent / extra_name
        if not extra_src.is_file():
            extra_src = root / "assets" / extra_name
        if extra_src.is_file():
            extra_dst = resources_dir / extra_name
            extra_dst.unlink(missing_ok=True)
            shutil.copy2(extra_src, extra_dst)

    plist_data = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": "Tori",
        "CFBundleExecutable": "Tori",
        "CFBundleIdentifier": "app.tori.companion",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "Tori",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "5.0.0",
        "CFBundleVersion": "5",
        "LSMinimumSystemVersion": "14.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Tori uses the microphone for push-to-talk voice commands.",
        "NSSpeechRecognitionUsageDescription": "Tori uses on-device speech recognition to transcribe voice commands.",
        "ToriBinPath": str(cli_bin),
        "ClipAgentBinPath": str(cli_bin),
    }
    plist_path = contents / "Info.plist"
    plist_path.write_bytes(plistlib.dumps(plist_data))
    return out_app
