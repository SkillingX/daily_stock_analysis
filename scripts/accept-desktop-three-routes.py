# -*- coding: utf-8 -*-
"""Windows 候选桌面产物的深研/基本面真实路由验收（Issue #179/#178 补充）。

对已运行的候选 backend（accept-desktop-windows.ps1 场景的自动重启或
手动启动实例）发起真实 live API 请求并断言模板正文：

- 基本面 ``POST /api/v1/fundamentals/generate``：HTTP 200 且正文含
  「四、财务体检」。
- 深研 ``POST /api/v1/deep-research/generate/stream``：SSE 终态为
  type=done（status 为 done/partial/completed/success 之一）且含
  ``report_id`` 与真实模板正文标记。

环回模型与私有配置由调用方注入（与 replay-178-ordinary-cli.py 同一
边界：私有 DATABASE_PATH/ENV_FILE、无生产钩子）。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

FUNDAMENTALS_MARKER = "四、财务体检"
# 深研模板 v2 的实际评分表 heading：纯样本名只证明回显，不能证明
# 真实模板渲染，终态正文必须同时含两者。
DEEP_TEMPLATE_HEADING = "## 五、评分表：六维加权"


def post_json(opener, base: str, path: str, payload: dict, timeout: int = 120) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8") if payload else b""
    request = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


DEEP_MARKER = "深研验收样本"


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    # loopback-only opener（不走系统代理，目标仅为候选环回实例）。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # 基本面：实跑接口为 query 参数（replay-178-macos-routes.sh 同款）。
    query = urllib.parse.urlencode(
        {"stock_code": "600519", "stock_name": "专项验收样本", "force_refresh": "true"}
    )
    status, body = post_json(opener, base, f"/api/v1/fundamentals/generate?{query}", {})
    if status != 200:
        print(f"FAIL: fundamentals HTTP {status}: {body[:200]}", file=sys.stderr)
        return 1
    try:
        payload = json.loads(body)
        markdown = payload.get("markdown", "")
    except json.JSONDecodeError:
        markdown = ""
    if FUNDAMENTALS_MARKER not in body and FUNDAMENTALS_MARKER not in markdown:
        print("FAIL: fundamentals body missing 四、财务体检 template marker", file=sys.stderr)
        return 1
    print("fundamentals OK: HTTP 200 with 四、财务体检")

    # 深研：JSON body 带 dims/force_refresh；逐行解析 data: JSON。
    # 真实服务的终态事件是 type='done'（status 反映 result.status，
    # 正常完成可能是 'partial' 等，不是 status='done'）：以 type 判定
    # 终态，并在同一终态事件里检查 status、report_id 与真实模板正文
    # 标记。
    deep_payload = json.dumps(
        {
            "stock_code": "600519",
            "stock_name": "深研验收样本",
            "dims": ["technical"],
            "force_refresh": True,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/api/v1/deep-research/generate/stream",
        data=deep_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    terminal_event = None
    with opener.open(request, timeout=180) as response:
        start = time.monotonic()
        for raw_line in response:
            line = raw_line.decode("utf-8", "replace").strip()
            if time.monotonic() - start > 170:
                break
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[len("data:"):].strip())
            except json.JSONDecodeError:
                continue
            if event.get("type") == "done":
                terminal_event = event
    if terminal_event is None:
        print("FAIL: deep stream has no terminal type=done event", file=sys.stderr)
        return 1
    status_value = terminal_event.get("status", "")
    if status_value not in ("done", "partial", "completed", "success"):
        print(
            f"FAIL: deep terminal event has unexpected status {status_value!r}",
            file=sys.stderr,
        )
        return 1
    if not terminal_event.get("report_id"):
        print("FAIL: deep terminal event missing report_id", file=sys.stderr)
        return 1
    markdown_value = terminal_event.get("markdown") or terminal_event.get("content") or ""
    if DEEP_MARKER not in markdown_value:
        print("FAIL: deep terminal event missing 深研验收样本 template marker", file=sys.stderr)
        return 1
    if DEEP_TEMPLATE_HEADING not in markdown_value:
        print(
            f"FAIL: deep terminal event missing real template heading ({DEEP_TEMPLATE_HEADING!r})",
            file=sys.stderr,
        )
        return 1
    print(f"deep OK: terminal type=done status={status_value} with report_id and real template body")
    return 0


if __name__ == "__main__":
    sys.exit(main())
