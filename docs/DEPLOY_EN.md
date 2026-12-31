# Deployment Guide

This document explains how to deploy the AI Stock Analysis System to a server.

## Model engine upgrades and rollback

The [source manifest](model-engine-source.json) pins the ZhuLinsen revision. Individual analysis, market reviews, channel probes, Agent turns, research, report extraction, image recognition, summaries and reranking use one engine for HTTP, JSON and SSE. Search, market data, notifications and schedules remain independent. See the [entry points and regression suites](llm-native-transport.md) in Chinese.

Keep existing `LITELLM_CONFIG`, `litellm_params`, channel names and legacy keys. Use explicit OpenAI-compatible Chat Completions endpoints. `LLM_NATIVE_TRANSPORT` no longer selects a different implementation. Do not install the LiteLLM SDK. The API handles manual jobs. Scheduled processes can select a dedicated deployment via `SCHEDULER_LITELLM_CONFIG`. [Role-specific fallback settings](LLM_CONFIG_GUIDE_EN.md) remain separate.

When a streaming request returns ordinary HTTP 200 JSON, the engine passes only allow-listed usage counts from the decoded object to the protocol error. Declared and detected JSON share the 32 MiB non-stream response limit. Oversized bodies are rejected. For streaming and non-streaming HTTP errors (400 and above), only declared JSON (`application/json`, `text/json` or `+json`) uses the 32 MiB cap. HTML and other error types retain the 64 KiB limit. The engine decodes larger JSON documents once and re-encodes only allow-listed usage and short error fields for upstream classification and redaction. This prevents the classifier from echoing the whole document. A 401 cannot authorize quota fallback. A 429 cannot trigger parameter recovery based on message text. Invalid numeric strings in usage details do not discard valid totals. Top-level `usage` takes precedence over `choices[0].usage`. The failed attempt and any fallback have separate audit rows. An explicit zero is preserved. Missing or unusable counts leave the normalized total NULL.

If parsing a non-streaming HTTP 200 response fails, the attempt remains failed. The audit row retains any allow-listed usage already observed for that request, without sending an additional request.

Once upstream carries equivalent evidence, drop the engine patch and its `local_blob` and `scope`, update the source test and rerun `test_analysis_json_instead_of_stream_falls_back_once_without_delivery` and `test_analysis_long_http_error_usage`. Reverting the entire accounting fix earlier restores the missing first count and requires no schema change.

Run in a clean worktree with the previous and candidate Git objects available. Set `NEW` to the full candidate SHA. The diff commands require jq.

```bash
M=docs/model-engine-source.json
OLD=$(jq -r .commit "$M")
python -m pytest tests/test_analysis_engine_source.py
git diff -M --name-status "$OLD" "$NEW" -- src/llm src/core/stock_execution_context.py src/agent/llm_adapter.py 'requirements*' pyproject.toml
git diff "$OLD" "$NEW" -- src/llm src/core/stock_execution_context.py src/agent/llm_adapter.py 'requirements*' pyproject.toml
```

Stop on drift, unexplained dependencies, deletions, renames or interface changes. Stage only mapped files in a temporary directory. Verify each source object against `git rev-parse "$NEW:$source"`. Review the four documented type adjustments, the usage change in `native_engine.py`, the selective Agent history changes and locally maintained files separately. Refresh the manifest and rerun its checks, type checks and business tests. Repeating the same revision should leave no diff.

In an isolated installation, use the private configuration for route validation. Run the frozen workflow with an empty environment file and no inherited provider credentials.

```bash
python scripts/check_tool_deps.py --routes
ENV_FILE=/dev/null python scripts/model_workflow_baseline.py --provider fixture --runs 1 --label new --expect-commit "$(git rev-parse HEAD)"
```

Preflight checks every selected deployment, including Agent and vision routes. Vision cannot borrow a quota reserve with the same alias. Compare `model_transport.loopback_requests`, `ledger_outbound` and `ledger_transport_observed` per sample. Check `effective_request_controls.wire_observed_loopback` for actual payload controls. Derived controls precede deployment policy. Inspect degraded dimensions even when the command succeeds. Use separate source trees for comparisons. Labels only identify runs.

Each retry uses the remaining budget and creates its own attempt. Once output or a tool fragment arrives, the call cannot be replayed. Tool history keeps matched pairs and drops account-specific fields when their origin is unknown or changes. Reported zero usage, missing fields and inferred totals remain distinct. Loopback results cannot validate live terminal frames, usage, tools or report quality. Verify live channels only with separate authorization.

For rollback restore the previous engine, application, manifest, dependencies, configuration and Web build together. Keep the database, reports and caches written by the candidate. Recheck usage, history, pinned linked reports, exports and schedule times. Cache hits should generate no new requests.

## Deployment Options Comparison

| Option | Pros | Cons | Recommended For |
|------|------|------|----------|
| **Docker Compose** ⭐ | One-click deploy, isolated environment, easy migration, easy upgrade | Requires Docker installation | **Recommended**: Most scenarios |
| **Direct Deployment** | Simple, no extra dependencies | Environment dependencies, migration difficulties | Temporary testing |
| **Systemd Service** | System-level management, auto-start on boot | Complex configuration | Long-term stable operation |
| **Supervisor** | Process management, auto-restart | Requires additional installation | Multi-process management |

**Conclusion: Docker Compose is recommended for the fastest and most convenient migration!**

---

## Option 1: Docker Compose Deployment (Recommended)

### 1. Install Docker

```bash
# Ubuntu/Debian
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER

# CentOS
sudo yum install -y docker docker-compose
sudo systemctl start docker
sudo systemctl enable docker
```

### 2. Prepare Configuration Files

```bash
# Clone code (or upload code to server)
git clone <your-repo-url> /opt/stock-analyzer
cd /opt/stock-analyzer

# Copy and edit configuration file
cp .env.example .env
vim .env  # Fill in real API Keys and configuration
```

### 3. One-Click Start

```bash
# Build and start
docker-compose -f ./docker/docker-compose.yml up -d

# View logs
docker-compose -f ./docker/docker-compose.yml logs -f

# View running status
docker-compose -f ./docker/docker-compose.yml ps
```

### 4. Common Management Commands

```bash
# Stop services
docker-compose -f ./docker/docker-compose.yml down

# Restart services
docker-compose -f ./docker/docker-compose.yml restart

# Redeploy after code update
git pull
docker-compose -f ./docker/docker-compose.yml build --no-cache
docker-compose -f ./docker/docker-compose.yml up -d

# Enter container for debugging
docker-compose -f ./docker/docker-compose.yml exec -u dsa stock-analyzer bash

# Manually run analysis once
docker-compose -f ./docker/docker-compose.yml exec -u dsa stock-analyzer python main.py --no-notify
```

### 5. Data Persistence

Data is automatically saved to host directories:
- `./data/` - Database files
- `./logs/` - Log files
- `./reports/` - Analysis reports

Jinja report templates ship with the image at `/app/templates` (issue #178): rendering of ordinary, deep-research and specialty reports inside the container reads the image-bundled templates and does not require mounting the source tree or template directory. `REPORT_TEMPLATES_DIR` is consumed only by the ordinary report renderer; point it at a mounted directory to replace ordinary-report templates, while deep-research and specialty templates always use the bundled directory.

### 6. Permissions

The Docker image startup entrypoint automatically creates and fixes ownership for the mounted `./data`, `./logs`, and `./reports` directories, then drops privileges to the non-root `dsa` user (UID 1000). Normal deployments do not require manual host-side `chown` / `chmod`.

If you explicitly set `--user` / Compose `user:`, or use read-only mounts, rootless Docker, NFS, or another environment that prevents the container from fixing ownership, make sure the actual runtime user can write to these directories.

---

## Option 2: Direct Deployment

### 1. Install Python Environment

```bash
# Install Python 3.10+
sudo apt update
sudo apt install -y python3.10 python3.10-venv python3-pip

# Create virtual environment
python3.10 -m venv /opt/stock-analyzer/venv
source /opt/stock-analyzer/venv/bin/activate
```

### 2. Install Dependencies

```bash
cd /opt/stock-analyzer
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 3. Configure Environment Variables

```bash
cp .env.example .env
vim .env  # Fill in configuration
```

### 4. Run

```bash
# Single run
python main.py

# Scheduled task mode (foreground)
python main.py --schedule

# Background run (using nohup)
nohup python main.py --schedule > /dev/null 2>&1 &
```

### 5. One-shot Local Deploy Script and Verification

`scripts/deploy-all.sh` runs the Git sync, frontend build, dependency install and service restart on the host, waits for `/health`, then enters the verification phase and writes `e2e_deployment_test_report.md` at the repository root. Checks fall into three classes, and the terminal output, report table and exit code all come from the same set of results:

- **Required**: home page, API docs, `/health`, `/api/health`, task list, model config, alert rules, strategy skills. A check passes only when both the HTTP status and the JSON field shapes are as expected (model config is validated against the `models` list; an empty list is valid). With admin auth enabled, requests without credentials are reported as auth failures. A required failure still runs the remaining checks and writes the complete report, then exits with code 1; all required checks passing exits 0.
- **Optional**: history list and current-month history stats. Timeouts or unusable payloads are recorded as skipped and do not affect the exit code.
- **Observed**: scheduler process, today's trigger, next scheduled run. Recorded only; missing evidence is reported as unknown, does not affect the exit code and does not mean the scheduler is healthy.

The target defaults to `https://agentrade.space` and can be overridden with the `DEPLOY_BASE_URL` environment variable. The script prints only verdicts and count summaries, never credentials or the full model config.

---

## Option 3: Systemd Service

Create systemd service file for auto-start on boot and auto-restart:

### 1. Create Service File

```bash
sudo vim /etc/systemd/system/stock-analyzer.service
```

Contents:
```ini
[Unit]
Description=AI Stock Analysis System
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/stock-analyzer
Environment="PATH=/opt/stock-analyzer/venv/bin"
ExecStart=/opt/stock-analyzer/venv/bin/python main.py --schedule
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

### 2. Start Service

```bash
# Reload configuration
sudo systemctl daemon-reload

# Start service
sudo systemctl start stock-analyzer

# Enable auto-start on boot
sudo systemctl enable stock-analyzer

# View status
sudo systemctl status stock-analyzer

# View logs
journalctl -u stock-analyzer -f
```

---

## Configuration Guide

### Required Configuration

| Config Item | Description | How to Get |
|--------|------|----------|
| `ANSPIRE_API_KEYS` / `AIHUBMIX_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | Configure at least one AI model key; Anspire or AIHubMix is recommended first | Provider console |
| `STOCK_LIST` | Watchlist | Comma-separated stock codes |
| Notification channel | Configure at least one, such as WeChat Work, Feishu, Telegram, or email | Notification provider |

### Optional Configuration

| Config Item | Default | Description |
|--------|--------|------|
| `SCHEDULE_ENABLED` | `false` | Enable scheduled tasks |
| `SCHEDULE_TIME` | `18:00` | Daily execution time |
| `MARKET_REVIEW_ENABLED` | `true` | Enable market review |
| `ANSPIRE_API_KEYS` | - | Anspire LLM gateway (recommended) |
| `AIHUBMIX_KEY` | - | AIHubMix one-key multi-model access (recommended) |
| `CODING_PLAN_SEARCH_PROVIDER` | `minimax` (default), `zhipu` or `volc`. [Setup](coding-plan-search.md) | Optional |
| `MINIMAX_API_KEYS` | - | MiniMax Coding Plan Web Search (optional) |
| `ANSPIRE_API_KEYS` / `SERPAPI_API_KEYS` / `BOCHA_API_KEYS` / `BRAVE_API_KEYS` / `SEARXNG_BASE_URLS` / `SEARXNG_PUBLIC_INSTANCES_ENABLED` | - | Retired: search converged to the coding-plan entry; residual config is read for compatibility only and never triggers requests (search only; `ANSPIRE_API_KEYS` still feeds the Anspire LLM gateway) |

---

## Proxy Configuration

If server is in mainland China, accessing Gemini API requires proxy:

### Docker Method

Edit `docker-compose.yml`:
```yaml
environment:
  - http_proxy=http://your-proxy:port
  - https_proxy=http://your-proxy:port
```

### Direct Deployment Method

Edit top of `main.py`:
```python
os.environ["http_proxy"] = "http://your-proxy:port"
os.environ["https_proxy"] = "http://your-proxy:port"
```

---

## Monitoring & Maintenance

### View Logs

```bash
# Docker method
docker-compose -f ./docker/docker-compose.yml logs -f --tail=100

# Direct deployment
tail -f /opt/stock-analyzer/logs/stock_analysis_*.log
```

### Health Check

```bash
# Check process
ps aux | grep main.py

# Check recent reports
ls -la /opt/stock-analyzer/reports/
```

### Routine Maintenance

```bash
# Clean old logs (keep 7 days)
find /opt/stock-analyzer/logs -mtime +7 -delete

# Clean old reports (keep 30 days)
find /opt/stock-analyzer/reports -mtime +30 -delete
```

---

## FAQ

### 1. Docker build failed

```bash
# Clear cache and rebuild
docker-compose -f ./docker/docker-compose.yml build --no-cache
```

### 2. API access timeout

Check proxy configuration, ensure server can access Gemini API.

### 3. Database locked

```bash
# Stop service then delete lock file
rm /opt/stock-analyzer/data/*.lock
```

### 4. Insufficient memory

Adjust memory limits in `docker-compose.yml`:
```yaml
deploy:
  resources:
    limits:
      memory: 1G
```

---

## Quick Migration

Migrate from one server to another:

```bash
# Source server: Package
cd /opt/stock-analyzer
tar -czvf stock-analyzer-backup.tar.gz .env data/ logs/ reports/

# Target server: Deploy
mkdir -p /opt/stock-analyzer
cd /opt/stock-analyzer
git clone <your-repo-url> .
tar -xzvf stock-analyzer-backup.tar.gz
docker-compose -f ./docker/docker-compose.yml up -d
```

---

## Option 4: GitHub Actions Deployment (Serverless)

**The simplest option!** No server needed, leverages GitHub's free compute resources.

### Advantages
- ✅ **Completely free** (2000 minutes/month)
- ✅ **No server needed**
- ✅ **Auto-scheduled execution**
- ✅ **Zero maintenance cost**

### Limitations
- ⚠️ Stateless (fresh environment each run)
- ⚠️ Scheduled timing may have few minutes delay
- ⚠️ Cannot provide HTTP API

### Deployment Steps

#### 1. Create GitHub Repository

```bash
# Initialize git (if not already)
cd /path/to/daily_stock_analysis
git init
git add .
git commit -m "Initial commit"

# Create GitHub repo and push
# After creating new repo on GitHub web:
git remote add origin https://github.com/your-username/daily_stock_analysis.git
git branch -M main
git push -u origin main
```

#### 2. Configure Secrets (Important!)

Go to repo page → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**

Add these Secrets:

| Secret Name | Description | Required |
|------------|------|------|
| `ANSPIRE_API_KEYS` | Anspire Open API Key (Anspire LLM gateway) | Recommended |
| `AIHUBMIX_KEY` | AIHubMix API Key (one key for multiple model families) | Recommended |
| `ANTHROPIC_API_KEY` | Anthropic API Key | Optional |
| `GEMINI_API_KEY` | Gemini AI API Key | Optional |
| `OPENAI_API_KEY` | OpenAI-compatible API Key | Optional |
| `WECHAT_WEBHOOK_URL` | WeChat Work Bot Webhook | Optional* |
| `FEISHU_WEBHOOK_URL` | Feishu Bot Webhook | Optional* |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot Token | Optional* |
| `TELEGRAM_CHAT_ID` | Telegram Chat ID | Optional* |
| `TELEGRAM_MESSAGE_THREAD_ID` | Telegram Topic ID | Optional* |
| `EMAIL_SENDER` | Sender email | Optional* |
| `EMAIL_PASSWORD` | Email authorization code | Optional* |
| `SERVERCHAN3_SENDKEY` | ServerChan v3 Sendkey | Optional* |
| `CUSTOM_WEBHOOK_URLS` | Custom Webhook (comma-separated for multiple) | Optional* |
| `STOCK_LIST` | Watchlist, e.g., `600519,300750` | ✅ |
| `MINIMAX_API_KEYS` | MiniMax Coding Plan Web Search | Optional |
| `CODING_PLAN_SEARCH_PROVIDER` / `LLM_ZHIPU_API_KEY` | `minimax` (default), `zhipu` or `volc`. [Setup](coding-plan-search.md) | Optional |
| `ANSPIRE_API_KEYS` / `SERPAPI_API_KEYS` / `BOCHA_API_KEYS` / `BRAVE_API_KEYS` / `SEARXNG_BASE_URLS` / `SEARXNG_PUBLIC_INSTANCES_ENABLED` | Retired: search converged to the coding-plan entry; residual config is read for compatibility only and never triggers requests (search only; `ANSPIRE_API_KEYS` still feeds the Anspire LLM gateway) | Retired |
| `TUSHARE_TOKEN` | Tushare Token | Optional |
| `GEMINI_MODEL` | Model name (default gemini-2.0-flash) | Optional |

> *Note: Configure at least one notification channel, multiple channels supported for simultaneous push

#### 3. Verify Workflow File

Ensure `.github/workflows/00-daily-analysis.yml` file exists and is committed:

```bash
git add .github/workflows/00-daily-analysis.yml
git commit -m "Add GitHub Actions workflow"
git push
```

#### 4. Manual Test Run

1. Go to repo page → **Actions** tab
2. Select **"Daily Stock Analysis"** workflow
3. Click **"Run workflow"** button
4. Select run mode:
   - `full` - Full analysis (stocks + market)
   - `market-only` - Market review only
   - `stocks-only` - Stock analysis only
5. Click green **"Run workflow"** button

#### 5. View Execution Logs

- Actions page shows run history
- Click specific run record to view detailed logs
- Analysis reports are saved as Artifacts for 30 days

### Schedule Details

Default configuration: **Monday to Friday, 18:00 Beijing Time** auto-execution

Modify time: Edit cron expression in `.github/workflows/00-daily-analysis.yml`:

```yaml
schedule:
  - cron: '0 10 * * 1-5'  # UTC time, +8 = Beijing time
```

Common cron examples:
| Expression | Description |
|--------|------|
| `'0 10 * * 1-5'` | Mon-Fri 18:00 (Beijing) |
| `'30 7 * * 1-5'` | Mon-Fri 15:30 (Beijing) |
| `'0 10 * * *'` | Daily 18:00 (Beijing) |
| `'0 2 * * 1-5'` | Mon-Fri 10:00 (Beijing) |

### Modify Watchlist

Method 1: Modify repo Secret `STOCK_LIST`

Method 2: Modify code directly then push:
```bash
# Modify .env.example or set default value in code
git commit -am "Update stock list"
git push
```

### FAQ

**Q: Why isn't the scheduled task running?**
A: GitHub Actions scheduled tasks may have 5-15 minute delays, and only trigger when repo has activity. Long periods without commits may cause workflow to be disabled.

**Q: How to view historical reports?**
A: Actions → Select run record → Artifacts → Download `analysis-reports-xxx`

**Q: Is the free quota enough?**
A: Each run takes about 2-5 minutes, 22 workdays per month = 44-110 minutes, well below the 2000 minute limit.

---

**Wishing you a smooth deployment!**

For local announcement metadata only, enable the choice profile and standard iFinD HTTP credentials, set `IFIND_HTTP_ANNOUNCEMENTS=true` and restart. Disabled by default. No PDF download or forwarding to models.

News deduplication follows upstream f697714e after relevance checks, retaining local diagnostics, windows, dates and signed figures. Set `NEWS_VERIFY_SOURCE_DATES=true` and restart to check missing dates on approved HTTPS hosts (two articles, shared three-second budget per search). Conflicts, forbidden redirects and 403 responses do not supply dates. Disable to roll back.

For volc only, configure VOLC_SEARCH_API_KEY and a positive VOLC_SEARCH_DAILY_LIMIT. ZHIPU_FALLBACK_DAILY_LIMIT and LLM_ZHIPU_API_KEY allow one transient-error fallback. Both limits default to zero. Share the same SQLite file and limits across processes. Set both to zero, restore the previous provider and restart all workers to roll back.
