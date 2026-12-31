"""目录、时间窗和授权边界。只替换 iFinD HTTPS 传输。"""
import json
from datetime import datetime, timedelta
from time import monotonic

import pytest

from data_provider import ifind_announcements as ann
from src.config import Config
from src.core.research_run import ResearchRun
from src.services.report_input_status import compose_report_run_metadata, parse_report_run_metadata


def test_catalog_when_off_or_ineligible(monkeypatch):
    monkeypatch.setattr(ann.http, "_resolve_access_token", lambda *a, **k: pytest.fail("unexpected"))
    assert ann.report_catalog("600519", Config()) is None
    with pytest.raises(ValueError, match="ANNOUNCEMENTS"):
        Config(ifind_http_announcements=True)
    cfg = Config(data_source_profile="choice", enable_ifind_http_api=True,
                 ifind_http_refresh_token="fixture", ifind_http_announcements=True)
    assert ann.report_catalog("000001.SH", cfg)["status"] == "unavailable"


def test_publication_replay_versions_and_history(monkeypatch):
    now = datetime(2026, 12, 31, 23, 59, 59, tzinfo=ann._SHANGHAI)
    begin = now.replace(day=2, hour=0, minute=0, second=0)
    rows = [
        ["600519.SH", i + 1, "公告", "2026-12-01 18:00:00" if i < 12 else "2026-12-04 18:00:00", "2026-12-07"]
        for i in range(229)
    ]
    rows[12][3] = "2026-12-02 00:00:00"
    rows[-1][3] = "2026-12-31 23:59:59"
    calls = []

    def post(url, headers, body, *, label):
        calls.append(json.loads(body))
        assert url.endswith("/report_query") and "pdfURL:N" in calls[-1]["outputpara"]
        assert calls[-1]["functionpara"]["begincTime"] == "2026-12-02 00:00:00"
        columns = dict(zip(ann._FIELDS, zip(*rows)))
        columns["pdfURL"] = ["https://fixture.invalid?token=SECRET"] * len(rows)
        return 200, json.dumps({"errorcode": 0, "tables": [{"table": columns}]}).encode()

    monkeypatch.setattr(ann.http, "_resolve_access_token", lambda *a, **k: "fixture")
    monkeypatch.setattr(ann.http, "_http_api_curl_post", post)

    def read():
        return ann.query_catalog("600519.SH", begin, now, "fixture", monotonic() + 5)

    first = read()
    assert first["outside_window"] == 12 and len(first["items"]) == 217
    rows.extend([["600519.SH", 13, title, stamp, "2026-12-31"] for title, stamp in [
        ("更正", "2026-12-30 17:00:00"), ("撤回", "2026-12-31 08:00:00"),
        ("泄露 https://example.com?a=SECRET", "2026-12-31 09:00:00"), ("", "2026-12-31 08:00:00")]])
    later = read()
    assert later["status"] == "partial" and later["invalid_rows"] == 2
    assert {x["action"] for x in later["items"] if x["seq"] == "13"} == {"", "更正", "撤回"}
    meta = compose_report_run_metadata(news_outcome={"status": "unavailable"}, quote_provenance=None,
                                       query_id="fixture", stock_code="600519", announcements=first)
    saved = json.dumps(meta)
    assert "SECRET" not in saved and "SECRET" not in json.dumps(later)
    restored = parse_report_run_metadata(saved)
    assert restored["announcements"] == first and not restored["adopted_news"]
    assert restored["news"]["status"] == "unavailable" and not first["body_verified"]


def test_one_report_one_request(monkeypatch):
    cfg = Config(data_source_profile="choice", enable_ifind_http_api=True,
                 ifind_http_refresh_token="fixture", ifind_http_announcements=True)
    calls = []
    monkeypatch.setattr(ann.http, "_resolve_access_token", lambda *a, **kw: "test")

    def post(*args, **kwargs):
        calls.append(1)
        return 200, b'{"errorcode":0,"dataVol":0,"tables":[]}'

    monkeypatch.setattr(ann.http, "_http_api_curl_post", post)
    with ResearchRun(1).bind():
        assert ann.report_catalog("600519", cfg)["status"] == "unavailable"
        assert not calls
    with ResearchRun(90).bind():
        for _ in range(2):
            assert ann.report_catalog("600519", cfg)["status"] == "empty"
    assert len(calls) == 1
    now = datetime.now(ann._SHANGHAI)
    with pytest.raises(ValueError):
        ann._parse({"tables": [], "dataVol": 4}, "600519.SH", now, now)
    assert ann._parse({"tables": [], "dataVol": 0, "hasMore": True}, "600519.SH",
                      now - timedelta(days=1), now)["status"] == "partial"
