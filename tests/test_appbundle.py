import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest

from clipagent.appbundle import build_companion_app_bundle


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


if __name__ == "__main__":
    unittest.main()
