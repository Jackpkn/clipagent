from __future__ import annotations

from pathlib import Path
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile

from clipagent import __version__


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


COMPANION_SWIFT_SOURCES: tuple[str, ...] = (
    "main.swift",
    "companion.swift",
    "autofill_engine.swift",
    "autofill_panel.swift",
)


def ensure_companion_binary(bin_path: Path | None = None) -> Path:
    root = project_root()
    target = bin_path or (root / "bin" / "tori-companion")
    swift_srcs = [root / "native" / name for name in COMPANION_SWIFT_SOURCES]
    existing_srcs = [p for p in swift_srcs if p.is_file()]
    if target.is_file():
        if bin_path is not None or not existing_srcs:
            return target
        newest_mtime = max(p.stat().st_mtime for p in existing_srcs)
        if target.stat().st_mtime >= newest_mtime:
            return target
    missing = [str(p) for p in swift_srcs if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"Companion Swift source(s) missing: {', '.join(missing)}")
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
            *[str(p) for p in swift_srcs],
            "-o",
            str(target),
        ],
        check=True,
    )
    target.chmod(0o755)
    return target


def ensure_app_icon_icns(
    icns_path: Path | None = None,
    *,
    source_png: Path | None = None,
) -> Path | None:
    root = project_root()
    src_img = source_png or (root / "assets" / "companion.apng")
    if not src_img.is_file() or src_img.stat().st_size < 1024:
        return None
    target_icns = icns_path or (root / "assets" / "Tori.icns")
    if target_icns.is_file() and target_icns.stat().st_mtime >= src_img.stat().st_mtime:
        return target_icns
    if not Path("/usr/bin/sips").is_file():
        return None

    icns_entries = [
        (b"icp4", 16),
        (b"icp5", 32),
        (b"icp6", 64),
        (b"ic07", 128),
        (b"ic08", 256),
        (b"ic09", 512),
        (b"ic10", 1024),
    ]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            flat_tiff = Path(tmp) / "flat_frame0.tiff"
            sips_flat = subprocess.run(
                [
                    "/usr/bin/sips",
                    "-s",
                    "format",
                    "tiff",
                    str(src_img),
                    "--out",
                    str(flat_tiff),
                ],
                capture_output=True,
                check=False,
            )
            if sips_flat.returncode != 0 or not flat_tiff.is_file():
                return None

            packed_chunks: list[bytes] = []
            for ostype, px in icns_entries:
                png_out = Path(tmp) / f"icon_{px}.png"
                r = subprocess.run(
                    [
                        "/usr/bin/sips",
                        "-s",
                        "format",
                        "png",
                        "-z",
                        str(px),
                        str(px),
                        str(flat_tiff),
                        "--out",
                        str(png_out),
                    ],
                    capture_output=True,
                    check=False,
                )
                if r.returncode != 0 or not png_out.is_file():
                    return None
                png_bytes = png_out.read_bytes()
                packed_chunks.append(ostype + struct.pack(">I", 8 + len(png_bytes)) + png_bytes)

            body = b"".join(packed_chunks)
            target_icns.parent.mkdir(parents=True, exist_ok=True)
            target_icns.write_bytes(b"icns" + struct.pack(">I", 8 + len(body)) + body)
            if target_icns.is_file():
                return target_icns
    except Exception:
        return None
    return None


_PORTABLE_TORI_LAUNCHER = """#!/bin/sh
DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
export PYTHONPATH="$DIR/src${PYTHONPATH:+:$PYTHONPATH}"
for PY in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$PY" ]; then
    exec "$PY" -m tori.cli "$@"
  fi
done
exec python3 -m tori.cli "$@"
"""


def _embed_standalone_runtime(resources_dir: Path, *, root: Path) -> Path:
    runtime_dir = resources_dir / "runtime"
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    rt_bin = runtime_dir / "bin"
    rt_src = runtime_dir / "src"
    rt_bin.mkdir(parents=True, exist_ok=True)
    rt_src.mkdir(parents=True, exist_ok=True)

    for pkg_name in ("clipagent", "tori"):
        src_pkg = root / "src" / pkg_name
        if src_pkg.is_dir():
            shutil.copytree(
                src_pkg,
                rt_src / pkg_name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
            )

    probe_src = ensure_clipprobe_binary()
    if probe_src.is_file():
        probe_dst = rt_bin / "clipprobe"
        shutil.copy2(probe_src, probe_dst)
        probe_dst.chmod(0o755)

    launcher_dst = rt_bin / "tori"
    launcher_dst.write_text(_PORTABLE_TORI_LAUNCHER, encoding="utf-8")
    launcher_dst.chmod(0o755)
    return launcher_dst


def resolve_codesign_identity() -> str:
    """Use a stable local/Developer signing identity when available so macOS TCC survives rebuilds."""
    explicit = (os.environ.get("TORI_CODESIGN_IDENTITY") or "").strip()
    if explicit:
        return explicit
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode == 0:
            names = re.findall(r'"([^"]+)"', proc.stdout or "")
            for preferred in ("Tori Local Signing", "Developer ID Application", "Apple Development"):
                for name in names:
                    if preferred in name:
                        return name
        # Also allow a self-signed "Tori Local Signing" identity imported into login keychain.
        proc_all = subprocess.run(
            ["/usr/bin/security", "find-identity", "-p", "codesigning"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc_all.returncode == 0:
            all_names = re.findall(r'"([^"]+)"', proc_all.stdout or "")
            for name in all_names:
                if "Tori Local Signing" in name:
                    return name
    except Exception:
        pass
    return "-"


def build_companion_app_bundle(
    app_path: Path | None = None,
    *,
    companion_bin: Path | None = None,
    clipagent_bin: Path | None = None,
    gif_asset: Path | None = None,
    apng_asset: Path | None = None,
    icns_asset: Path | None = None,
) -> Path:
    root = project_root()
    out_app = (app_path or (root / "Tori.app")).expanduser()
    if companion_bin is None:
        ensure_clipprobe_binary()
    src_bin = ensure_companion_binary(companion_bin)
    default_cli = root / "bin" / "tori"
    if not default_cli.is_file():
        default_cli = root / "bin" / "clipagent"
    src_gif = gif_asset or (root / "assets" / "companion.gif")
    src_apng = apng_asset or (root / "assets" / "companion.apng")
    src_icns = icns_asset or ensure_app_icon_icns(
        (out_app.parent / "Tori.icns") if apng_asset is not None else None,
        source_png=src_apng,
    )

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

    use_bundled_runtime = clipagent_bin is None
    if use_bundled_runtime:
        cli_bin = _embed_standalone_runtime(resources_dir, root=root).resolve()
    else:
        cli_bin = clipagent_bin.resolve()

    if src_gif.is_file():
        gif_dst = resources_dir / "companion.gif"
        gif_dst.unlink(missing_ok=True)
        shutil.copy2(src_gif, gif_dst)

    if src_apng.is_file():
        apng_dst = resources_dir / "companion.apng"
        apng_dst.unlink(missing_ok=True)
        shutil.copy2(src_apng, apng_dst)

    has_icns = False
    if src_icns is not None and src_icns.is_file():
        icns_dst = resources_dir / "Tori.icns"
        icns_dst.unlink(missing_ok=True)
        shutil.copy2(src_icns, icns_dst)
        has_icns = True

    for extra_name in ("companion_typing.apng", "companion_thinking.apng", "companion_done.apng"):
        extra_src = src_apng.parent / extra_name
        if not extra_src.is_file():
            extra_src = root / "assets" / extra_name
        if extra_src.is_file():
            extra_dst = resources_dir / extra_name
            extra_dst.unlink(missing_ok=True)
            shutil.copy2(extra_src, extra_dst)

    plist_data: dict[str, object] = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": "Tori",
        "CFBundleExecutable": "Tori",
        "CFBundleIdentifier": "app.tori.companion",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "Tori",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": "15",
        "LSMinimumSystemVersion": "14.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Tori uses the microphone for push-to-talk voice commands.",
        "NSSpeechRecognitionUsageDescription": "Tori uses on-device speech recognition to transcribe voice commands.",
        "ToriUseBundledRuntime": use_bundled_runtime,
        "ToriBinPath": str(cli_bin),
        "ClipAgentBinPath": str(cli_bin),
    }
    if has_icns:
        plist_data["CFBundleIconFile"] = "Tori"

    plist_path = contents / "Info.plist"
    plist_path.write_bytes(plistlib.dumps(plist_data))

    if companion_bin is None and Path("/usr/bin/codesign").is_file():
        identity = resolve_codesign_identity()
        nested_probe = resources_dir / "runtime" / "bin" / "clipprobe"
        if nested_probe.is_file():
            subprocess.run(
                ["/usr/bin/codesign", "--force", "--sign", identity, str(nested_probe)],
                capture_output=True,
                check=False,
            )
        signed = subprocess.run(
            ["/usr/bin/codesign", "--force", "--deep", "--sign", identity, str(out_app)],
            capture_output=True,
            check=False,
        )
        if signed.returncode != 0 and identity != "-":
            subprocess.run(
                ["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(out_app)],
                capture_output=True,
                check=False,
            )
    return out_app


def build_companion_dmg(
    dmg_path: Path | None = None,
    *,
    app_bundle: Path | None = None,
) -> Path:
    root = project_root()
    src_app = (app_bundle or build_companion_app_bundle()).expanduser().resolve()
    out_dmg = (dmg_path or (root / "dist" / f"Tori-{__version__}.dmg")).expanduser()
    out_dmg.parent.mkdir(parents=True, exist_ok=True)
    out_dmg.unlink(missing_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        stage_dir = Path(tmp) / "dmg-stage"
        stage_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_app, stage_dir / "Tori.app", symlinks=True)
        (stage_dir / "Applications").symlink_to("/Applications")

        subprocess.run(
            [
                "/usr/bin/hdiutil",
                "create",
                "-volname",
                "Tori",
                "-srcfolder",
                str(stage_dir),
                "-ov",
                "-format",
                "UDZO",
                str(out_dmg),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    return out_dmg
