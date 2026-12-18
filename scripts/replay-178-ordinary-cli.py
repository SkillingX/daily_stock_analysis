"""Run the normal stock CLI with a loopback model and isolated cached prices.

Run inside an isolated candidate container, or pass a copied packaged backend
executable as arguments. The invoking process must point DATABASE_PATH at a
private database. No installed code or template files are modified.
"""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread

import pandas as pd

# 以 `python scripts/replay-178-ordinary-cli.py` 从任意 cwd 运行时，
# sys.path[0] 是 scripts/ 目录而非仓库根，`from src.storage import ...`
# 会 ModuleNotFoundError；显式把仓库根放进导入路径。
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


if not os.environ.get("DATABASE_PATH"):
    raise RuntimeError("A private, explicit DATABASE_PATH is required")

response = {
    "code": "600519",
    "name": "普通验收样本",
    "sentiment_score": 55,
    "trend_prediction": "震荡",
    "operation_advice": "观望",
    "decision_type": "hold",
    "confidence_level": "中",
    "analysis_summary": "普通报告验收正文",
    "risk_warning": "这是模板验收样本。",
    "dashboard": {
        "core_conclusion": {"one_sentence": "普通报告验收正文"},
        "investment_rationale": {"description": "模板验收模型输出"},
    },
}
paths = []


class FixtureHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        paths.append(self.path)
        payload = json.dumps({
            "id": "chatcmpl-offline-report-fixture", "object": "chat.completion",
            "created": 1797555600, "model": "fixture", "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(response, ensure_ascii=False)},
            }],
            "usage": {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40},
        }, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


from src.storage import DatabaseManager

bars = [
    {"date": trade_day.date(), "open": 120.0 + index * 0.03,
     "high": 120.5 + index * 0.03, "low": 119.5 + index * 0.03,
     "close": 120.2 + index * 0.03, "volume": 100000, "amount": 12_000_000}
    for index, trade_day in enumerate(pd.bdate_range(end=datetime.now().date(), periods=85))
]
db = DatabaseManager.get_instance()
assert db.save_daily_data(pd.DataFrame(bars), "600519", "TemplateReplay") == len(bars)
DatabaseManager.reset_instance()

with ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler) as server:
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    env = {**os.environ,
        "ENV_FILE": os.devnull, "AGENT_MODE": "false", "MARKET_REVIEW_ENABLED": "false",
        "LITELLM_MODEL": "openai/fixture", "LITELLM_LOCAL_MODEL_COST_MAP": "true",
        "OPENAI_API_KEY": "fixture-only", "OPENAI_BASE_URL": f"http://127.0.0.1:{port}/v1",
        "ENABLE_REALTIME_QUOTE": "false", "ENABLE_FUNDAMENTAL_PIPELINE": "false",
        "DAILY_MARKET_CONTEXT_ENABLED": "false",
        "REPORT_RENDERER_ENABLED": "true", "NO_PROXY": "127.0.0.1,localhost",
    }
    command = sys.argv[1:] or [sys.executable, "main.py"]
    result = subprocess.run(
        [*command, "--stocks", "600519", "--no-notify", "--no-market-review", "--force-run"],
        env=env, timeout=75, check=True, cwd=REPO_ROOT,
    )
    server.shutdown()
    thread.join(timeout=2)
    assert result.returncode == 0 and paths, paths
    print(json.dumps({"model_requests": paths}, ensure_ascii=False))
