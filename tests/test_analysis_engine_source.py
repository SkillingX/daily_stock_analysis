"""Check the recorded upstream copy offline, including the four documented type deltas."""

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "docs/model-engine-source.json").read_text(encoding="utf-8"))
FILES = MANIFEST["files"]


@pytest.mark.parametrize("path", FILES)
def test_analysis_engine_blob(path: str) -> None:
    entry = FILES[path]
    content = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
    header = f"blob {len(content)}\0".encode("ascii")
    assert hashlib.sha1(header + content, usedforsecurity=False).hexdigest() == entry.get("local_blob", entry["blob"])


def test_sync_scope_excludes_local_and_selective_code() -> None:
    protected = set(MANIFEST["local"]) | set(MANIFEST["selective"])
    assert not protected.intersection(FILES)
    assert {"src/llm/analysis_transport.py", "src/llm/generation_params.py"} <= protected
    assert "src/agent/llm_adapter.py" in MANIFEST["selective"]
    assert {p.relative_to(ROOT).as_posix() for p in (ROOT / "src/llm").glob("*.py")} <= protected | set(FILES)
    for path in protected:
        assert (ROOT / path).is_file(), path
