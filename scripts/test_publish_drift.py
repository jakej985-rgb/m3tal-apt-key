#!/usr/bin/env python3
"""Regression tests for pre-sign publish drift checks."""

import gzip
import os
import shutil
import tempfile
import unittest

import yaml

from ingest_deb import verify_publish_drift


PACKAGES_CONTENT = (
    "Package: monster-lab\n"
    "Version: 1.0.0\n"
    "Architecture: amd64\n"
    "Section: education\n"
    "Priority: optional\n"
    "Maintainer: Test Maintainer <test@example.com>\n"
    "Homepage: https://example.com/monster-lab\n"
    "Description: Test package\n"
    " Long description.\n"
    "Depends: libc6 (>= 2.31)\n"
    "\n"
)


class TestPublishDriftChecks(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="apt_drift_test_")
        self.stage_dists = os.path.join(self.test_dir, "dists", "stable")
        self.bin_dir = os.path.join(self.stage_dists, "main", "binary-amd64")
        self.registry_file = os.path.join(self.test_dir, "registry", "packages.yml")
        self.packages_file = os.path.join(self.bin_dir, "Packages")
        self.packages_gz_file = os.path.join(self.bin_dir, "Packages.gz")
        os.makedirs(self.bin_dir, exist_ok=True)
        os.makedirs(os.path.dirname(self.registry_file), exist_ok=True)
        self.write_registry()
        self.write_index(PACKAGES_CONTENT)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def registry_package(self):
        return {
            "id": "monster-lab",
            "name": "monster-lab",
            "status": "published",
            "supported_architectures": ["amd64"],
            "metadata": {
                "latest_version": "1.0.0",
                "section": "education",
                "priority": "optional",
                "maintainer": "Test Maintainer <test@example.com>",
                "homepage": "https://example.com/monster-lab",
                "description": "Test package\nLong description.",
            },
            "dependencies": {
                "runtime": ["libc6 (>= 2.31)"],
            },
        }

    def write_registry(self, packages=None):
        data = {
            "version": "1.0.0",
            "packages": [self.registry_package()] if packages is None else packages,
        }
        with open(self.registry_file, "w", encoding="utf-8") as registry_file:
            yaml.safe_dump(data, registry_file, sort_keys=False)

    def write_index(self, packages_content, gzip_content=None):
        with open(self.packages_file, "w", encoding="utf-8") as packages_file:
            packages_file.write(packages_content)
        data = packages_content.encode("utf-8") if gzip_content is None else gzip_content
        with open(self.packages_gz_file, "wb") as gzip_file:
            gzip_file.write(gzip.compress(data, mtime=0))

    def assert_drift_error(self, expected_fragment):
        with self.assertRaises(RuntimeError) as context:
            verify_publish_drift(self.test_dir, self.stage_dists)
        self.assertIn(expected_fragment, str(context.exception))

    def test_matching_repository_passes(self):
        verify_publish_drift(self.test_dir, self.stage_dists)

    def test_missing_published_package_from_index(self):
        self.write_index("")
        self.assert_drift_error(
            "monster-lab: published package is missing from the Packages index"
        )

    def test_indexed_package_missing_from_registry(self):
        self.write_registry(packages=[])
        self.assert_drift_error(
            "monster-lab: published package in the Packages index is missing from registry/packages.yml"
        )

    def test_wrong_registry_status_for_indexed_package(self):
        package = self.registry_package()
        package["status"] = "planned"
        self.write_registry(packages=[package])
        self.assert_drift_error(
            "monster-lab: package in the Packages index has registry status 'planned', expected 'published'"
        )

    def test_metadata_mismatches_are_reported(self):
        mismatched_packages = (
            PACKAGES_CONTENT
            .replace("Section: education", "Section: games")
            .replace("Maintainer: Test Maintainer <test@example.com>", "Maintainer: Other <other@example.com>")
            .replace("Homepage: https://example.com/monster-lab\n", "")
            .replace("Description: Test package\n Long description.", "Description: Other package\n Other description.")
            .replace("Depends: libc6 (>= 2.31)", "Depends: libc6 (>= 2.99)")
        )
        self.write_index(mismatched_packages)
        with self.assertRaises(RuntimeError) as context:
            verify_publish_drift(self.test_dir, self.stage_dists)
        message = str(context.exception)
        self.assertIn("monster-lab: registry metadata.section is 'education'", message)
        self.assertIn("monster-lab: registry metadata.maintainer is", message)
        self.assertIn("monster-lab: registry metadata.homepage is", message)
        self.assertIn("monster-lab: registry metadata.description does not match", message)
        self.assertIn("monster-lab: registry dependencies.runtime is", message)

    def test_corrupt_packages_gzip_is_rejected(self):
        with open(self.packages_gz_file, "wb") as gzip_file:
            gzip_file.write(b"not a gzip stream")
        self.assert_drift_error("binary-amd64: failed to verify Packages.gz")

    def test_packages_gzip_content_mismatch_is_rejected(self):
        stale_content = PACKAGES_CONTENT.replace("Version: 1.0.0", "Version: 1.0.1")
        self.write_index(PACKAGES_CONTENT, gzip_content=stale_content.encode("utf-8"))
        self.assert_drift_error(
            "binary-amd64: Packages.gz does not match Packages after decompression"
        )


if __name__ == "__main__":
    unittest.main()
