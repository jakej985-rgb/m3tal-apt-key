#!/usr/bin/env python3
"""Tests for the verify_baseline command line interface."""

import gzip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("verify_baseline.py")
STRUCTURE_FILES = (
    "dists/stable/Release",
    "dists/stable/Release.gpg",
    "dists/stable/InRelease",
    "dists/stable/main/binary-amd64/Packages",
    "dists/stable/main/binary-amd64/Packages.gz",
    "KEY.gpg",
    "public.key",
    "install.sh",
    "index.html",
    ".nojekyll",
)


class TestVerifyBaselineCli(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="verify-baseline-cli-")
        self.repo_root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
        )

    def write_structure(self):
        for rel in STRUCTURE_FILES:
            target = self.repo_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("test\n", encoding="utf-8")
        packages = (self.repo_root / "dists/stable/main/binary-amd64/Packages").read_bytes()
        gz_target = self.repo_root / "dists/stable/main/binary-amd64/Packages.gz"
        gz_target.write_bytes(gzip.compress(packages, mtime=0))

    def test_repo_root_selects_structure_directory(self):
        self.write_structure()
        result = self.run_cli("--repo-root", str(self.repo_root), "--checks", "structure")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Repository root: {self.repo_root.resolve()}", result.stdout)

        (self.repo_root / "public.key").unlink()
        result = self.run_cli("--repo-root", str(self.repo_root), "--checks", "structure")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing required file: public.key", result.stderr)

    def test_checks_runs_only_selected_check(self):
        packages_dir = self.repo_root / "dists/stable/main/binary-amd64"
        packages_dir.mkdir(parents=True)
        packages = b"Package: example\n\n"
        (packages_dir / "Packages").write_bytes(packages)
        (packages_dir / "Packages.gz").write_bytes(gzip.compress(packages, mtime=0))

        result = self.run_cli("--repo-root", str(self.repo_root), "--checks", "gzip")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Packages.gz decompresses byte-for-byte to Packages", result.stdout)
        self.assertNotIn("structural files verified", result.stdout)
        self.assertNotIn("package pool and Packages index consistency", result.stdout)

    def test_rejects_unknown_check_and_missing_repo_root(self):
        result = self.run_cli("--repo-root", str(self.repo_root), "--checks", "unknown")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

        missing = self.repo_root / "does-not-exist"
        result = self.run_cli("--repo-root", str(missing), "--checks", "gzip")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Repository root does not exist", result.stderr)


if __name__ == "__main__":
    unittest.main()
