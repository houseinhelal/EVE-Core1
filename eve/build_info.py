"""Version + build commit SHA, embedded honestly.

Resolution order for the build SHA (first valid value wins):

1. Environment: ``EVE_BUILD_SHA``, ``EVE_COMMIT_SHA``, ``GITHUB_SHA``
   (CI sets the last one for free).
2. A build file stamped at packaging time: ``$EVE_BUILD_SHA_FILE`` if
   set, else ``build_sha.txt`` beside this package, in the install /
   repo root, in the current directory, beside the executable, or in
   PyInstaller's unpack dir (``sys._MEIPASS``, both at its root and
   under ``eve/``).  The Windows workflow writes ``eve/build_sha.txt``
   from ``GITHUB_SHA`` and bundles it; ``eve.spec`` bundles it too
   when present.
3. ``EMBEDDED_BUILD_SHA`` below, for builds that stamp the source.
4. ``"unknown"`` — stated plainly, never invented.

Only hex strings of 7-64 chars are accepted, so a stray file or env
value can never inject arbitrary text into the UI/status.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

__version__ = "0.36.0"

#: Stamped by a packaging step that rewrites source; empty in the repo.
EMBEDDED_BUILD_SHA = ""

UNKNOWN = "unknown"
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_ENV_KEYS = ("EVE_BUILD_SHA", "EVE_COMMIT_SHA", "GITHUB_SHA")
_FILE_NAMES = ("build_sha.txt", "BUILD_SHA.txt")


def _valid(value: object) -> str | None:
    text = str(value or "").strip()
    return text.lower() if _SHA_RE.match(text) else None


def _candidate_files(env) -> list[Path]:
    paths: list[Path] = []
    explicit = (env or {}).get("EVE_BUILD_SHA_FILE")
    if explicit:
        paths.append(Path(explicit))
    package_dir = Path(__file__).resolve().parent
    roots = [package_dir, package_dir.parent, Path.cwd()]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots += [Path(meipass), Path(meipass) / "eve"]
    try:
        roots.append(Path(sys.executable).resolve().parent)
    except (OSError, RuntimeError):
        pass
    seen: set[Path] = set()
    for root in roots:
        for name in _FILE_NAMES:
            candidate = root / name
            if candidate not in seen:
                seen.add(candidate)
                paths.append(candidate)
    return paths


def _resolve(env=None, search_paths=None) -> tuple[str, str]:
    """Return (sha, source); source in env/file/embedded/unknown."""
    environ = os.environ if env is None else env
    for key in _ENV_KEYS:
        sha = _valid(environ.get(key))
        if sha:
            return sha, f"env:{key}"
    files = (list(search_paths) if search_paths is not None
             else _candidate_files(environ))
    for path in files:
        try:
            # utf-8-sig: a stamp written by a Windows tool may carry
            # a BOM, which must not invalidate an otherwise good SHA.
            words = Path(path).read_text(
                encoding="utf-8-sig", errors="ignore").split()
        except OSError:
            continue
        sha = _valid(words[0] if words else "")
        if sha:
            return sha, f"file:{path}"
    sha = _valid(EMBEDDED_BUILD_SHA)
    if sha:
        return sha, "embedded"
    return UNKNOWN, "unknown"


def build_sha(env=None, search_paths=None) -> str:
    """Full build commit SHA, or ``"unknown"`` when not stamped."""
    return _resolve(env, search_paths)[0]


def short_build_sha(env=None, search_paths=None) -> str:
    sha = build_sha(env, search_paths)
    return sha[:7] if sha != UNKNOWN else UNKNOWN


def version_string(env=None, search_paths=None) -> str:
    """``<version>+b12cf34`` when stamped, else the honest fallback
    ``<version> (build unknown)`` — the version always shows, the
    build is never invented."""
    short = short_build_sha(env, search_paths)
    if short == UNKNOWN:
        return f"{__version__} (build unknown)"
    return f"{__version__}+{short}"


def build_info(env=None, search_paths=None) -> dict:
    sha, source = _resolve(env, search_paths)
    return {
        "version": __version__,
        "build_sha": sha,
        "build_sha_short": sha[:7] if sha != UNKNOWN else UNKNOWN,
        # Derived from the same resolution, so "build" can never
        # disagree with "build_sha" above.
        "build": (f"{__version__} (build unknown)" if sha == UNKNOWN
                  else f"{__version__}+{sha[:7]}"),
        "build_source": source,
    }
