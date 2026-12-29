"""Check the recorded upstream copy offline, including the four documented type deltas."""

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = json.loads((ROOT / "docs/model-engine-source.json").read_text(encoding="utf-8"))["files"]


@pytest.mark.parametrize("path", FILES)
def test_analysis_engine_blob(path: str) -> None:
    entry = FILES[path]
    content = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
    header = f"blob {len(content)}\0".encode("ascii")
    assert hashlib.sha1(header + content, usedforsecurity=False).hexdigest() == entry.get("local_blob", entry["blob"])
