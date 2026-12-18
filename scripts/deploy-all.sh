#!/usr/bin/env bash
# ===================================
# daily_stock_analysis 完整部署 + 验证脚本
# 用途: git pull → 部署 → E2E测试 → 调度状态检测 → 报告
# ===================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONTEND_DIR="$APP_DIR/apps/dsa-web"
VENV_DIR="$APP_DIR/venv"
LOG_DIR="$APP_DIR/logs"
REPORTS_DIR="$APP_DIR/reports"
DEPLOY_REPORT="$APP_DIR/e2e_deployment_test_report.md"
BASE_URL="${DEPLOY_BASE_URL:-https://agentrade.space}"

cd "$APP_DIR"

# 颜色
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
info()  { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()   { echo -e "${GREEN}[OK]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
fail() { echo -e "${RED}[FAIL]${NC} $1"; }

section() {
    echo ""
    echo "========================================"
    echo -e "${GREEN}$1${NC}"
    echo "========================================"
}

# =============================================
# 0. 前置检查
# =============================================
section "0. 前置检查"

if ! git remote get-url origin &>/dev/null; then
    fail "不是 git 仓库或无 origin"
    exit 1
fi
ok "Git 仓库正常"

# =============================================
# 1. Git Pull 同步
# =============================================
section "1. Git Pull 同步远程仓库"

LOCAL=$(git rev-parse HEAD)
git fetch origin main
REMOTE=$(git rev-parse origin/main)

if [ "$LOCAL" = "$REMOTE" ]; then
    ok "已是最新，无需更新 (${LOCAL:0:7})"
else
    git pull origin main
    ok "已更新 ${LOCAL:0:7} → $(git rev-parse --short HEAD)"
fi

# =============================================
# 2. 部署
# =============================================
section "2. 部署"

# 2.1 停止旧服务
OLD_PID=$(pgrep -f "venv/bin/python.*main.py.*--serve-only" 2>/dev/null || true)
if [ -n "$OLD_PID" ]; then
    info "停止旧服务 PID=$OLD_PID ..."
    kill "$OLD_PID" 2>/dev/null || true
    sleep 2
    kill -9 "$OLD_PID" 2>/dev/null || true
    ok "旧服务已停止"
else
    info "未发现运行中的服务"
fi

# 2.2 前端构建
info "构建前端..."
if [ -f "$FRONTEND_DIR/package.json" ]; then
    npm --prefix "$FRONTEND_DIR" ci --silent 2>&1 | tail -3
    npm --prefix "$FRONTEND_DIR" run build --silent 2>&1 | tail -5
    ok "前端构建完成"
else
    warn "未找到前端项目，跳过"
fi

# 2.3 Python 依赖
info "安装Python依赖..."
if [ ! -f "$VENV_DIR/bin/activate" ]; then
    python3 -m venv "$VENV_DIR"
fi
source "$VENV_DIR/bin/activate"
pip install --no-cache-dir -r requirements.txt -q 2>&1 | tail -3
ok "依赖就绪"

# 2.4 启动服务
mkdir -p "$LOG_DIR" "$REPORTS_DIR"
nohup "$VENV_DIR/bin/python" main.py --serve-only --host 0.0.0.0 --port 8000 \
    > "$LOG_DIR/deploy_stdout.log" 2>&1 &
NEW_PID=$!
ok "服务已启动 PID=$NEW_PID"

# 2.5 健康检查
info "等待服务就绪..."
for i in $(seq 1 60); do
    if curl -sf http://localhost:8000/health > /dev/null 2>&1; then
        ok "服务就绪 (${i}s)"
        break
    fi
    if [ "$i" -eq 60 ]; then
        fail "服务未在 60s 内响应"
        exit 1
    fi
    sleep 1
done

# =============================================
# 3. 部署验证
# 必检失败 → 继续完成其余检查与报告，最后退出非零；可选检查失败仅记为跳过
# =============================================
section "3. 部署验证"

FAILED=0; PASSED=0; SKIPPED=0; ROWS=""

# record <必检|可选|观测> <检查项> <目标> <✅|⚠️|❌> <详情>：同一行写入报告表格与终端输出
record() {
    ROWS+="| $1 | $2 | $3 | $4 | $5 |"$'\n'
    case $4 in
        ✅)
            ok "$2 → $5"
            if [ "$1" = "必检" ]; then PASSED=$((PASSED+1)); fi ;;
        ⚠️)
            warn "$2 → $5"
            if [ "$1" = "可选" ]; then SKIPPED=$((SKIPPED+1)); fi ;;
        *)
            fail "$2 → $5"
            if [ "$1" = "必检" ]; then FAILED=$((FAILED+1)); fi ;;
    esac
}

# 校验 JSON 载荷字段形状：参数 key:type（类型 ok|int|list），合法空列表有效，通过时只输出摘要
validate() {
    python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit("JSON 解析失败")
if not isinstance(d, dict):
    sys.exit("载荷不是 JSON 对象")
bad, brief = [], []
for spec in sys.argv[1:]:
    k, t = spec.split(":")
    v = d.get(k)
    passed = v == "ok" if t == "ok" else type(v).__name__ == t
    if passed:
        brief.append(k + "=" + (str(len(v)) if t == "list" else str(v)))
    else:
        bad.append(k + "=" + type(v).__name__ + "(期望 " + t + ")")
if bad:
    sys.exit("载荷异常: " + ", ".join(bad))
print(", ".join(brief))
' "$@"
}

# probe <必检|可选> <检查项> <路径> <期望状态码> [key:type...]：显式区分 curl 退出码、HTTP 状态与载荷
probe() {
    local kind=$1 name=$2 path=$3 expect=$4 rc=0 out status body verdict detail
    shift 4
    out=$(curl -s --max-time 10 -w '\n%{http_code}' "$BASE_URL$path") || rc=$?
    status=${out##*$'\n'}; body=${out%$'\n'*}
    if [ "$rc" -ne 0 ]; then
        verdict=❌; detail="curl 退出码 $rc"
    elif [ "$status" != "$expect" ]; then
        verdict=❌; detail="HTTP $status(期望 $expect)"
        case $status in 401|403) detail+="，鉴权失败" ;; esac
    elif [ $# -eq 0 ]; then
        verdict=✅; detail="HTTP $status"
    else
        detail=$(printf '%s' "$body" | validate "$@" 2>&1) && verdict=✅ || verdict=❌
    fi
    if [ "$kind" = "可选" ] && [ "$verdict" = "❌" ]; then
        verdict=⚠️; detail="跳过：$detail"
    fi
    record "$kind" "$name" "$BASE_URL$path" "$verdict" "$detail"
}

probe 必检 首页 / 200
probe 必检 API文档 /docs 200
probe 必检 health /health 200 status:ok
probe 必检 api/health /api/health 200 status:ok
probe 必检 任务列表 /api/v1/analysis/tasks 200 total:int tasks:list
probe 必检 模型配置 /api/v1/agent/models 200 models:list
probe 必检 告警规则 /api/v1/alerts/rules 200 total:int items:list
probe 必检 策略技能 /api/v1/agent/skills 200 skills:list
probe 可选 历史记录 "/api/v1/history?limit=20" 200 items:list total:int
probe 可选 当月历史统计 "/api/v1/history?start_date=$(date +%Y-%m)-01&limit=100" 200 items:list total:int

# =============================================
# 4. 定时调度观测（仅记录；缺少证据记为未知，不影响退出码）
# =============================================
section "4. 定时调度状态观测"

SCHED_PID=$(pgrep -f "venv/bin/python.*main.py.*--schedule" || true)
# 多个 Scheduler 进程时 pgrep 逐行输出 PID，合并为一行以免拆断报告表格与终端输出
SCHED_PID=${SCHED_PID//$'\n'/, }
if [ -n "$SCHED_PID" ]; then
    record 观测 Scheduler进程 "pgrep -f 'main.py.*--schedule'" ✅ "运行中 PID=$SCHED_PID"
else
    record 观测 Scheduler进程 "pgrep -f 'main.py.*--schedule'" ⚠️ "未检测到进程，状态未知"
fi

SCHED_LOG="$LOG_DIR/scheduler_stdout.log"
TODAY=$(date +%Y-%m-%d)
if [ ! -f "$SCHED_LOG" ]; then
    record 观测 今日调度触发 logs/scheduler_stdout.log ⚠️ "日志缺失，未知"
    record 观测 下次调度时间 logs/scheduler_stdout.log ⚠️ "日志缺失，未知"
else
    TRIGGER=$(grep "定时任务.*开始执行.*$TODAY" "$SCHED_LOG" | tail -1) || true
    NEXT=$(grep "下次执行" "$SCHED_LOG" | tail -1 | sed 's/^.*下次执行//' | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}' | tail -1) || true
    if [ -n "$TRIGGER" ]; then
        record 观测 今日调度触发 logs/scheduler_stdout.log ✅ "已触发 $(echo "$TRIGGER" | grep -oE '[0-9]{2}:[0-9]{2}:[0-9]{2}' | head -1)"
    else
        record 观测 今日调度触发 logs/scheduler_stdout.log ⚠️ "无今日触发记录（可能为非交易日）"
    fi
    # 进程未运行时日志里的下次执行时间只是历史记录，不能当作调度健康证据
    if [ -z "$SCHED_PID" ]; then
        record 观测 下次调度时间 logs/scheduler_stdout.log ⚠️ "进程未运行，日志下次执行时间不可作为依据，未知"
    elif [ -n "$NEXT" ]; then
        record 观测 下次调度时间 logs/scheduler_stdout.log ✅ "$NEXT"
    else
        record 观测 下次调度时间 logs/scheduler_stdout.log ⚠️ "日志无下次执行时间，未知"
    fi
fi

# =============================================
# 5. 生成报告（必检失败也先完整写出，再退出）
# =============================================
section "5. 生成测试报告"

TOTAL=$((PASSED+FAILED))
{
    echo "# Daily Stock Analysis 部署测试报告"
    echo ""
    echo "**测试时间:** $(date '+%Y-%m-%d %H:%M') (北京时间)"
    echo "**部署域名:** $BASE_URL"
    echo "**部署方式:** 本机部署 (scripts/deploy-all.sh)"
    echo ""
    echo "---"
    echo ""
    echo "## 1. 同步结果"
    echo ""
    echo "| 项目 | 状态 | 详情 |"
    echo "|------|------|------|"
    echo "| 远程仓库同步 | $([ "$LOCAL" = "$REMOTE" ] && echo '✅ 已是最新' || echo '✅ 已更新') | \`${LOCAL:0:7} → $(git rev-parse --short HEAD)\` |"
    echo ""
    echo "---"
    echo ""
    echo "## 2. 部署结果"
    echo ""
    echo "| 项目 | 状态 | 详情 |"
    echo "|------|------|------|"
    echo "| 服务重启 | ✅ 完成 | PID=$NEW_PID |"
    echo "| 健康检查 | ✅ 通过 | 耗时${i}s |"
    echo ""
    echo "---"
    echo ""
    echo "## 3. 验证结果"
    echo ""
    echo "| 类型 | 检查项 | 目标 | 状态 | 详情 |"
    echo "|------|--------|------|------|------|"
    printf '%s' "$ROWS"
    echo ""
    echo "**必检通过: $PASSED/$TOTAL**（必检失败 → 退出码 1）；可选检查跳过 $SKIPPED 项（超时或载荷不可用，不影响退出码）；调度进程与日志仅作观测，缺少证据记为未知。"
    echo ""
    echo "---"
    echo ""
    echo "## 4. 测试结论"
    echo ""
    if [ "$FAILED" -eq 0 ]; then
        echo "**综合评估: ✅ 必检项全部通过（${PASSED}/${TOTAL}）**"
    else
        echo "**综合评估: ❌ 必检项失败 $FAILED 项（${PASSED}/${TOTAL}）**"
    fi
    echo ""
    echo "---"
    echo ""
    echo "## 5. 访问信息"
    echo ""
    echo "- WebUI: $BASE_URL/"
    echo "- API文档: $BASE_URL/docs"
    echo "- 健康检查: $BASE_URL/api/health"
} > "$DEPLOY_REPORT"

ok "报告已生成: $DEPLOY_REPORT"

# =============================================
# 完成
# =============================================
section "部署流程结束"
echo "  部署域名: $BASE_URL"
echo "  服务PID:  $NEW_PID"
echo "  测试报告: $DEPLOY_REPORT"
echo ""
if [ "$FAILED" -eq 0 ]; then
    ok "部署验证: 必检通过 ${PASSED}/${TOTAL}，可选跳过 $SKIPPED 项"
else
    fail "部署验证: 必检通过 ${PASSED}/${TOTAL}，失败 $FAILED 项，可选跳过 $SKIPPED 项（详见报告第 3 节）"
    exit 1
fi
