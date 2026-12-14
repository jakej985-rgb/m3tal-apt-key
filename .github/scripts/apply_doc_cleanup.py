#!/usr/bin/env python3
"""Remove m3tal-godash references from m3tal-apt-key. Standard library only."""
import os
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."


def path(p):
    return os.path.join(ROOT, p)


def read(p):
    with open(path(p), "r", encoding="utf-8") as f:
        return f.read()


def write(p, s):
    with open(path(p), "w", encoding="utf-8") as f:
        f.write(s)


def drop_line(text, line, label):
    target = line + "\n"
    if target not in text:
        raise SystemExit(f"line not found for {label}: {line!r}")
    print(f"  {label}: removing 1 line")
    return text.replace(target, "", 1)


def drop_block(text, start_marker, end_marker, label):
    i = text.index(start_marker)
    j = text.index(end_marker, i)
    print(f"  {label}: removing {j - i} chars")
    return text[:i] + text[j:]


# 1. registry/packages.yml: drop the whole package entry.
p = read("registry/packages.yml")
p = drop_block(p, "- id: m3tal-godash\n", "- id: m3tal-stack\n", "registry/packages.yml")
write("registry/packages.yml", p)

# 2. docs/package-registry.md: drop the table row.
d = read("docs/package-registry.md")
d = drop_line(
    d,
    "| `m3tal-godash` | `m3tal-godash` | `service` | `planned` | `0.1.0` | `amd64` | `jakej985-rgb/m3tal-godash` |",
    "docs/package-registry.md",
)
write("docs/package-registry.md", d)

# 3. docs/ecosystem-distribution.md: drop the table row.
d = read("docs/ecosystem-distribution.md")
d = drop_line(
    d,
    "| `m3tal-godash` | `0.1.0` | planned | `jakej985-rgb/m3tal-godash` | Telemetry dashboard service |",
    "docs/ecosystem-distribution.md",
)
write("docs/ecosystem-distribution.md", d)

# 4. docs/central-keyring-architecture.md: drop the name from the example list
#    and from the diagram, keeping the diagram box aligned.
d = read("docs/central-keyring-architecture.md")
d = d.replace("`m3tal-core`, `m3tal-godash`, `specs-n-parts`", "`m3tal-core`, `specs-n-parts`", 1)
lines = d.split("\n")
for i, line in enumerate(lines):
    if "m3tal-godash" in line:
        before = len(line)
        new = line.replace("m3tal-godash, ", "", 1)
        if new.lstrip().startswith("|") and new.rstrip().endswith("|"):
            pad = before - len(new)
            head, sep, tail = new.rpartition("|")
            new = head + (" " * pad) + sep + tail
        lines[i] = new
d = "\n".join(lines)
write("docs/central-keyring-architecture.md", d)

# 5. .github/workflows/ingest-deb.yml: neutral example package id.
w = read(".github/workflows/ingest-deb.yml")
w = w.replace(
    'description: "Package identifier (e.g. monster-lab, m3tal-godash)"',
    'description: "Package identifier (e.g. monster-lab)"',
    1,
)
write(".github/workflows/ingest-deb.yml", w)

print("done")
