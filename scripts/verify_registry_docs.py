#!/usr/bin/env python3
"""Verify registry versions and documentation package tables stay in sync."""

import argparse
import os
import re
import sys
import tempfile
from functools import cmp_to_key
from typing import Any, Dict, List, Optional

import yaml

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from deb_version import compare_debian_versions

REPO_ROOT = os.path.dirname(SCRIPT_DIR)

DOC_TABLE_SPECS = [
    {
        "path": "docs/package-registry.md",
        "headers": [
            "Package ID",
            "Debian Name",
            "Type",
            "Status",
            "Latest Version",
            "Supported Arch",
            "Source Repository",
        ],
        "key_header": "Package ID",
        "fields": {
            "Package ID": lambda pkg: pkg.get("id"),
            "Debian Name": lambda pkg: pkg.get("name"),
            "Type": lambda pkg: pkg.get("type"),
            "Status": lambda pkg: pkg.get("status"),
            "Latest Version": lambda pkg: package_metadata(pkg).get("latest_version"),
            "Supported Arch": lambda pkg: ", ".join(pkg.get("supported_architectures") or []),
            "Source Repository": lambda pkg: pkg.get("source_repo"),
        },
    },
    {
        "path": "docs/ecosystem-distribution.md",
        "headers": ["Package", "Latest", "Status", "Source Repo", "Notes"],
        "key_header": "Package",
        "fields": {
            "Package": lambda pkg: pkg.get("name"),
            "Latest": lambda pkg: package_metadata(pkg).get("latest_version"),
            "Status": lambda pkg: pkg.get("status"),
            "Source Repo": lambda pkg: pkg.get("source_repo"),
        },
    },
]


def package_metadata(pkg: Dict[str, Any]) -> Dict[str, Any]:
    metadata = pkg.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def load_registry(path: str) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as registry_file:
        data = yaml.safe_load(registry_file)

    if not isinstance(data, dict) or not isinstance(data.get("packages"), list):
        raise ValueError(f"Registry does not define a packages list: {path}")

    packages = data["packages"]
    for index, pkg in enumerate(packages):
        if not isinstance(pkg, dict):
            raise ValueError(f"Registry package entry #{index} is not a mapping: {path}")
    return packages


def parse_packages_index(path: str) -> List[Dict[str, str]]:
    """Return all RFC822 package records from the Packages index."""
    entries: List[Dict[str, str]] = []
    entry: Dict[str, str] = {}
    field: Optional[str] = None

    with open(path, "r", encoding="utf-8") as index_file:
        for line in index_file:
            text = line.rstrip("\r\n")
            if not text.strip():
                if entry:
                    entries.append(entry)
                    entry = {}
                    field = None
                continue
            if text.startswith((" ", "\t")):
                if field is not None:
                    entry[field] = f"{entry.get(field, '')}\n{text.strip()}"
                continue
            if ":" in text:
                key, value = text.split(":", 1)
                field = key.strip()
                entry[field] = value.strip()
    if entry:
        entries.append(entry)

    return entries


def load_packages_index_versions(path: str) -> Dict[str, List[str]]:
    """Return all indexed versions grouped by package name."""
    versions: Dict[str, List[str]] = {}
    for entry in parse_packages_index(path):
        name = entry.get("Package")
        version = entry.get("Version")
        if name and version:
            versions.setdefault(name, []).append(version)
    return versions


def normalize_multiline(value: Optional[str]) -> str:
    lines = [line.strip() for line in str(value or "").splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    while lines and not lines[0]:
        lines.pop(0)
    return "\n".join(lines)


def parse_dependencies(value: Optional[str]) -> List[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def verify_package_metadata(name: str, pkg: Dict[str, Any], entry: Dict[str, str]) -> List[str]:
    errors: List[str] = []
    metadata = package_metadata(pkg)

    for label, field in (
        ("section", "Section"),
        ("priority", "Priority"),
        ("maintainer", "Maintainer"),
        ("homepage", "Homepage"),
    ):
        expected = entry.get(field, "")
        actual = str(metadata.get(label, "") or "")
        if actual != expected:
            errors.append(
                f"{name}: registry metadata.{label} is {actual!r}, Packages index has {expected!r}"
            )

    expected_description = normalize_multiline(entry.get("Description"))
    actual_description = normalize_multiline(metadata.get("description"))
    if actual_description != expected_description:
        errors.append(f"{name}: registry metadata.description does not match the Packages index description")

    architecture = entry.get("Architecture")
    supported = pkg.get("supported_architectures") or []
    if architecture and architecture not in supported:
        errors.append(
            f"{name}: Packages index architecture {architecture!r} is not in registry supported_architectures"
        )

    dependencies = pkg.get("dependencies")
    if not isinstance(dependencies, dict):
        dependencies = {}
    for category, field in (
        ("runtime", "Depends"),
        ("recommends", "Recommends"),
        ("suggests", "Suggests"),
    ):
        expected = parse_dependencies(entry.get(field))
        raw_actual = dependencies.get(category) or []
        if isinstance(raw_actual, list):
            actual = [str(dep).strip() for dep in raw_actual]
        else:
            actual = raw_actual
        if actual != expected:
            errors.append(
                f"{name}: registry dependencies.{category} is {actual!r}, "
                f"Packages index {field} is {expected!r}"
            )

    return errors


def verify_registry_versions(packages: List[Dict[str, Any]], packages_index_path: str) -> List[str]:
    errors: List[str] = []
    index_entries = parse_packages_index(packages_index_path)
    index_versions: Dict[str, List[str]] = {}
    latest_entries: Dict[tuple, Dict[str, str]] = {}
    for entry in index_entries:
        name = entry.get("Package")
        version = entry.get("Version")
        if name and version:
            index_versions.setdefault(name, []).append(version)
            latest_entries[(name, version)] = entry
    published_count = 0

    registry_by_name = {pkg.get("name"): pkg for pkg in packages if pkg.get("name")}
    for name in sorted(set(index_versions) - set(registry_by_name)):
        errors.append(
            f"{name}: published package in the Packages index is missing from registry/packages.yml"
        )
    for name in sorted(set(index_versions) & set(registry_by_name)):
        status = registry_by_name[name].get("status")
        if status != "published":
            errors.append(
                f"{name}: package in the Packages index has registry status "
                f"{status!r}, expected 'published'"
            )

    for pkg in packages:
        if pkg.get("status") != "published":
            continue

        published_count += 1
        name = pkg.get("name")
        latest_version = package_metadata(pkg).get("latest_version")
        if not name:
            errors.append("Published registry entry is missing its package name")
            continue
        if not latest_version:
            errors.append(f"{name}: missing metadata.latest_version in registry")
            continue

        versions = index_versions.get(name)
        if not versions:
            errors.append(f"{name}: published package is missing from the Packages index")
            continue

        try:
            highest = max(versions, key=cmp_to_key(compare_debian_versions))
        except ValueError as exc:
            errors.append(f"{name}: invalid Debian version in Packages index: {exc}")
            continue

        if str(latest_version) != highest:
            errors.append(
                f"{name}: registry latest_version {latest_version} does not match "
                f"highest Packages index version {highest}"
            )

        entry = latest_entries.get((name, highest))
        if entry is not None:
            errors.extend(verify_package_metadata(name, pkg, entry))

    if not errors:
        print(
            f"    [OK] All {len(index_versions)} indexed packages are registered and marked "
            f"published, and {published_count} published registry entries match the "
            f"Packages index metadata."
        )
    return errors


def split_markdown_row(line: str) -> List[str]:
    text = line.strip()
    if not text.startswith("|") or not text.endswith("|"):
        raise ValueError(f"Not a Markdown table row: {line.rstrip()}")
    return [cell.strip() for cell in text[1:-1].split("|")]


def normalize_cell(value: str) -> str:
    return value.replace("`", "").strip()


def parse_markdown_table(path: str, expected_headers: List[str], key_header: str) -> Dict[str, Dict[str, str]]:
    with open(path, "r", encoding="utf-8") as doc_file:
        lines = doc_file.readlines()

    header_index: Optional[int] = None
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        headers = [normalize_cell(cell) for cell in split_markdown_row(line)]
        if headers == expected_headers:
            header_index = index
            break

    if header_index is None:
        raise ValueError(f"{path}: missing table with headers: {expected_headers}")

    if header_index + 1 >= len(lines):
        raise ValueError(f"{path}: table header has no separator row")

    separator = split_markdown_row(lines[header_index + 1])
    if not all(re.match(r"^:?-+:?$", cell.strip()) for cell in separator):
        raise ValueError(f"{path}: table header is not followed by a Markdown separator")

    rows: Dict[str, Dict[str, str]] = {}
    for line in lines[header_index + 2:]:
        if not line.lstrip().startswith("|"):
            break
        values = [normalize_cell(cell) for cell in split_markdown_row(line)]
        if len(values) != len(expected_headers):
            raise ValueError(
                f"{path}: table row has {len(values)} columns, expected {len(expected_headers)}: {line.strip()}"
            )
        row = dict(zip(expected_headers, values))
        key = row[key_header]
        if key in rows:
            raise ValueError(f"{path}: duplicate package row for {key}")
        rows[key] = row

    return rows


def sync_doc_table(
    pkg: Dict[str, Any],
    repo_root: str,
    spec: Dict[str, Any],
) -> bool:
    """Update a single package's existing row in a documentation table from its registry entry."""
    path = os.path.join(repo_root, spec["path"])
    if not os.path.isfile(path):
        return False

    headers = spec["headers"]
    key_header = spec["key_header"]
    fields = spec["fields"]
    target_key = fields[key_header](pkg)
    if not target_key:
        return False

    with open(path, "r", encoding="utf-8", newline="") as doc_file:
        lines = doc_file.readlines()

    header_index: Optional[int] = None
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        parsed_headers = [normalize_cell(cell) for cell in split_markdown_row(line)]
        if parsed_headers == headers:
            header_index = index
            break

    if header_index is None:
        raise ValueError(f"{path}: missing table with headers: {headers}")
    if header_index + 1 >= len(lines):
        raise ValueError(f"{path}: table header has no separator row")

    separator = split_markdown_row(lines[header_index + 1])
    if not all(re.match(r"^:?-+:?$", cell.strip()) for cell in separator):
        raise ValueError(f"{path}: table header is not followed by a Markdown separator")

    changed = False
    for index in range(header_index + 2, len(lines)):
        line = lines[index]
        if not line.lstrip().startswith("|"):
            break
        raw_cells = split_markdown_row(line)
        if len(raw_cells) != len(headers):
            raise ValueError(
                f"{path}: table row has {len(raw_cells)} columns, expected {len(headers)}: {line.strip()}"
            )
        key_idx = headers.index(key_header)
        if normalize_cell(raw_cells[key_idx]) != str(target_key):
            continue

        updated_cells = list(raw_cells)
        row_changed = False
        for col_idx, header in enumerate(headers):
            if header not in fields:
                continue
            expected_value = str(fields[header](pkg))
            if "|" in expected_value or "`" in expected_value:
                raise ValueError(
                    f"{spec['path']}: unsafe Markdown table character in {target_key} column '{header}': {expected_value!r}"
                )
            existing_raw = raw_cells[col_idx]
            if normalize_cell(existing_raw) == expected_value:
                continue
            if len(existing_raw) >= 2 and existing_raw.startswith("`") and existing_raw.endswith("`"):
                updated_cells[col_idx] = f"`{expected_value}`"
            else:
                updated_cells[col_idx] = expected_value
            row_changed = True

        if row_changed:
            if line.endswith("\r\n"):
                ending = "\r\n"
            elif line.endswith("\n"):
                ending = "\n"
            else:
                ending = ""
            lines[index] = f"| {' | '.join(updated_cells)} |{ending}"
            changed = True
        break

    if changed:
        fd, tmp_path = tempfile.mkstemp(prefix="doc-sync-", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as out_file:
                out_file.writelines(lines)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    return changed


def verify_doc_table(
    packages: List[Dict[str, Any]],
    repo_root: str,
    spec: Dict[str, Any],
) -> List[str]:
    path = os.path.join(repo_root, spec["path"])
    headers = spec["headers"]
    key_header = spec["key_header"]
    fields = spec["fields"]
    errors: List[str] = []

    try:
        rows = parse_markdown_table(path, headers, key_header)
    except (OSError, ValueError) as exc:
        return [str(exc)]

    expected_rows: Dict[str, Dict[str, Optional[str]]] = {}
    for pkg in packages:
        key = fields[key_header](pkg)
        if not key:
            errors.append(f"{spec['path']}: registry entry is missing key '{key_header}'")
            continue
        if key in expected_rows:
            errors.append(f"{spec['path']}: duplicate registry package key {key!r}")
            continue
        expected_rows[key] = {header: fields[header](pkg) for header in headers if header in fields}

    for key in sorted(set(expected_rows) - set(rows)):
        errors.append(f"{spec['path']}: missing registry package row for {key}")
    for key in sorted(set(rows) - set(expected_rows)):
        errors.append(f"{spec['path']}: table contains unknown package row {key}")

    for key in sorted(set(rows) & set(expected_rows)):
        for header, expected_value in expected_rows[key].items():
            actual = rows[key].get(header, "")
            if actual != str(expected_value):
                errors.append(
                    f"{spec['path']}: {key} column '{header}' is {actual!r}, "
                    f"expected {str(expected_value)!r}"
                )

    if not errors:
        print(f"    [OK] {len(rows)} rows in {spec['path']} match the registry.")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify registry versions and docs package tables stay in sync.")
    parser.add_argument("--repo-root", default=REPO_ROOT, help="Repository root directory")
    args = parser.parse_args()

    repo_root = os.path.abspath(args.repo_root)
    registry_path = os.path.join(repo_root, "registry", "packages.yml")
    packages_index_path = os.path.join(
        repo_root, "dists", "stable", "main", "binary-amd64", "Packages"
    )

    print("==> Verifying registry and documentation consistency...")
    try:
        packages = load_registry(registry_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"    [FAIL] {exc}", file=sys.stderr)
        return 1

    errors: List[str] = []
    print("--> 1. Verifying published registry versions against the Packages index...")
    try:
        errors.extend(verify_registry_versions(packages, packages_index_path))
    except OSError as exc:
        errors.append(str(exc))

    print("--> 2. Verifying documentation package tables against the registry...")
    for spec in DOC_TABLE_SPECS:
        errors.extend(verify_doc_table(packages, repo_root, spec))

    if errors:
        for error in errors:
            print(f"    [FAIL] {error}", file=sys.stderr)
        print("Registry and documentation consistency check FAILED.", file=sys.stderr)
        return 1

    print("Registry and documentation consistency check PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
