"""Release metadata helper: single source of truth for EVE releases.

The release tag is derived from ``__version__`` in eve/build_info.py (0.32.0 -> v0.32),
never hardcoded in workflow YAML.  Both publish workflows
(windows.yml, android.yml) call this script so the tag, asset names,
SHA256 checksums, provenance records and release notes cannot drift
apart between platforms.

Stdlib only, zero budget.  Usage:
    python scripts/release_meta.py version
    python scripts/release_meta.py tag
    python scripts/release_meta.py checksums FILE...
    python scripts/release_meta.py merge-checksums EXISTING FRAGMENT
    python scripts/release_meta.py provenance --platform windows \
        --commit <sha> --run-url <url> FILE...
    python scripts/release_meta.py check-provenance --commit <sha> FILE...
    python scripts/release_meta.py notes --commit <sha>
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Canonical release asset names.  EVE-companion.apk is the published
# name since v0.25 (all user docs/links use it); do not rename to
# EVE-Android.apk or published links and guides break.
ASSETS = {
    "windows": ["EVE.exe", "EVE-Setup.exe"],
    "android": ["EVE-companion.apk"],
}
CHECKSUMS_NAME = "SHA256SUMS.txt"


def read_version(root: Path = ROOT) -> str:
    """Parse __version__ without importing the package.

    Source of truth is eve/build_info.py (eve/__init__.py re-exports
    it); fall back to eve/__init__.py for older trees.
    """
    for rel in ("eve/build_info.py", "eve/__init__.py"):
        path = root / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__version__"
                for t in node.targets
            ):
                value = ast.literal_eval(node.value)
                if isinstance(value, str):
                    return value
    raise SystemExit("__version__ not found in eve/build_info.py or eve/__init__.py")


def release_tag(version: str) -> str:
    """0.32.0 -> v0.32 (major.minor). Patch bumps reuse the same tag,
    so a patch release must bump the minor or delete the old tag;
    check-provenance blocks silently re-pointing a tag at a new commit."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version.strip())
    if not m:
        raise SystemExit(f"version {version!r} is not MAJOR.MINOR.PATCH")
    return f"v{m.group(1)}.{m.group(2)}"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def checksum_lines(paths: list[Path]) -> list[str]:
    return [f"{sha256_of(p)}  {p.name}" for p in sorted(paths, key=lambda p: p.name)]


def parse_checksums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line.strip())
        if m:
            out[m.group(2)] = m.group(1)
    return out


def merge_checksums(existing_text: str, fragment_text: str) -> str:
    """Merge a platform fragment into the shared SHA256SUMS.txt.
    Fragment lines win per filename; output sorted by filename so the
    file is deterministic regardless of which workflow ran first."""
    merged = parse_checksums(existing_text)
    merged.update(parse_checksums(fragment_text))
    return "".join(f"{merged[name]}  {name}\n" for name in sorted(merged))


def provenance_text(platform: str, version: str, tag: str, commit: str,
                    run_url: str, paths: list[Path]) -> str:
    lines = [
        f"platform: {platform}",
        f"version: {version}",
        f"tag: {tag}",
        f"commit: {commit}",
        f"run: {run_url}",
        "assets:",
    ]
    lines += [f"  {line}" for line in checksum_lines(paths)]
    return "\n".join(lines) + "\n"


def check_provenance(commit: str, texts: list[str]) -> list[str]:
    """Return provenance texts whose recorded commit != commit."""
    bad = []
    for text in texts:
        m = re.search(r"^commit:\s*(\S+)\s*$", text, re.MULTILINE)
        if not m or m.group(1) != commit:
            bad.append(text)
    return bad


def release_notes(version: str, tag: str, commit: str) -> str:
    return f"""EVE {tag} (version {version}) for Housein: Windows EXE and Android companion. Zero budget.

Built from commit {commit} (both platform builds record the same commit in BUILD-PROVENANCE-windows.txt / BUILD-PROVENANCE-android.txt).

Downloads:
- EVE-Setup.exe - Windows installer (recommended)
- EVE.exe - Windows portable executable
- EVE-companion.apk - Android companion
- SHA256SUMS.txt - SHA256 checksums for the three files above

Verify a download: sha256sum -c SHA256SUMS.txt
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version")
    sub.add_parser("tag")
    p = sub.add_parser("checksums"); p.add_argument("files", nargs="+")
    p = sub.add_parser("merge-checksums"); p.add_argument("existing"); p.add_argument("fragment")
    p = sub.add_parser("provenance")
    p.add_argument("--platform", required=True, choices=sorted(ASSETS))
    p.add_argument("--commit", required=True)
    p.add_argument("--run-url", required=True)
    p.add_argument("files", nargs="+")
    p = sub.add_parser("check-provenance")
    p.add_argument("--commit", required=True)
    p.add_argument("files", nargs="*")
    p = sub.add_parser("notes"); p.add_argument("--commit", required=True)
    args = parser.parse_args(argv)

    version = read_version()
    tag = release_tag(version)

    if args.cmd == "version":
        print(version)
    elif args.cmd == "tag":
        print(tag)
    elif args.cmd == "checksums":
        print("\n".join(checksum_lines([Path(f) for f in args.files])))
    elif args.cmd == "merge-checksums":
        existing = Path(args.existing)
        existing_text = existing.read_text(encoding="utf-8") if existing.exists() else ""
        fragment_text = Path(args.fragment).read_text(encoding="utf-8")
        sys.stdout.write(merge_checksums(existing_text, fragment_text))
    elif args.cmd == "provenance":
        sys.stdout.write(provenance_text(
            args.platform, version, tag, args.commit, args.run_url,
            [Path(f) for f in args.files]))
    elif args.cmd == "check-provenance":
        texts = [Path(f).read_text(encoding="utf-8") for f in args.files]
        bad = check_provenance(args.commit, texts)
        if bad:
            print(f"provenance mismatch: release already built from a "
                  f"different commit than {args.commit}; refusing to mix "
                  f"builds in one release", file=sys.stderr)
            return 1
    elif args.cmd == "notes":
        sys.stdout.write(release_notes(version, tag, args.commit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
