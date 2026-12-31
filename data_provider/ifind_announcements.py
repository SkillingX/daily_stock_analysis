"""iFinD 公告目录。只读元数据，不下载正文，不进入网页新闻或模型上下文。"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from data_provider import ifind_http_daily_adapter as http
from src.core.research_run import SPECIALTY_CLOSING_RESERVE_SECONDS, ResearchStopped, current_research
from src.patches.eastmoney_patch import request_deadline

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_ENDPOINT = "https://quantapi.51ifind.com/api/v1/report_query"
_FIELDS = ("thscode", "seq", "reportTitle", "ctime", "reportDate")
_UNSAFE = re.compile(r"(?i)://|www\.|[/\\]{2}|[?&=]|<|>|[\x00-\x1f]|(?:token|signature|pdfurl)\s*[:：]")


def _parse(payload: dict[str, object], identity: str, start: datetime, end: datetime) -> dict[str, Any]:
    """ctime 按上海本地时间解释，首尾均复核。保留供应商原始秒精度和公告日。"""
    tables = payload.get("tables")
    volume = payload.get("dataVol")
    if not isinstance(tables, list):
        raise ValueError("missing tables")
    entries: dict[tuple[str, str, str, str], dict[str, str]] = {}
    invalid = total = excluded = 0
    for group in tables:
        columns = group.get("table") if isinstance(group, dict) else None
        if not isinstance(columns, dict) or not all(isinstance(columns.get(k), list) for k in _FIELDS):
            invalid += 1
            continue
        sizes = [len(columns[k]) for k in _FIELDS]
        if len(set(sizes)) != 1 or not sizes[0]:
            invalid += 1
            continue
        for code, seq, title, ctime, day in zip(*(columns[k] for k in _FIELDS)):
            total += 1
            if (code != identity or not isinstance(seq, (str, int, Decimal)) or not re.fullmatch(r"[0-9]{1,30}", str(seq))
                    or not isinstance(title, str) or not title.strip() or len(title) > 512 or _UNSAFE.search(title)
                    or not isinstance(ctime, str) or not isinstance(day, str)):
                invalid += 1
                continue
            try:
                stamp = datetime.strptime(ctime, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_SHANGHAI)
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError:
                invalid += 1
                continue
            if not start <= stamp <= end:
                excluded += 1
                continue
            # 不凭标题猜测撤回对象。保留同序号的全部版本及实际时间。
            action = next((x for x in ("撤回", "撤销", "更正", "修订", "补充") if x in title), "")
            entries[str(seq), ctime, day, title.strip()] = {
                "security": identity, "seq": str(seq), "title": title.strip(), "published_at": ctime,
                "report_date": day, "action": action,
            }
    items = sorted(entries.values(), key=lambda a: (a["published_at"], a["seq"]), reverse=True)
    if not total and (volume != 0 or isinstance(volume, bool) or invalid or tables):
        raise ValueError("unconfirmed empty")
    truncated = bool(total >= 500 or payload.get("hasMore") or payload.get("nextPage")
                     or str(payload.get("total", "")).isdigit() and int(str(payload["total"])) > total)
    return {
        "status": "partial" if invalid or excluded or truncated else "ok" if items else "empty",
        "source": "ifind", "items": items[:500], "invalid_rows": invalid,
        "outside_window": excluded, "truncated": truncated, "body_verified": False,
        "time_basis": "ctime_assumed_Asia/Shanghai", "start": start.isoformat(), "end": end.isoformat(),
    }


def query_catalog(identity: str, start: datetime, end: datetime, refresh: str, deadline: float) -> dict[str, Any]:
    from data_provider.ifind_daily_adapter import check_attempt_alive

    if http.http_qualified_identity(identity) != identity or not start.tzinfo or not end.tzinfo or end < start:
        raise ValueError("invalid announcement window or identity")
    start, end = start.astimezone(_SHANGHAI), end.astimezone(_SHANGHAI)
    body = json.dumps({
        "codes": identity,
        # 顶层 cTime 参数会被供应商静默忽略。公告日宽窗仅限制异常回包规模。
        "functionpara": {"begincTime": start.strftime("%Y-%m-%d %H:%M:%S"),
                         "endcTime": end.strftime("%Y-%m-%d %H:%M:%S")},
        "beginrDate": (start.date() - timedelta(days=7)).isoformat(),
        "endrDate": (end.date() + timedelta(days=7)).isoformat(),
        "outputpara": "reportDate:Y,thscode:Y,secName:N,ctime:Y,reportTitle:Y,pdfURL:N,seq:Y",
    }).encode()
    outer = request_deadline.get()
    token = request_deadline.set(min(outer, deadline) if outer is not None else deadline)
    try:
        check_attempt_alive()
        for retry in (False, True):
            access = http._resolve_access_token(refresh, force_refresh=retry)
            check_attempt_alive()
            status, raw = http._http_api_curl_post(_ENDPOINT, {
                "Content-Type": "application/json", "access_token": access, "ifindlang": "cn"
            }, body, label="announcements")
            if status not in (401, 403):
                break
        check_attempt_alive()
        if status != 200:
            raise http.DataFetchError("announcement HTTP failure")
        payload = http._parse_json_payload(raw, label="announcements")
        http._require_zero_errorcode(payload, identity, access_token=access, extra_secrets=(refresh,))
        return _parse(payload, identity, start, end)
    finally:
        request_deadline.reset(token)


def report_catalog(code: str, config: Any) -> dict[str, Any] | None:
    """报告完成后独立读取一次。失败仅影响目录，不改变模型采纳证据。"""
    if getattr(config, "ifind_http_announcements", False) is not True:
        return None
    identity = http.http_qualified_identity(code)
    failed: dict[str, Any] = {"source": "ifind", "status": "unavailable", "items": [], "body_verified": False}
    if not identity or not config.ifind_http_eligible:
        return failed
    run = current_research.get()
    end = datetime.now(_SHANGHAI).replace(microsecond=0)
    start = (end - timedelta(days=config.get_effective_news_window_days() - 1)).replace(hour=0, minute=0, second=0)
    limit = monotonic() + min(8.0, config.ifind_http_timeout_seconds)
    if run:
        limit = min(limit, run.deadline - SPECIALTY_CLOSING_RESERVE_SECONDS)
        if run.stop_reason or run.finalized or limit <= monotonic():
            return failed

    def fetch() -> dict[str, Any]:
        return query_catalog(str(identity), start, end, config.ifind_http_refresh_token, limit)

    try:
        return run.single_fetch(f"announcement:{identity}:{start}", fetch, timeout=max(0, limit - monotonic())) if run else fetch()
    except (ResearchStopped, http.DataFetchError, ValueError, TimeoutError, OSError):
        return failed
