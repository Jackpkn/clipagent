from pathlib import Path
import subprocess
import tempfile
import unittest


class CompanionBinaryTests(unittest.TestCase):
    def test_compiled_companion_binary_passes_self_test_and_loads_animated_owl(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        bin_path = repo_root / "bin" / "clipagent-companion"
        self.assertTrue(bin_path.is_file(), f"Expected compiled binary at {bin_path}")

        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [str(bin_path), "--self-test", "--state-dir", tmp],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            self.assertIn("COMPANION_SELF_TEST_OK", proc.stdout)
            self.assertTrue((Path(tmp) / "ui_state.json").is_file())


if __name__ == "__main__":
    unittest.main()
