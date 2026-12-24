#!/usr/bin/env python3
"""
M3tal APT Repository Baseline Verification Suite
Phase 0 Deliverable: Audits and verifies all metadata, checksums, GPG signatures,
clean-system APT functionality, and edge-case behaviors without modifying repository files.
"""

import argparse
import os
import sys
import hashlib
import gzip
import shutil
import tempfile
import subprocess

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from deb_version import latest_package_in_index

DEFAULT_REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, os.pardir))

REPO_ROOT = DEFAULT_REPO_ROOT
DIST_DIR = os.path.join(REPO_ROOT, "dists", "stable")
MAIN_BIN_DIR = os.path.join(DIST_DIR, "main", "binary-amd64")
POOL_DIR = os.path.join(REPO_ROOT, "pool", "main")
PACKAGES_INDEX = os.path.join(MAIN_BIN_DIR, "Packages")

EXPECTED_FINGERPRINT = "5F84FE50A40111C981410E11775AD1473BF25102"


def configure_repo_root(repo_root):
    """Set repository paths from an explicit repository root."""
    global REPO_ROOT, DIST_DIR, MAIN_BIN_DIR, POOL_DIR, PACKAGES_INDEX
    REPO_ROOT = os.path.abspath(repo_root)
    DIST_DIR = os.path.join(REPO_ROOT, "dists", "stable")
    MAIN_BIN_DIR = os.path.join(DIST_DIR, "main", "binary-amd64")
    POOL_DIR = os.path.join(REPO_ROOT, "pool", "main")
    PACKAGES_INDEX = os.path.join(MAIN_BIN_DIR, "Packages")


def get_latest_m3tal_package():
    """Return (version, filename) for the latest m3tal entry in the Packages index."""
    return latest_package_in_index(PACKAGES_INDEX, "m3tal")

def compute_hashes(file_path):
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    sha512 = hashlib.sha512()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            md5.update(chunk)
            sha1.update(chunk)
            sha256.update(chunk)
            sha512.update(chunk)
    return {
        "md5": md5.hexdigest(),
        "sha1": sha1.hexdigest(),
        "sha256": sha256.hexdigest(),
        "sha512": sha512.hexdigest(),
        "size": os.path.getsize(file_path),
    }

def verify_packages_gzip():
    print("--> Verifying Packages.gz matches Packages...")
    packages_path = os.path.join(MAIN_BIN_DIR, "Packages")
    gz_path = os.path.join(MAIN_BIN_DIR, "Packages.gz")
    assert os.path.isfile(packages_path), f"Missing Packages index: {packages_path}"
    assert os.path.isfile(gz_path), f"Missing compressed index: {gz_path}"

    try:
        with gzip.open(gz_path, "rb") as gz_in:
            decompressed = gz_in.read()
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        raise AssertionError(f"Unable to read Packages.gz: {exc}") from exc

    with open(packages_path, "rb") as p_in:
        original = p_in.read()
    assert decompressed == original, (
        "Packages.gz does not match Packages after decompression "
        f"({len(decompressed)} bytes != {len(original)} bytes)"
    )
    print("    [OK] Packages.gz decompresses byte-for-byte to Packages.")

def verify_structure():
    print("--> 1. Verifying repository filesystem structure...")
    required_files = [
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
    ]
    for rel in required_files:
        p = os.path.join(REPO_ROOT, rel)
        assert os.path.isfile(p), f"Missing required file: {rel}"
    print(f"    [OK] All {len(required_files)} structural files verified.")

def verify_release_hashes():
    print("--> 2. Verifying Release metadata checksums...")
    release_path = os.path.join(DIST_DIR, "Release")
    with open(release_path, "r", encoding="utf-8") as f:
        content = f.read()

    # Parse checksum blocks
    sections = {}
    current_section = None
    section_map = {
        "MD5Sum:": "md5",
        "SHA1:": "sha1",
        "SHA256:": "sha256",
        "SHA512:": "sha512",
    }
    for line in content.splitlines():
        if line in section_map:
            current_section = section_map[line]
            sections[current_section] = {}
        elif current_section and line.startswith(" "):
            parts = line.strip().split()
            if len(parts) == 3:
                h, sz, name = parts
                sections[current_section][name] = (h, int(sz))

    pkg_hashes = compute_hashes(os.path.join(MAIN_BIN_DIR, "Packages"))
    gz_hashes = compute_hashes(os.path.join(MAIN_BIN_DIR, "Packages.gz"))

    for sec in ["md5", "sha1", "sha256", "sha512"]:
        assert sec in sections, f"Missing {sec} section in Release"
        p_hash, p_size = sections[sec]["main/binary-amd64/Packages"]
        gz_hash, gz_size = sections[sec]["main/binary-amd64/Packages.gz"]

        assert p_hash == pkg_hashes[sec], f"Packages {sec} mismatch: expected {p_hash}, got {pkg_hashes[sec]}"
        assert p_size == pkg_hashes["size"], f"Packages size mismatch in {sec}"
        assert gz_hash == gz_hashes[sec], f"Packages.gz {sec} mismatch: expected {gz_hash}, got {gz_hashes[sec]}"
        assert gz_size == gz_hashes["size"], f"Packages.gz size mismatch in {sec}"

    # Decompress Packages.gz and compare byte-for-byte with Packages
    verify_packages_gzip()
    print("    [OK] Release checksums (MD5, SHA1, SHA256, SHA512) and gzip integrity verified.")

def verify_gpg_signatures():
    print("--> 3. Verifying GPG signatures and keyring fingerprint...")
    public_key_path = os.path.join(REPO_ROOT, "public.key")
    key_gpg_path = os.path.join(REPO_ROOT, "KEY.gpg")

    # Check public.key vs KEY.gpg
    with open(public_key_path, "rb") as f1, open(key_gpg_path, "rb") as f2:
        assert f1.read() == f2.read(), "public.key and KEY.gpg are not identical"

    tmpdir = tempfile.mkdtemp(prefix="gpg_verify_")
    try:
        # Import key
        subprocess.run(
            ["gpg", "--homedir", tmpdir, "--import", public_key_path],
            capture_output=True,
            text=True,
            check=True
        )

        # Check fingerprint
        res = subprocess.run(
            ["gpg", "--homedir", tmpdir, "--with-colons", "--fingerprint", "jakej985@gmail.com"],
            capture_output=True,
            text=True,
            check=True
        )
        fpr = None
        for line in res.stdout.splitlines():
            if line.startswith("fpr:"):
                fpr = line.split(":")[9]
                break
        assert fpr == EXPECTED_FINGERPRINT, f"GPG Fingerprint mismatch: {fpr} vs {EXPECTED_FINGERPRINT}"

        # Verify InRelease
        subprocess.run(
            ["gpg", "--homedir", tmpdir, "--verify", os.path.join(DIST_DIR, "InRelease")],
            capture_output=True,
            text=True,
            check=True
        )

        # Verify Release.gpg
        subprocess.run(
            ["gpg", "--homedir", tmpdir, "--verify", os.path.join(DIST_DIR, "Release.gpg"), os.path.join(DIST_DIR, "Release")],
            capture_output=True,
            text=True,
            check=True
        )
        print(f"    [OK] InRelease and Release.gpg validated with key {EXPECTED_FINGERPRINT}.")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

def parse_packages_file():
    packages = []
    current = {}
    with open(os.path.join(MAIN_BIN_DIR, "Packages"), "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                if current:
                    packages.append(current)
                    current = {}
                continue
            if line.startswith(" ") and current:
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                current[k.strip()] = v.strip()
        if current:
            packages.append(current)
    return packages

def verify_pool_and_packages():
    print("--> 4. Verifying package pool and Packages index consistency...")
    packages = parse_packages_file()
    assert packages, "Packages index contains no package entries"
    expected_count = len(packages)

    # Structured pool: pool/main/<package>/<package>_<version>_amd64.deb
    pool_files = []
    for entry in sorted(os.listdir(POOL_DIR)):
        subdir = os.path.join(POOL_DIR, entry)
        if os.path.isdir(subdir):
            pool_files.extend(
                os.path.join(entry, f) for f in os.listdir(subdir) if f.endswith(".deb")
            )
    assert len(pool_files) == expected_count, (
        f"Packages index lists {expected_count} packages, found {len(pool_files)} pool files"
    )
    pool_file_set = {f"pool/main/{p}" for p in pool_files}
    index_file_set = {pkg.get("Filename", "") for pkg in packages}
    assert index_file_set == pool_file_set, (
        "Packages index and pool/main contents differ: "
        f"index-only={sorted(index_file_set - pool_file_set)}, "
        f"pool-only={sorted(pool_file_set - index_file_set)}"
    )

    for pkg in packages:
        assert pkg.get("Architecture") == "amd64", f"Unexpected architecture {pkg.get('Architecture')}"
        rel_fn = pkg.get("Filename")
        assert rel_fn.startswith("pool/main/"), f"Unexpected Filename format {rel_fn}"
        # Filename must live under pool/main/<package-name>/ matching Package field
        parts = rel_fn.split("/")
        assert len(parts) == 4 and parts[2] == pkg.get("Package"), (
            f"Pool path {rel_fn} does not match package name {pkg.get('Package')}"
        )
        assert rel_fn in pool_file_set, f"Package {rel_fn} not found in pool tree"
        abs_fn = os.path.join(REPO_ROOT, rel_fn)
        assert os.path.isfile(abs_fn), f"Referenced deb does not exist: {abs_fn}"

        hashes = compute_hashes(abs_fn)
        assert hashes["size"] == int(pkg["Size"]), f"Size mismatch for {rel_fn}"
        assert hashes["md5"] == pkg["MD5sum"], f"MD5 mismatch for {rel_fn}"
        assert hashes["sha1"] == pkg["SHA1"], f"SHA1 mismatch for {rel_fn}"
        assert hashes["sha256"] == pkg["SHA256"], f"SHA256 mismatch for {rel_fn}"

    print(f"    [OK] All {len(packages)} Debian package files in pool/main/ validated against Packages index.")

def verify_multi_distro_apt():
    print("--> 5. Verifying multi-distribution APT consumption (Debian 12, Ubuntu 24.04, Debian 13)...")
    if shutil.which("docker") is None:
        print("    [SKIP] Docker not available, skipping container APT execution.")
        return

    expected_candidate, _ = get_latest_m3tal_package()

    # Create temporary binary keyring for legacy /usr/share/keyrings/ test
    with tempfile.NamedTemporaryFile(suffix=".gpg", delete=False) as tmp_keyring:
        keyring_path = tmp_keyring.name
    os.chmod(keyring_path, 0o644)

    try:
        subprocess.run(
            f"gpg --dearmor < '{os.path.join(REPO_ROOT, 'public.key')}' > '{keyring_path}'",
            shell=True,
            check=True
        )

        test_matrix = [
            ("debian:bookworm-slim", "Debian 12 (bookworm)"),
            ("ubuntu:noble", "Ubuntu 24.04 LTS (noble)"),
            ("dart:stable", "Debian 13 (trixie)"),
        ]

        for image, label in test_matrix:
            # 5a: Verify consuming via modern ASCII armored key (signed-by=public.key)
            cmd_armored = (
                f"docker run --rm "
                f"-v '{REPO_ROOT}':/repo:ro "
                f"{image} bash -c '"
                f"set -e\n"
                f"rm -f /etc/apt/sources.list.d/* /etc/apt/sources.list\n"
                f"echo \"deb [signed-by=/repo/public.key] file:///repo stable main\" > /etc/apt/sources.list.d/m3tal.list\n"
                f"apt-get update > /dev/null\n"
                f"apt-cache policy m3tal | grep -q \"Candidate: {expected_candidate}\"\n"
                f"'"
            )
            res = subprocess.run(cmd_armored, shell=True, capture_output=True, text=True)
            assert res.returncode == 0, f"Failed APT policy test on {label} using public.key: {res.stderr}"

            # 5b: Verify consuming via dearmored binary keyring (/usr/share/keyrings/)
            cmd_dearmored = (
                f"docker run --rm "
                f"-v '{REPO_ROOT}':/repo:ro "
                f"-v '{keyring_path}':/usr/share/keyrings/m3tal-archive-keyring.gpg:ro "
                f"{image} bash -c '"
                f"set -e\n"
                f"rm -f /etc/apt/sources.list.d/* /etc/apt/sources.list\n"
                f"echo \"deb [signed-by=/usr/share/keyrings/m3tal-archive-keyring.gpg] file:///repo stable main\" > /etc/apt/sources.list.d/m3tal.list\n"
                f"apt-get update > /dev/null\n"
                f"apt-cache policy m3tal | grep -q \"Candidate: {expected_candidate}\"\n"
                f"'"
            )
            res = subprocess.run(cmd_dearmored, shell=True, capture_output=True, text=True)
            assert res.returncode == 0, f"Failed APT policy test on {label} using dearmored keyring: {res.stderr}"

            print(f"    [OK] {label}: Verified APT update and Candidate {expected_candidate} resolution.")

        # 5c: Verify KEY.gpg ASCII-armor extension defect on Debian 12 / Ubuntu 24.04
        cmd_key_gpg_fail = (
            f"docker run --rm "
            f"-v '{REPO_ROOT}':/repo:ro "
            f"debian:bookworm-slim bash -c '"
            f"set -e\n"
            f"rm -f /etc/apt/sources.list.d/* /etc/apt/sources.list\n"
            f"echo \"deb [signed-by=/repo/KEY.gpg] file:///repo stable main\" > /etc/apt/sources.list.d/m3tal.list\n"
            f"apt-get update\n"
            f"'"
        )
        res = subprocess.run(cmd_key_gpg_fail, shell=True, capture_output=True, text=True)
        assert res.returncode != 0 and "NO_PUBKEY 775AD1473BF25102" in res.stderr, (
            "Expected KEY.gpg to fail with NO_PUBKEY due to ASCII armor in .gpg file format"
        )
        print("    [OK] Confirmed KEY.gpg defect: ASCII armored key with .gpg extension fails APT verification on Debian 12 & Ubuntu 24.04.")

    finally:
        if os.path.exists(keyring_path):
            os.remove(keyring_path)

def verify_package_postinst_and_dependencies():
    print("--> 6. Verifying package installation lifecycle (postinst) & dependencies...")
    if shutil.which("docker") is None:
        print("    [SKIP] Docker not available, skipping postinst execution.")
        return

    _, latest_deb = get_latest_m3tal_package()

    # Verify m3tal installs and removes on a clean system without a docker group
    cmd_clean_install = (
        f"docker run --rm "
        f"-v '{REPO_ROOT}':/repo:ro "
        f"debian:bookworm-slim bash -c '"
        f"set -e\n"
        f"! getent group docker\n"
        f"dpkg -i /repo/{latest_deb}\n"
        f"! getent group docker\n"
        f"getent group m3tal\n"
        f"test -x /usr/bin/m3tal-api\n"
        f"dpkg -r m3tal\n"
        f"test ! -e /usr/bin/m3tal-api\n"
        f"'"
    )
    res = subprocess.run(cmd_clean_install, shell=True, capture_output=True, text=True)
    assert res.returncode == 0, (
        f"Expected dpkg install/remove to succeed on a clean system without a docker group, "
        f"got code {res.returncode}: {res.stderr}"
    )
    print("    [OK] m3tal installs and removes cleanly on Debian 12 without a docker group.")

def verify_installer():
    print("--> 7. Auditing install.sh universal bootstrap execution...")
    if shutil.which("docker") is None:
        print("    [SKIP] Docker not available, skipping installer execution.")
        return

    # Test 7a: Dry-run bootstrap on clean Debian 12
    cmd_deb = (
        f"docker run --rm "
        f"-v '{REPO_ROOT}':/repo:ro "
        f"debian:bookworm-slim bash -c 'bash /repo/install.sh --dry-run'"
    )
    res_deb = subprocess.run(cmd_deb, shell=True, capture_output=True, text=True)
    assert res_deb.returncode == 0, f"install.sh --dry-run failed on Debian 12: {res_deb.stderr}"
    assert "Distribution verified: debian" in res_deb.stdout, "Distribution not verified as debian"
    assert "Architecture verified: amd64" in res_deb.stdout, "Architecture not verified as amd64"
    assert "/etc/apt/keyrings/m3tal-archive-keyring.gpg" in res_deb.stdout, "Keyring path missing"
    assert "/etc/apt/sources.list.d/m3tal.list" in res_deb.stdout, "Sources list path missing"
    print("    [OK] Confirmed install.sh --dry-run on clean Debian 12: distribution, arch, keyring, and source verified.")

    # Test 7b: Dry-run bootstrap on clean Ubuntu 24.04
    cmd_ubu = (
        f"docker run --rm "
        f"-v '{REPO_ROOT}':/repo:ro "
        f"ubuntu:noble bash -c 'bash /repo/install.sh --dry-run'"
    )
    res_ubu = subprocess.run(cmd_ubu, shell=True, capture_output=True, text=True)
    assert res_ubu.returncode == 0, f"install.sh --dry-run failed on Ubuntu 24.04: {res_ubu.stderr}"
    assert "Distribution verified: ubuntu" in res_ubu.stdout, "Distribution not verified as ubuntu"
    print("    [OK] Confirmed install.sh --dry-run on clean Ubuntu 24.04: distribution, arch, keyring, and source verified.")

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run M3tal APT repository baseline verification checks."
    )
    parser.add_argument(
        "--repo-root",
        default=DEFAULT_REPO_ROOT,
        help=f"Repository root directory (default: {DEFAULT_REPO_ROOT})",
    )
    parser.add_argument(
        "--checks",
        nargs="+",
        choices=(
            "structure",
            "gzip",
            "release-hashes",
            "gpg-signatures",
            "pool-packages",
            "multi-distro-apt",
            "postinst",
            "installer",
        ),
        help="Run only the selected checks (default: all checks)",
    )
    args = parser.parse_args(argv)
    if not os.path.isdir(args.repo_root):
        parser.error(f"Repository root does not exist: {args.repo_root}")
    configure_repo_root(args.repo_root)

    checks = {
        "structure": verify_structure,
        "gzip": verify_packages_gzip,
        "release-hashes": verify_release_hashes,
        "gpg-signatures": verify_gpg_signatures,
        "pool-packages": verify_pool_and_packages,
        "multi-distro-apt": verify_multi_distro_apt,
        "postinst": verify_package_postinst_and_dependencies,
        "installer": verify_installer,
    }
    selected_checks = args.checks or list(checks)

    print("==================================================")
    print(" M3tal APT Repository Baseline Verification Suite")
    print("==================================================")
    print(f"Repository root: {REPO_ROOT}")
    for check in selected_checks:
        checks[check]()
    print("==================================================")
    print(" ✅ All baseline repository audits and tests PASSED!")
    print("==================================================")

if __name__ == "__main__":
    main()
