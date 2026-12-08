import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest

from clipagent.appbundle import build_companion_app_bundle, ensure_app_icon_icns
from clipagent.autostart import (
    LAUNCH_AGENT_LABEL,
    disable_autostart,
    enable_autostart,
    is_autostart_enabled,
    launch_agent_plist_path,
)
import tori
import tori.cli


class CompanionAppBundleTests(unittest.TestCase):
    def test_builds_lsuielement_app_bundle_with_companion_assets_and_safe_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_companion_bin = root / "clipagent-companion"
            fake_companion_bin.write_text("#!/bin/sh\necho COMPANION_OK\n", encoding="utf-8")
            fake_companion_bin.chmod(0o755)

            fake_cli_bin = root / "clipagent"
            fake_cli_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_cli_bin.chmod(0o755)

            fake_gif = root / "companion.gif"
            fake_gif.write_bytes(b"GIF89a-test")
            fake_apng = root / "companion.apng"
            fake_apng.write_bytes(b"\x89PNG\r\n\x1a\n-test")

            out_app = root / "Tori.app"
            built = build_companion_app_bundle(
                out_app,
                companion_bin=fake_companion_bin,
                clipagent_bin=fake_cli_bin,
                gif_asset=fake_gif,
                apng_asset=fake_apng,
            )
            self.assertEqual(built, out_app)

            plist_path = out_app / "Contents" / "Info.plist"
            self.assertTrue(plist_path.is_file())
            info = plistlib.loads(plist_path.read_bytes())
            self.assertTrue(info["LSUIElement"])
            self.assertEqual(info["CFBundleDisplayName"], "Tori")
            self.assertEqual(info["CFBundleExecutable"], "Tori")
            self.assertEqual(info["CFBundleIdentifier"], "app.tori.companion")
            self.assertEqual(info["ToriBinPath"], str(fake_cli_bin.resolve()))
            self.assertIn("NSMicrophoneUsageDescription", info)
            self.assertIn("NSSpeechRecognitionUsageDescription", info)

            exec_path = out_app / "Contents" / "MacOS" / "Tori"
            self.assertTrue(exec_path.is_file())
            self.assertTrue(os.access(exec_path, os.X_OK))
            self.assertTrue((out_app / "Contents" / "Resources" / "companion.gif").is_file())
            self.assertTrue((out_app / "Contents" / "Resources" / "companion.apng").is_file())

            # Rebuild over existing bundle and ensure executable still runs cleanly
            fake_companion_bin.write_text("#!/bin/sh\necho COMPANION_REBUILT_OK\n", encoding="utf-8")
            build_companion_app_bundle(
                out_app,
                companion_bin=fake_companion_bin,
                clipagent_bin=fake_cli_bin,
                gif_asset=fake_gif,
                apng_asset=fake_apng,
            )
            proc = subprocess.run([str(exec_path)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0)
            self.assertIn("COMPANION_REBUILT_OK", proc.stdout)

    def test_tori_package_autostart_plist_and_icns_generation(self) -> None:
        self.assertEqual(tori.__version__, "1.5.0")
        self.assertTrue(callable(tori.cli.main))

        repo_root = Path(__file__).resolve().parents[1]
        real_apng = repo_root / "assets" / "companion.apng"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            icns_out = tmp_root / "Tori.icns"
            generated = ensure_app_icon_icns(icns_out, source_png=real_apng)
            self.assertEqual(generated, icns_out)
            self.assertTrue(icns_out.is_file())
            self.assertGreater(icns_out.stat().st_size, 5_000)

            # Verify standalone runtime embedding when clipagent_bin is omitted
            fake_companion_bin = tmp_root / "tori-companion"
            fake_companion_bin.write_text("#!/bin/sh\necho STANDALONE_OK\n", encoding="utf-8")
            fake_companion_bin.chmod(0o755)
            standalone_app = tmp_root / "StandaloneTori.app"
            build_companion_app_bundle(
                standalone_app,
                companion_bin=fake_companion_bin,
                icns_asset=icns_out,
            )
            rt_tori = standalone_app / "Contents" / "Resources" / "runtime" / "bin" / "tori"
            rt_probe = standalone_app / "Contents" / "Resources" / "runtime" / "bin" / "clipprobe"
            self.assertTrue(rt_tori.is_file())
            self.assertTrue(os.access(rt_tori, os.X_OK))
            self.assertTrue(rt_probe.is_file())
            standalone_info = plistlib.loads((standalone_app / "Contents" / "Info.plist").read_bytes())
            self.assertTrue(standalone_info["ToriUseBundledRuntime"])

            fake_home = tmp_root / "home"
            fake_app = tmp_root / "Applications" / "Tori.app"
            fake_app.mkdir(parents=True)
            self.assertFalse(is_autostart_enabled(fake_home))

            plist_file = enable_autostart(fake_app, home=fake_home, run_launchctl=False)
            self.assertEqual(plist_file, launch_agent_plist_path(fake_home))
            self.assertTrue(is_autostart_enabled(fake_home))
            plist_data = plistlib.loads(plist_file.read_bytes())
            self.assertEqual(plist_data["Label"], LAUNCH_AGENT_LABEL)
            self.assertTrue(plist_data["RunAtLoad"])
            self.assertEqual(
                plist_data["ProgramArguments"],
                [str((fake_app.resolve() / "Contents" / "MacOS" / "Tori"))],
            )

            removed = disable_autostart(home=fake_home, run_launchctl=False)
            self.assertTrue(removed)
            self.assertFalse(is_autostart_enabled(fake_home))

    def test_companion_swift_sources_list_includes_modular_autofill_files(self) -> None:
        from clipagent.appbundle import COMPANION_SWIFT_SOURCES

        repo_root = Path(__file__).resolve().parents[1]
        for filename in ("main.swift", "companion.swift", "autofill_engine.swift", "autofill_panel.swift"):
            self.assertIn(filename, COMPANION_SWIFT_SOURCES)
            self.assertTrue((repo_root / "native" / filename).is_file(), f"Missing native/{filename}")

    def test_resolve_codesign_identity_picks_self_signed_tori_local_signing(self) -> None:
        from unittest.mock import patch
        from clipagent.appbundle import resolve_codesign_identity

        class _FakeProc:
            def __init__(self, stdout: str) -> None:
                self.returncode = 0
                self.stdout = stdout

        def _fake_run(cmd, **kwargs):
            if "-v" in cmd:
                return _FakeProc("     0 valid identities found\n")
            return _FakeProc(
                '  1) AAAA1111 "Velo Local Signing" (CSSMERR_TP_NOT_TRUSTED)\n'
                '  2) BBBB2222 "Tori Local Signing" (CSSMERR_TP_NOT_TRUSTED)\n'
            )

        with patch.dict(os.environ, {"TORI_CODESIGN_IDENTITY": ""}, clear=False):
            with patch("clipagent.appbundle.subprocess.run", side_effect=_fake_run):
                self.assertEqual(resolve_codesign_identity(), "Tori Local Signing")


if __name__ == "__main__":
    unittest.main()
