#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Static frontend sanity check for the desktop / server packaging pipeline.

Validates that ``index.html`` only references ``/assets/*.js`` and
``/assets/*.css`` files that actually exist on disk. A mismatch here is the
most common cause of the "Preparing backend..." / blank-page bug reported in
GitHub issues #1064, #1065, #1050: vite re-builds with a new content hash,
but the packaging step picks up a stale ``static/`` directory or copies the
files out of sync, so the browser receives a 404 (often as JSON) for the
main bundle and refuses to execute it.

The reference parsing / de-duplication / on-disk probing lives in
``src.webui_frontend.py`` (standard library only) and is shared with the
backend startup self-check in ``api.app``; this script keeps the index
lookup, read and exit-code semantics and stays runnable by pathname from
any cwd, before Python dependencies are installed.

Usage:
    python scripts/check_static_assets.py [<static_dir>]

Exits 0 when consistent, non-zero with a human-readable message otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Tuple

# Resolve the repo root relative to this script so the repository-local
# ``src`` package stays importable no matter which cwd the packaging
# pipeline runs the script from. Insert unconditionally at the front: a
# pre-set PYTHONPATH may already contain this repo behind an older
# checkout, and the guard would then leave that stale ``src`` shadowing
# the one that has ``webui_frontend``.
_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from src.webui_frontend import resolve_index_asset_refs  # noqa: E402


def check_static_dir(static_dir: Path) -> Tuple[List[str], List[str]]:
    """
    Inspect ``static_dir`` and return ``(referenced, missing)``.

    ``referenced`` is the list of ``/assets/...`` paths declared in
    ``index.html``. ``missing`` is the subset that does not exist on disk.
    Raises ``FileNotFoundError`` if ``index.html`` itself is missing.
    """
    index_html_path = static_dir / "index.html"
    if not index_html_path.is_file():
        raise FileNotFoundError(f"index.html not found under {static_dir}")

    html = index_html_path.read_text(encoding="utf-8", errors="replace")
    return resolve_index_asset_refs(html, static_dir)


def main(argv: List[str]) -> int:
    if len(argv) > 1:
        static_dir = Path(argv[1]).resolve()
    else:
        static_dir = (_REPO_ROOT / "static").resolve()

    print(f"[check_static_assets] inspecting {static_dir}")

    try:
        referenced, missing = check_static_dir(static_dir)
    except FileNotFoundError as exc:
        print(f"[check_static_assets] ERROR: {exc}", file=sys.stderr)
        print(
            "[check_static_assets] Hint: build the frontend first via "
            "`cd apps/dsa-web && npm install && npm run build`.",
            file=sys.stderr,
        )
        return 2

    if not referenced:
        print(
            "[check_static_assets] WARNING: index.html does not reference any "
            "/assets/* files; this is unusual for a vite build.",
            file=sys.stderr,
        )
        return 0

    if missing:
        print(
            "[check_static_assets] ERROR: index.html references assets that "
            "are not present on disk:",
            file=sys.stderr,
        )
        for ref in missing:
            print(f"  - {ref}", file=sys.stderr)
        print(
            "[check_static_assets] This produces a blank page on first load "
            "(see GitHub #1064 / #1065). Re-run the frontend build and make "
            "sure the packaging step copies the freshly generated static/ "
            "directory.",
            file=sys.stderr,
        )
        return 1

    print(
        f"[check_static_assets] OK: {len(referenced)} asset reference(s) "
        f"resolved successfully."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
