#!/usr/bin/env python3
"""
M3tal Central Deb Package Ingestion & Publishing CLI
Enables any M3tal ecosystem application (like Monster Lab) to publish and synchronize
its Debian packages into the central m3tal-apt-key repository.

Supports:
  1. Local .deb file ingestion:      ingest_deb.py /path/to/app.deb
  2. Local repo ingestion:           ingest_deb.py --from-repo /path/to/app-repo
  3. Remote URL ingestion:           ingest_deb.py --url https://github.com/.../app.deb
"""

import os
import sys
import shutil
import gzip
import urllib.request
import tempfile
import argparse
import subprocess
import re
import yaml
from typing import Optional, Dict, Any, List

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

SCRIPT_DIR = os.path.join(REPO_ROOT, "scripts")
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from publish_package import AptPublisher, compute_file_digests
from validate_package import validate_debian_package, extract_control_from_deb
from deb_version import compare_debian_versions
from verify_registry_docs import (
    DOC_TABLE_SPECS,
    load_registry,
    normalize_multiline,
    parse_dependencies,
    sync_doc_table,
    verify_doc_table,
    verify_registry_versions,
)

DEFAULT_KEY_FINGERPRINT = "5F84FE50A40111C981410E11775AD1473BF25102"


def find_default_signing_key() -> Optional[str]:
    """Check if default signing key exists in gpg keyring."""
    gpg_bin = shutil.which("gpg")
    if not gpg_bin:
        return None
    res = subprocess.run([gpg_bin, "--list-secret-keys", "--with-colons"], capture_output=True, text=True)
    if res.returncode == 0:
        if DEFAULT_KEY_FINGERPRINT in res.stdout:
            return DEFAULT_KEY_FINGERPRINT
        # Check any secret key
        for line in res.stdout.splitlines():
            if line.startswith("fpr:"):
                parts = line.split(":")
                if len(parts) > 9 and parts[9]:
                    return parts[9]
    return None


def refresh_registry_metadata(pkg: Dict[str, Any], control_fields: Dict[str, str]) -> None:
    """Refresh registry metadata and dependencies from .deb control fields."""
    metadata = pkg.setdefault("metadata", {})
    for key, field in (
        ("section", "Section"),
        ("priority", "Priority"),
        ("maintainer", "Maintainer"),
    ):
        if field in control_fields:
            metadata[key] = control_fields[field]

    homepage = control_fields.get("Homepage")
    if homepage:
        metadata["homepage"] = homepage
    else:
        metadata.pop("homepage", None)

    if "Description" in control_fields:
        metadata["description"] = normalize_multiline(control_fields["Description"])

    dependencies = pkg.setdefault("dependencies", {})
    for category, field in (
        ("runtime", "Depends"),
        ("recommends", "Recommends"),
        ("suggests", "Suggests"),
    ):
        values = parse_dependencies(control_fields.get(field))
        if values:
            dependencies[category] = values
        else:
            dependencies.pop(category, None)
    if not dependencies:
        pkg.pop("dependencies", None)


def update_registry_manifest(
    package_name: str,
    new_version: str,
    pool_path: str,
    repo_dir: str = REPO_ROOT,
    control_fields: Optional[Dict[str, str]] = None,
):
    """Update registry/packages.yml with published version, status, and metadata."""
    registry_path = os.path.join(repo_dir, "registry", "packages.yml")
    if not os.path.exists(registry_path):
        return

    with open(registry_path, "r", encoding="utf-8") as f:
        registry = yaml.safe_load(f) or {}

    updated = False
    packages = registry.get("packages", [])
    for pkg in packages:
        # Match by id or package name
        if pkg.get("id") == package_name or pkg.get("name") == package_name:
            metadata = pkg.setdefault("metadata", {})
            curr_ver = metadata.get("latest_version")
            curr_status = pkg.get("status")
            is_upgrade = not curr_ver or compare_debian_versions(new_version, curr_ver) >= 0
            is_not_published = curr_status != "published"
            if is_upgrade or is_not_published:
                if is_upgrade:
                    metadata["latest_version"] = new_version
                pkg["status"] = "published"
                publication = pkg.setdefault("publication", {})
                publication["pool_path"] = os.path.dirname(pool_path)
                if control_fields is not None:
                    refresh_registry_metadata(pkg, control_fields)
                updated = True
                print(f"--> [REGISTRY] Updated registry entry for '{package_name}' to v{metadata['latest_version']} (status: published)")
            break

    if updated:
        with open(registry_path, "w", encoding="utf-8") as f:
            yaml.dump(registry, f, sort_keys=False, default_flow_style=False, allow_unicode=True)


def sync_doc_tables_for_package(package_name: str, repo_dir: str = REPO_ROOT) -> List[str]:
    """Update documentation package tables for a single ingested package from registry/packages.yml."""
    registry_path = os.path.join(repo_dir, "registry", "packages.yml")
    if not os.path.isfile(registry_path):
        return []

    packages = load_registry(registry_path)
    target_pkg = next(
        (pkg for pkg in packages if pkg.get("id") == package_name or pkg.get("name") == package_name),
        None,
    )
    if target_pkg is None:
        return []

    updated_docs: List[str] = []
    for spec in DOC_TABLE_SPECS:
        if sync_doc_table(target_pkg, repo_dir, spec):
            updated_docs.append(spec["path"])
            print(f"--> [DOCS] Synced {spec['path']} row for '{package_name}'")
    return updated_docs


def verify_publish_drift(repo_dir: str, stage_dists: str, check_registry: bool = True) -> None:
    """Verify registry, generated Packages metadata, docs tables, and Packages.gz before signing."""
    errors: List[str] = []
    packages = load_registry(os.path.join(repo_dir, "registry", "packages.yml")) if check_registry else []
    discovered = False

    for component in sorted(os.listdir(stage_dists)):
        component_path = os.path.join(stage_dists, component)
        if not os.path.isdir(component_path):
            continue
        for entry in sorted(os.listdir(component_path)):
            if not entry.startswith("binary-"):
                continue
            discovered = True
            bin_dir = os.path.join(component_path, entry)
            packages_path = os.path.join(bin_dir, "Packages")
            gz_path = os.path.join(bin_dir, "Packages.gz")
            if check_registry:
                errors.extend(verify_registry_versions(packages, packages_path))
            try:
                with open(packages_path, "rb") as packages_file:
                    expected = packages_file.read()
                with gzip.open(gz_path, "rb") as gz_file:
                    actual = gz_file.read()
            except (OSError, EOFError, gzip.BadGzipFile) as exc:
                errors.append(f"{entry}: failed to verify Packages.gz: {exc}")
            else:
                if actual != expected:
                    errors.append(f"{entry}: Packages.gz does not match Packages after decompression")

    if not discovered:
        errors.append("No binary package indexes were generated")

    if check_registry and os.path.isdir(os.path.join(repo_dir, "docs")):
        for spec in DOC_TABLE_SPECS:
            errors.extend(verify_doc_table(packages, repo_dir, spec))

    if errors:
        raise RuntimeError("Pre-sign drift checks failed:\n  - " + "\n  - ".join(errors))
    print("    [OK] Pre-sign drift checks passed: registry, index metadata, docs, and Packages.gz are consistent.")


def ingest_deb_file(
    deb_path: str,
    repo_dir: str = REPO_ROOT,
    expected_package: Optional[str] = None,
    expected_version: Optional[str] = None,
    expected_arch: Optional[str] = None,
    expected_sha256: Optional[str] = None,
    allow_replace: bool = False,
    allow_downgrade: bool = False,
    skip_validation: bool = False,
    key_id: Optional[str] = None,
    passphrase: Optional[str] = None,
    update_registry: bool = True,
) -> Dict[str, Any]:
    """Ingest a single Debian package into the central repository."""
    if not os.path.isfile(deb_path):
        raise FileNotFoundError(f"Package file not found: {deb_path}")
    repo_dir = os.path.abspath(repo_dir)

    print(f"==================================================")
    print(f" Ingesting Debian Package: {os.path.basename(deb_path)}")
    print(f"==================================================")

    # 1. SHA256 checksum verification
    digests = compute_file_digests(deb_path)
    actual_sha256 = digests["sha256"]
    if expected_sha256:
        expected_clean = expected_sha256.strip().lower()
        if actual_sha256.lower() != expected_clean:
            raise ValueError(
                f"Package SHA-256 mismatch:\n  Expected: {expected_clean}\n  Actual:   {actual_sha256}"
            )
        print("    [OK] Package SHA-256 matches expected checksum.")

    # 2. Structure and control validation
    if not skip_validation:
        print("--> 1. Validating Debian package structure and metadata...")
        val_res = validate_debian_package(deb_path)
        if not val_res.is_valid:
            errors_str = "\n  - ".join(val_res.errors)
            raise ValueError(f"Debian package validation failed:\n  - {errors_str}")
        print("    [OK] Package control and archive structure passed validation.")

    fields, _ = extract_control_from_deb(deb_path)
    pkg_name = fields.get("Package", "unknown")
    pkg_ver = fields.get("Version", "unknown")
    pkg_arch = fields.get("Architecture", "unknown")

    print(f"--> Package Details: {pkg_name} {pkg_ver} ({pkg_arch})")

    # 3. Parameter and identity validation
    if expected_package and pkg_name != expected_package:
        raise ValueError(
            f"Package identity mismatch: package defines name '{pkg_name}', expected '{expected_package}'"
        )
    if expected_version:
        clean_exp = expected_version.lstrip("v")
        clean_ver = pkg_ver.lstrip("v")
        if clean_ver != clean_exp:
            raise ValueError(
                f"Package version mismatch: package defines version '{pkg_ver}', expected '{expected_version}'"
            )
    if expected_arch and pkg_arch != expected_arch and pkg_arch != "all":
        raise ValueError(
            f"Package architecture mismatch: package defines architecture '{pkg_arch}', expected '{expected_arch}'"
        )

    # Supported architectures check
    allowed_archs = {"amd64", "arm64", "all", "armhf", "i386", "riscv64", "ppc64el", "s390x"}
    if pkg_arch not in allowed_archs:
        raise ValueError(f"Unsupported Debian package architecture: '{pkg_arch}'")

    # Path safety and character validation
    safe_re = re.compile(r"^[a-zA-Z0-9.+:~-]+$")
    for field_name, field_val in [("Package", pkg_name), ("Version", pkg_ver), ("Architecture", pkg_arch)]:
        if not field_val or not safe_re.match(field_val) or "/" in field_val or "\\" in field_val or ".." in field_val:
            raise ValueError(f"Invalid or unsafe character in Debian control field '{field_name}': '{field_val}'")

    signing_key = key_id or find_default_signing_key()
    if not signing_key:
        raise RuntimeError("No GPG signing key is available; refusing to publish unsigned metadata.")

    if passphrase is None:
        passphrase = os.environ.get("APT_GPG_PASSPHRASE") or os.environ.get("GPG_PASSPHRASE")
        if not passphrase and os.path.exists(os.path.expanduser("~/.config/m3tal/apt_gpg_passphrase")):
            try:
                with open(os.path.expanduser("~/.config/m3tal/apt_gpg_passphrase"), "r") as pf:
                    passphrase = pf.read().strip()
            except Exception:
                pass

    # 4. Stage into pool
    publisher = AptPublisher(
        repo_dir=repo_dir,
        suite="stable",
        component="main",
        origin="M3TAL",
        label="M3TAL",
        description="M3TAL Central Ecosystem APT Repository",
        pool_style="structured",
    )

    target_path = os.path.join(repo_dir, "pool", "main", pkg_name, f"{pkg_name}_{pkg_ver}_{pkg_arch}.deb")
    target_existed = os.path.isfile(target_path)
    backup_path = None
    if target_existed:
        fd, backup_path = tempfile.mkstemp(prefix="apt-deb-rollback-")
        os.close(fd)
        shutil.copy2(target_path, backup_path)

    registry_path = os.path.join(repo_dir, "registry", "packages.yml")
    registry_existed = os.path.isfile(registry_path)
    registry_backup = None
    if registry_existed:
        with open(registry_path, "rb") as registry_file:
            registry_backup = registry_file.read()

    doc_backups: Dict[str, bytes] = {}
    for spec in DOC_TABLE_SPECS:
        doc_path = os.path.join(repo_dir, spec["path"])
        if os.path.isfile(doc_path):
            with open(doc_path, "rb") as doc_file:
                doc_backups[doc_path] = doc_file.read()

    dists_path = os.path.join(repo_dir, "dists", "stable")
    dists_existed = os.path.isdir(dists_path)
    dists_backup = None
    if dists_existed:
        dists_backup = tempfile.mkdtemp(prefix="apt-dists-rollback-")
        shutil.rmtree(dists_backup)
        shutil.copytree(dists_path, dists_backup)

    print("--> 2. Publishing package and regenerating signed metadata...")
    print("--> 3. Regenerating Packages, Packages.gz, and Release indices...")
    try:
        staged_path = publisher.publish_deb(
            deb_path=deb_path,
            allow_replace=allow_replace,
            allow_downgrade=allow_downgrade,
            skip_validation=True,
        )
        rel_staged = os.path.relpath(staged_path, repo_dir)
        if update_registry:
            update_registry_manifest(
                pkg_name,
                pkg_ver,
                rel_staged,
                repo_dir=repo_dir,
                control_fields=fields,
            )
            sync_doc_tables_for_package(pkg_name, repo_dir=repo_dir)
        index_info = publisher.generate_indexes(
            gpg_key_id=signing_key,
            gpg_passphrase=passphrase,
            sign=True,
            pre_sign_check=lambda stage_dists: verify_publish_drift(
                repo_dir, stage_dists, check_registry=update_registry
            ),
        )
        print(f"    [OK] Indices updated ({index_info['package_count']} packages for {index_info['architectures']}).")
        print(f"    [OK] Cryptographically signed InRelease and Release.gpg with key {signing_key}.")

        # 5. Post-publication verification
        if not os.path.isfile(staged_path):
            raise RuntimeError(f"Package missing from pool after publication: {staged_path}")
        generated_archs = index_info.get("architectures") or []
        if isinstance(generated_archs, str):
            generated_archs = [a for a in generated_archs.replace(",", " ").split() if a]
        verify_archs = list(generated_archs) if pkg_arch == "all" else [pkg_arch]
        if not verify_archs:
            raise RuntimeError("No architecture indexes were generated!")
        for verify_arch in verify_archs:
            packages_index = os.path.join(repo_dir, "dists", "stable", "main", f"binary-{verify_arch}", "Packages")
            if not os.path.isfile(packages_index):
                raise RuntimeError(f"Packages index missing at {packages_index}")
            with open(packages_index, "r", encoding="utf-8") as f_idx:
                idx_text = f_idx.read()
            if f"Package: {pkg_name}\n" not in idx_text or f"Version: {pkg_ver}\n" not in idx_text:
                raise RuntimeError(f"Package {pkg_name} {pkg_ver} is not present in generated Packages index for {verify_arch}!")
        inrelease_path = os.path.join(repo_dir, "dists", "stable", "InRelease")
        if not os.path.isfile(inrelease_path):
            raise RuntimeError("InRelease missing after publication!")
        print(f"    [OK] Verified package {pkg_name} ({pkg_ver}) is present in generated index.")
    except Exception:
        if target_existed and backup_path:
            os.replace(backup_path, target_path)
            backup_path = None
        elif os.path.isfile(target_path):
            os.remove(target_path)
        if registry_existed and registry_backup is not None:
            fd, restore_path = tempfile.mkstemp(prefix="packages-yml-rollback-", dir=os.path.dirname(registry_path))
            with os.fdopen(fd, "wb") as restored:
                restored.write(registry_backup)
            os.replace(restore_path, registry_path)
        elif os.path.isfile(registry_path):
            os.remove(registry_path)
        for doc_path, backup_bytes in doc_backups.items():
            fd, restore_path = tempfile.mkstemp(prefix="doc-rollback-", dir=os.path.dirname(doc_path))
            with os.fdopen(fd, "wb") as restored:
                restored.write(backup_bytes)
            os.replace(restore_path, doc_path)
        if os.path.isdir(dists_path):
            shutil.rmtree(dists_path)
        if dists_existed and dists_backup:
            shutil.copytree(dists_backup, dists_path)
        raise
    finally:
        if backup_path and os.path.exists(backup_path):
            os.remove(backup_path)
        if dists_backup and os.path.isdir(dists_backup):
            shutil.rmtree(dists_backup, ignore_errors=True)

    print("==================================================")
    print(f" ✅ Successfully Published {pkg_name} ({pkg_ver}) to Central Repository!")
    print(f" Install via: sudo apt install {pkg_name}")
    print("==================================================")

    return {
        "package": pkg_name,
        "version": pkg_ver,
        "architecture": pkg_arch,
        "staged_path": staged_path,
        "sha256": actual_sha256,
    }


def ingest_from_repo(repo_path: str, **kwargs) -> Dict[str, Any]:
    """Locate or build .deb from an application repo and ingest it."""
    repo_path = os.path.abspath(repo_path)
    if not os.path.isdir(repo_path):
        raise NotADirectoryError(f"Application directory not found: {repo_path}")

    # Find existing .deb files in repo
    deb_candidates = []
    for root, _, files in os.walk(repo_path):
        if "/.git" in root or "/build/deb_staging" in root:
            continue
        for f in files:
            if f.endswith(".deb"):
                deb_candidates.append(os.path.join(root, f))

    if deb_candidates:
        # Sort by modification time, most recent first
        deb_candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        selected_deb = deb_candidates[0]
        print(f"Found existing .deb in application repo: {selected_deb}")
        return ingest_deb_file(selected_deb, **kwargs)

    # If no deb found, check for package script
    pkg_script = os.path.join(repo_path, "scripts", "package_linux_deb.py")
    if os.path.exists(pkg_script):
        print(f"No .deb found. Packaging via {pkg_script}...")
        bundle_dir = os.path.join(repo_path, "build", "linux", "x64", "release", "bundle")
        output_deb = os.path.join(repo_path, "build", "app-release.deb")
        os.makedirs(os.path.dirname(output_deb), exist_ok=True)

        res = subprocess.run([sys.executable, pkg_script, "--bundle-dir", bundle_dir, "--output", output_deb])
        if res.returncode == 0 and os.path.exists(output_deb):
            return ingest_deb_file(output_deb, **kwargs)
        else:
            raise RuntimeError(f"Packaging failed in {repo_path}. Ensure release bundle is built.")

    raise FileNotFoundError(f"No .deb archive or package_linux_deb.py found in {repo_path}")


def ingest_from_url(url: str, **kwargs) -> Dict[str, Any]:
    """Download .deb from URL to temp directory and ingest it."""
    print(f"Downloading package from: {url} ...")
    with tempfile.TemporaryDirectory(prefix="m3tal_deb_dl_") as tmp_dir:
        filename = url.split("?")[0].split("/")[-1]
        if not filename.endswith(".deb"):
            filename = "downloaded_package.deb"
        dest = os.path.join(tmp_dir, filename)

        req = urllib.request.Request(url, headers={"User-Agent": "M3tal-Deb-Ingest/1.0"})
        with urllib.request.urlopen(req) as resp, open(dest, "wb") as out_f:
            shutil.copyfileobj(resp, out_f)

        print(f"Downloaded {os.path.getsize(dest)} bytes -> {dest}")
        return ingest_deb_file(dest, **kwargs)


def main():
    parser = argparse.ArgumentParser(
        description="M3tal Central Deb Package Ingestion Tool"
    )
    parser.add_argument("deb", nargs="?", help="Path to local .deb file to ingest")
    parser.add_argument("--url", help="HTTP(S) URL of .deb file to download and ingest")
    parser.add_argument("--from-repo", help="Path to local app repository directory to ingest from")
    parser.add_argument("--repo-dir", default=REPO_ROOT, help="Path to central apt repository root")
    parser.add_argument("--expected-package", help="Expected Debian package name (e.g. monster-lab)")
    parser.add_argument("--expected-version", help="Expected Debian package version (e.g. 0.3.0)")
    parser.add_argument("--expected-arch", help="Expected Debian architecture (e.g. amd64)")
    parser.add_argument("--sha256", "--expected-sha256", dest="sha256", help="Expected SHA-256 checksum of the package")
    parser.add_argument("--allow-replace", action="store_true", help="Allow replacing identical existing package version")
    parser.add_argument("--allow-downgrade", action="store_true", help="Allow publishing older version than latest")
    parser.add_argument("--skip-validation", action="store_true", help="Skip deb validation checks")
    parser.add_argument("--key-id", help="GPG key ID/fingerprint to sign with")
    parser.add_argument("--passphrase", help="GPG key passphrase")
    parser.add_argument("--no-registry-update", action="store_true", help="Do not update registry/packages.yml")

    args = parser.parse_args()

    update_reg = not args.no_registry_update

    passphrase = args.passphrase or os.environ.get("APT_GPG_PASSPHRASE") or os.environ.get("GPG_PASSPHRASE")
    if not passphrase and os.path.exists(os.path.expanduser("~/.config/m3tal/apt_gpg_passphrase")):
        try:
            with open(os.path.expanduser("~/.config/m3tal/apt_gpg_passphrase"), "r") as pf:
                passphrase = pf.read().strip()
        except Exception:
            pass

    common_kwargs = {
        "repo_dir": args.repo_dir,
        "expected_package": args.expected_package,
        "expected_version": args.expected_version,
        "expected_arch": args.expected_arch,
        "expected_sha256": args.sha256,
        "allow_replace": args.allow_replace,
        "allow_downgrade": args.allow_downgrade,
        "skip_validation": args.skip_validation,
        "key_id": args.key_id,
        "passphrase": passphrase,
        "update_registry": update_reg,
    }

    try:
        if args.url:
            ingest_from_url(args.url, **common_kwargs)
        elif args.from_repo:
            ingest_from_repo(args.from_repo, **common_kwargs)
        elif args.deb:
            ingest_deb_file(args.deb, **common_kwargs)
        else:
            parser.print_help()
            sys.exit(1)
    except Exception as e:
        print(f"\n❌ [ERROR] Ingestion failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
