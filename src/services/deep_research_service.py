# -*- coding: utf-8 -*-
"""深度投研报告编排服务（A股）。

职责（编排层，不含 LLM/数据获取细节）：
1. A 股代码校验与归一化（强制 cn 市场，拒绝港股/美股）。
2. 调用 :class:`DeepResearchExecutor` 生成报告（五层穿透 + 质量校验 + 降级）。
3. 报告存盘：Markdown 写文件（``reports/deep_research/``）+ 元数据写 SQLite
   （并发安全，替代易损坏的 index.json）。
4. 超额清理（删元数据同步删文件）。
5. 列表/详情/删除代理 + PDF 惰性生成入口。

不直接做 PDF 渲染（在 ``src/md2pdf.py``，P1 接入）；不直接跑 ReAct 循环（在 executor）。
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple, cast
from urllib.parse import urlparse

from src.config import Config, get_config
from src.services.stock_code_utils import normalize_research_code
from src.services.report_file_claim import claim_stock_report
from src.storage import get_db

logger = logging.getLogger(__name__)

# 专项报告站内链接（issue #124/#125 三专项）：深研导出的固定版本入口。PDF
# 作为单独附件打开时相对链接无效（WeasyPrint 会把相对链接写成不可用的
# hyperlink annotation）——仅在可信部署配置了站点基地址时改写为完整地址；
# 未配置时降级为可见版本文字，不保留相对 href。
_SPECIALTY_LINK_RE = re.compile(
    r"\[([^\]]+)\]\((/(?:fundamentals\?report=fd_\d{12}(?:_\d+)?"
    r"|financial-analysis\?report=fa_\d{14}(?:_\d+)?"
    r"|sector-analysis\?report=sa_\d{12}(?:_\d+|[a-hx]|\d+)?))\)"
)
# 链接文字中的版本号（issue #125 复审：新模板版本号在链接外的 code 内、
# 历史报告版本号在链接文字内——降级时精确保留一次）。
_SPECIALTY_ID_IN_TEXT_RE = re.compile(
    r"(?:fd_\d{12}(?:_\d+)?|fa_\d{14}(?:_\d+)?|sa_\d{12}(?:_\d+|[a-hx]|\d+)?)"
)


def _effective_site_base() -> Optional[str]:
    """当前有效站点基地址：单次读取并严格校验（未配置/非法返回 None）。

    严格 http(s) 站点地址（issue #126 复审）：空主机名（``:443``）、无法
    解析的端口、query/fragment/params 拼在升级链接中段会接出错误路由
    （``https://reports.example?source=pdf/api/...``、``https://host#home/
    api/...``）——一律不作为基地址，按现有文字定位降级并如实告警。
    """
    base = str(getattr(get_config(), "report_public_base_url", "") or "").strip().rstrip("/")
    if not base:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in base) \
            or "\\" in base or "<" in base or ">" in base \
            or "?" in base or "#" in base or ";" in base:
        # 统一空白/控制字符（urlparse 会吞 tab/CR/LF 但返回变量仍含原文，拼进
        # 升级链接会带出）；裸 ?/#/; 同样查不出来。反斜杠与角括号截断目的地。
        # 角括号 destination 形态下普通 ( ) 是合法路径字符，照常可用。
        logger.warning("[DeepResearch] REPORT_PUBLIC_BASE_URL 非 http(s) 站点地址，PDF 专项链接降级为版本文字")
        return None
    try:
        parsed = urlparse(base)
        parsed.port  # 非法端口（非数字）在此抛 ValueError
    except ValueError:
        logger.warning("[DeepResearch] REPORT_PUBLIC_BASE_URL 非 http(s) 站点地址，PDF 专项链接降级为版本文字")
        return None
    if (
        parsed.scheme in ("http", "https")
        and bool(parsed.hostname)
        and parsed.username is None  # 公开导出链接不携带地址中的用户信息（"" 的 @ 同拒）
    ):
        return base
    logger.warning("[DeepResearch] REPORT_PUBLIC_BASE_URL 非 http(s) 站点地址，PDF 专项链接降级为版本文字")
    return None


def _specialty_pdf_epoch(base: Optional[str]) -> str:
    """含专项链接报告的 PDF 渲染纪元标识（不含原始配置值）。

    有效基地址 → 其不可逆摘要前 8 位（换址即换纪元）；无有效基地址 →
    降级文字形态与具体配置无关，共用固定标识。
    """
    import hashlib

    if base:
        return hashlib.sha256(base.encode("utf-8")).hexdigest()[:8]
    return "degraded"


def _specialty_pdf_target(md_path: Path, site_base: Optional[str], has_links: bool) -> str:
    """PDF 期望路径（单处命名公式）：含专项链接按基地址纪元命名，否则原名。"""
    if has_links:
        return str(md_path.with_name(f"{md_path.stem}.{_specialty_pdf_epoch(site_base)}.pdf"))
    return str(md_path.with_suffix(".pdf"))


_PDF_PUBLISH_LOCK = threading.Lock()  # 损坏恢复分支的最窄进程内发布锁


def _pdf_render_complete(path: Path) -> bool:
    """低开销发布完整性校验：非零且尾部含 ``%%EOF``（renderer 完整收尾标记）。

    renderer 直接写最终路径时进程中止会留下截断非空文件——缓存命中/发布前
    都按此校验，坏文件重渲染而不是返回给下载端。
    """
    try:
        if path.stat().st_size <= 0:
            return False
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            end = handle.tell()
            handle.seek(max(0, end - 2048))
            return b"%%EOF" in handle.read()
    except OSError:
        return False


def _remove_pdf_artifacts(md_path_str: str) -> None:
    """删除同一报告 stem 的全部 PDF 版本产物（裸命名/纪元/降级精确匹配）。

    仅匹配本报告精确 stem 与已定义的版本后缀（含既有旧路径），不动他人存档。
    """
    md_path = Path(md_path_str)
    stem = md_path.stem
    epoch = r"(?:\.[0-9a-f]{8}|\.degraded)?"
    final_re = re.compile(re.escape(stem) + epoch + r"\.pdf\Z")
    # 真实 mkstemp 形态：prefix=target 文件 stem（含纪元段）→ stem[.epoch].{nonce}.pdf.tmp
    temp_re = re.compile(re.escape(stem) + epoch + r"\.[^.]+\.pdf\.tmp\Z")
    candidates = [
        md_path.with_suffix(".pdf"),
        *md_path.parent.glob(f"{stem}.*.pdf"),
        *md_path.parent.glob(f"{stem}.*.pdf.tmp"),  # 渲染进程中止留下的独有临时
    ]
    for candidate in candidates:
        ok = final_re.fullmatch(candidate.name) or temp_re.fullmatch(candidate.name)
        if ok and candidate.exists():
            try:
                candidate.unlink()
            except OSError as exc:
                logger.warning("[DeepResearch] 删除 PDF 产物失败 %s: %s", candidate, exc)


def _resolve_specialty_pdf_links(markdown: str, base: Optional[str]) -> str:
    """PDF 渲染前处理三专项站内链接（可信部署配置边界，issue #124/#125）。

    ``base`` 为入口（``get_pdf_path``）一次读取的有效基地址（必传可空：
    None=未配置/非法 → 降级），同一请求不二次读配置。有效基地址 → 升级为
    完整固定地址；降级 → 剥掉链接，保留反引号代码样式的版本号（markdown2
    会把裸 ``fd_a_b`` 中的 ``_…_`` 解析为强调、字符本体丢失，PDF 可打印
    文字里版本号不完整——违反 ADR「保留名称和版本供查找」；代码 span 原样
    透传 HTML `<code>`，pdftotext 可得完整版本号）。
    """
    if base is not None:
        # 角括号目的地（CommonMark）：合法子路径带右括号时裸目的地会被
        # markdown2 截断，尖括号包裹完整地址不受语法分隔符影响。
        return _SPECIALTY_LINK_RE.sub(lambda m: f"[{m.group(1)}](<{base}{m.group(2)}>)", markdown)

    def _degrade_specialty_link(match: "re.Match[str]") -> str:
        """剥链接保留版本文字（版本号精确保留一次）：新模板版本号在链接外
        的 code 内，只保留「查看正文」；历史链接文字含版本号 → 提取并 code 化
        （markdown2 不吃 code 内下划线，pdftotext 可得完整版本号）。"""
        text = match.group(1)
        id_match = _SPECIALTY_ID_IN_TEXT_RE.search(text)
        if id_match is None:
            return "查看正文"
        id_value = id_match.group(0)
        rest = text.replace(id_value, "", 1).replace("查看正文", "").strip()
        return f"`{id_value}` 查看正文" if not rest else f"`{id_value}` {rest}".strip()

    return _SPECIALTY_LINK_RE.sub(_degrade_specialty_link, markdown)

# ── 报告级日缓存（同一天内同一股票不重复生成报告，内容完全一致）────────────────
# key格式：{code}:{date}，date = YYYYMMDD，按自然日缓存，次日自动失效
_report_cache: Dict[str, Tuple[str, float, Dict[str, Any]]] = {}  # key→(report_id, ts, full_result)
_cache_lock = threading.Lock()


def _cacheable_report(result: Dict[str, Any]) -> bool:
    """Do not freeze a failed optional verification as a successful day cache."""
    from src.deep_research_dims.dim_cache import _business_carries_product_failure

    if result.get("announcements", {}).get("status") in ("partial", "unavailable"):
        return False
    if get_config().http_details_enabled and _business_carries_product_failure(
        (result.get("dimensions") or {}).get("business") or {}
    ):
        return False
    return result.get("status") in ("success", "ok") and not any(
        field.get("source_errors")
        for dim in (result.get("dimensions") or {}).values()
        for field in (dim.get("financial_snapshot") or {}).values()
    )


def _day_cache_capital_within_boundary(cached_result: Dict[str, Any], now: Any = None) -> bool:
    """B2/R12：日缓存命中校验资金实际截至日仍在允许边界（共享谓词）。

    报告级缓存按自然日有效，但跨收盘（15:10 后 T 前进）时旧回退资金可能越界；
    越界则视为 miss 走正常重新生成（不修改已保存报告）。
    """
    from src.deep_research_dims.dim_cache import capital_block_within_date_boundary

    capital = (cached_result.get("dimensions") or {}).get("capital")
    if capital is None:
        return True  # 无资金维度的报告不受此边界约束
    status = str(capital.get("status") or "")
    if status != "ok":
        return True  # 降级资金不构成"可用资金结论"，无越界采用风险
    return capital_block_within_date_boundary(capital, now=now)


def _date_key(code: str, dims: Optional[List[str]] = None) -> str:
    """返回今日缓存 key（按自然日 + 范围版本 + 维度子集指纹，同一天同子集复用同一报告）。

    dims 指纹：省钱模式下不同维度子集各自独立缓存，避免全量/子集报告互相串包。
    scope 版本（issue #64）：有效范围/评分口径变化后旧报告日缓存不可命中。
    B3：等价全量请求（None/空/旧19/显式18）经共享解析规范化为同一指纹——避免
    同一有效请求生成多份付费报告；真子集与仅退役请求不折叠进 full。
    """
    from src.config import get_config
    from src.schemas.deep_research_dims import ACTIVE_DIM_IDS, resolve_dim_selection
    from src.scoring.weights_v2 import SCORING_VERSION_V2

    resolved = resolve_dim_selection(dims)
    if resolved is None or resolved == set(ACTIVE_DIM_IDS):
        dims_fp = "full"
    else:
        dims_fp = ",".join(sorted(resolved))
    config = get_config()
    return f"{config.data_source_contract}{config.profile_cache_suffix}{config.details_cache_suffix}:{SCORING_VERSION_V2}:{code}:{datetime.now().strftime('%Y%m%d')}:{dims_fp}"


# 报告产物目录：项目根/reports/deep_research/（对齐 notification.py 的 reports/ 约定）
_REPORTS_ROOT = Path(__file__).parent.parent.parent / "reports"
_DEEP_RESEARCH_DIR = _REPORTS_ROOT / "deep_research"

# report_id 格式：{6位A股代码}_{YYYYMMDDHHmm}_数字后缀
_REPORT_ID_PATTERN = "{code}_{ts:%Y%m%d%H%M}"

# executor 单例缓存（LLMToolAdapter/ToolRegistry 较重，同一 Config 快照内
# 避免重建）；按构建时的确切 Config 对象同一性判定，配置重载（Scheduler
# YAML 重载 / Web 设置保存替换单例）后重建，热身执行器不得沿用旧路由
# （issue #186；与 supply_chain_report_service 同一语义）。
_executor_instance: Optional[Any] = None
_executor_config: Optional[Any] = None
_executor_build_lock = threading.Lock()

# 双轨引擎 LLM adapter 单例（同样较重，同一 Config 快照内复用）
_dual_track_adapter: Optional[Any] = None
_dual_track_adapter_config: Optional[Any] = None
_dual_track_adapter_lock = threading.Lock()


def _get_dual_track_adapter() -> Any:
    """获取（缓存的）双轨引擎 LLM adapter；配置重载后按 Config 同一性重建。"""
    global _dual_track_adapter, _dual_track_adapter_config
    run = current_research.get()
    if run and run.report_config is not None:
        from src.agent.llm_adapter import LLMToolAdapter

        return LLMToolAdapter(run.report_config)
    with _dual_track_adapter_lock:
        config = get_config()
        if _dual_track_adapter is None or config is not _dual_track_adapter_config:
            from src.agent.llm_adapter import LLMToolAdapter

            _dual_track_adapter = LLMToolAdapter(config)
            _dual_track_adapter_config = config
        return _dual_track_adapter


def get_deep_research_engine() -> str:
    """Return the configured report engine, preserving the legacy fallback for unknown values."""
    engine = str(getattr(get_config(), "deep_research_engine", "legacy") or "legacy")
    return engine if engine in ("legacy", "dual_track") else "legacy"


def snapshot_report_config(config: Config) -> Config:
    """Freeze deployment references when accepting a task, before scheduling the worker."""
    from copy import copy, deepcopy

    snapshot = copy(config)
    snapshot.research_deployments = deepcopy(getattr(config, "research_deployments", None))
    if snapshot.research_deployments is None:
        snapshot.llm_model_list = deepcopy(config.llm_model_list)
        snapshot.quota_fallback_deployment = deepcopy(config.quota_fallback_deployment)
        snapshot.litellm_fallback_models = list(config.litellm_fallback_models)
        snapshot.openai_api_keys = list(config.openai_api_keys)
    return snapshot


class DeepResearchInputError(ValueError):
    """输入校验错误（非 A 股、格式非法等），endpoint 转 HTTP 400。"""


def get_deep_research_dir() -> Path:
    """返回深度投研报告目录，确保存在（Docker volume 子目录首次写入需 mkdir）。"""
    _DEEP_RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
    return _DEEP_RESEARCH_DIR


def _max_reports() -> int:
    """保留报告数量上限（默认 200，P1 从 config.deep_research_max_reports 读取）。"""
    try:
        return int(getattr(get_config(), "deep_research_max_reports", 200))
    except Exception:
        return 200


def _lookup_stock_name(code: str) -> str:
    """反查股票中文名（raw_name 缺省时用）。

    复用 ``get_realtime_quote``（深度投研本就会调用，这里仅多一次轻量查询）。
    失败返回空串，由调用方 fallback 到 code，不阻塞生成。
    """
    try:
        from src.agent.tools.data_tools import _get_fetcher_manager

        quote = _get_fetcher_manager().get_realtime_quote(code)
        if quote and quote.name:
            return str(quote.name).strip()
    except Exception as exc:
        logger.debug("[DeepResearch] 反查股票名称失败 %s: %s", code, exc)
    return ""


def _get_executor() -> Any:
    """获取（缓存的）DeepResearchExecutor 单例；配置重载后按 Config 同一性重建。"""
    global _executor_instance, _executor_config
    with _executor_build_lock:
        config = get_config()
        if _executor_instance is None or config is not _executor_config:
            from src.agent.factory import build_deep_research_executor

            # 显式传入捕获的 config 快照：工厂内部不再二次 get_config()，
            # 缓存键与执行器实际持有的配置不会因并发重载错配。
            _executor_instance = build_deep_research_executor(config)
            _executor_config = config
        return _executor_instance


def normalize_a_share(raw_code: str) -> str:
    """归一化并校验为 A 股代码。

    A 股 = 归一化后 6 位纯数字（沪深京：60xxxx/00xxxx/30xxxx/688xxx/920xxx/430xxx/83xxxx）。
    非 A 股抛 ``DeepResearchInputError``（endpoint 转为 HTTP 400）。
    """
    from src.core.market_policy import require_stock_market
    require_stock_market(raw_code)

    if not raw_code or not str(raw_code).strip():
        raise DeepResearchInputError("股票代码不能为空")

    normalized = normalize_research_code(str(raw_code).strip())
    if not normalized:
        raise DeepResearchInputError(f"无法识别的股票代码：{raw_code}")

    # A 股判定：6 位纯数字（HK 为 5 位，US 为字母）
    if not (normalized.isdigit() and len(normalized) == 6):
        raise DeepResearchInputError(
            f"深度投研报告当前仅支持 A 股，代码 {raw_code}（归一化为 {normalized}）非 A 股"
        )
    return normalized


from src.core.research_run import ResearchRun, current_research


def _report_usage(run: ResearchRun, report_id: str | None) -> Dict[str, Any]:
    """Use one receipt format for completion, persisted history and late stream cleanup."""
    from src.llm.attempt import attempts_detail, summarize_attempts

    usage = summarize_attempts(run.attempts, origin_run_id=run.run_id, origin_report_id=report_id)
    usage["attempt_records"] = attempts_detail(run.attempts)
    if run.model_route:
        usage["route"] = run.model_route
    return usage


class DeepResearchService:
    """深度投研报告编排服务（无状态，方法可独立调用）。"""

    # ------------------------------------------------------------------
    # 生成
    # ------------------------------------------------------------------

    def generate_report(
        self, raw_code: str, raw_name: Optional[str] = None, report_type: str = "deep",
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        dims: Optional[List[str]] = None, force_refresh: bool = False,
        run: Optional["ResearchRun"] = None,
    ) -> Dict[str, Any]:
        from src.core.research_run import ResearchRun
        from src.schemas.deep_research_dims import (
            RetiredDimRequestError,
            resolve_dim_selection,
        )

        # issue #64：直接服务/CLI 等调用边界与 API 同决策——未知 ID 拒绝（ValueError），
        # 仅退役维度受理/取数前拒绝（400 语义），混合请求剔除退役 ID 后受理。
        try:
            resolved_dims = resolve_dim_selection(dims)
        except RetiredDimRequestError as exc:
            raise DeepResearchInputError(str(exc))
        dims = sorted(resolved_dims) if resolved_dims else None
        run = run or ResearchRun(get_config().deep_research_timeout_seconds)
        run.progress = progress_callback
        with run.bind():
            try:
                return self._generate_report(raw_code, raw_name, report_type, progress_callback, dims, force_refresh)
            finally:
                run.finish()

    def _generate_report(
        self,
        raw_code: str,
        raw_name: Optional[str] = None,
        report_type: str = "deep",
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        dims: Optional[List[str]] = None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """生成一份深度投研报告并落盘。返回 {report_id, status, markdown, ...}。

        dims：维度子集（省钱模式），None/空 = 全部；force_refresh：跳过维度缓存。
        可复用的日缓存按股票、范围及授权模型路由隔离。
        """
        run = current_research.get()
        code = normalize_a_share(raw_code)
        config = run.report_config if run and run.report_config is not None else get_config()
        engine = config.deep_research_engine if run and run.report_config is not None else get_deep_research_engine()
        if engine == "dual_track" and run and run.report_config is None:
            config = run.report_config = snapshot_report_config(config)
        dedicated = None
        if engine == "dual_track" and config.research_deployments is not None:
            from src.agent.deep_research.responses import ReportResponses

            if config._agent_mode_explicit and not config.agent_mode:
                raise DeepResearchInputError("Agent mode is not enabled")
            try:
                dedicated = ReportResponses(config)
            except ValueError:
                raise DeepResearchInputError("Invalid DEEP_RESEARCH_LITELLM_CONFIG") from None
            if run is not None:
                run.model_route = dedicated.route
        cache_key = _date_key(code, dims)
        if (getattr(config, "coding_plan_search_provider", None) in ("volc", "zhipu")
                or getattr(config, "minimax_api_keys", None) or getattr(config, "news_verify_source_dates", False) is True):
            from src.search_service import search_policy_scope
            cache_key += ":web:" + search_policy_scope(config)
        catalog_enabled = getattr(config, "ifind_http_announcements", False) is True
        if catalog_enabled:
            from data_provider.ifind_http_daily_adapter import _credential_fingerprint
            scope_id = _credential_fingerprint(config.ifind_http_refresh_token or "")
            cache_key += f":announcements:{scope_id}:{config.get_effective_news_window_days()}"
        if engine == "dual_track":
            from src.llm.analysis_transport import chat_research_scope

            scope = dedicated.scope if dedicated else chat_research_scope(config)
            cache_key += ":" + scope
            if run is not None:
                run.model_scope = scope
        if run is not None:
            run.report_cache_key = cache_key
        name = (raw_name or "").strip()
        if not name and (run is None or (run.stop_reason is None and run.remaining() > 0)):
            # 前端未传名称时反查真实中文名，避免元数据 stock_name 退化成代码
            name = _lookup_stock_name(code) or code

        # ── 报告级日缓存查找（同一天内不重复生成，force_refresh 时跳过）──────────
        if not force_refresh:
            now = time.time()
            with _cache_lock:
                cached = _report_cache.get(cache_key)
            if cached and _cacheable_report(cached[2]) and _day_cache_capital_within_boundary(cached[2]):
                # 其他进程可独立删除或裁剪报告，本进程缓存不能充当存档凭证。
                saved = self.get_report(cached[0])
                if (not saved or saved.get("stock_code") != code or not saved.get("markdown")
                        or saved["markdown"] != cached[2].get("markdown")):
                    cached = None
            else:
                cached = None
            if cached:
                if run is not None:
                    run.check()
                cached_id, cached_ts, cached_result = cached
                logger.info(
                    "[DeepResearch] 日缓存命中 %s（%.0fs前生成），直接返回缓存报告",
                    code,
                    now - cached_ts,
                )
                # 通知前端这是缓存命中（thinking + done 都必须推，否则 SSE 端等不到 done 挂起）
                if progress_callback:
                    progress_callback({
                        "type": "thinking",
                        "step": 0,
                        "message": f"📦 日缓存命中（{int((now - cached_ts) / 60)}min前），直接返回今日报告",
                    })
                    done_event: Dict[str, Any] = {
                        "type": "done",
                        "report_id": cached_result.get("report_id"),
                        "status": cached_result.get("status"),
                        "quality_score": cached_result.get("quality_score"),
                        "missing_layers": cached_result.get("missing_layers") or [],
                        "markdown": cached_result.get("markdown") or "",
                        "error": None,
                        "cache_hit": True,
                    }
                    # 透传双轨增量字段（engine/dimensions/guardrail_events/dims_degraded）
                    for _k in ("announcements", "engine", "dimensions", "guardrail_events", "dims_degraded", "final_conclusion", "model_usage"):
                        if _k in cached_result:
                            done_event[_k] = cached_result[_k]
                    # B4 冻结接口：缓存载荷里的列表可能过期/被清理，done 按当前
                    # 实际子文件重算（与 fresh done/detail 同一事实源）。
                    done_event["available_dim_reports"] = self._available_dim_reports(cached_id)
                    progress_callback(done_event)
                # 追加 cache_hit 标记，前端据此显示"来自缓存"
                cached_result = dict(cached_result)
                cached_result["cache_hit"] = True
                if run is not None:
                    cached_result["run_id"] = run.run_id
                cached_result["available_dim_reports"] = self._available_dim_reports(cached_id)
                return cached_result

        report_dir = get_deep_research_dir()
        report_id, md_path = claim_stock_report(
            report_dir, _REPORT_ID_PATTERN.format(code=code, ts=datetime.now()), get_db().get_deep_research_report,
        )
        write_ok = False
        try:
            # 引擎分发：dual_track=双轨多维度；legacy=单循环（默认）
            dims_payload: Optional[Dict[str, Any]] = None
            guardrail_events: List[Any] = []
            if engine == "dual_track":
                _emit = progress_callback or (lambda _e: None)
                _emit({"type": "thinking", "step": 0, "message": "使用双轨多维度引擎生成..."})
                from src.agent.deep_research.orchestrator import run_dual_track

                dt_result = run_dual_track(
                    stock_code=code,
                    stock_name=name,
                    llm_adapter=dedicated or _get_dual_track_adapter(),
                    progress_callback=progress_callback,
                    explore_max_steps=int(
                        getattr(config, "deep_research_dim_max_steps", 8) or 8
                    ),
                    dims_filter=set(dims) if dims else None,
                    force_refresh=force_refresh,
                    report_id=report_id,
                )
                result = SimpleNamespace(
                    success=dt_result.success,
                    status=dt_result.status,
                    markdown=dt_result.markdown,
                    quality_score=dt_result.quality_score,
                    missing_layers=dt_result.degraded_dims,
                    total_steps=dt_result.total_steps,
                    total_tokens=dt_result.total_tokens,
                    provider=dt_result.provider,
                    error=dt_result.error,
                    final_conclusion=dt_result.final_conclusion,
                    usage=dt_result.usage,
                )
                dims_payload = dt_result.dims_payload
                guardrail_events = [
                    e.model_dump() for e in dt_result.guardrail_events
                ]
            else:
                executor = _get_executor()
                result = executor.generate(
                    stock_code=code,
                    stock_name=name,
                    report_type=report_type,
                    progress_callback=progress_callback,
                )

            # 在途尝试可能在编排返回后才 release；落盘与 done 前用运行账本
            # 重刷用量（同一批 attempt 对象，迟到 usage 反映在最终快照里）。
            if run is not None and getattr(result, "usage", None):
                from src.llm.attempt import known_total_tokens

                refreshed = _report_usage(run, report_id)
                result.usage = refreshed
                result.total_tokens = known_total_tokens(refreshed)

            # 仅附加到本地结构化产物。模型调用、正文和网页新闻证据均不接触目录。
            extras: Dict[str, Any] = {}
            if catalog_enabled and dims_payload is not None and not (run and (run.stop_reason or run.finalized)):
                from data_provider.ifind_announcements import report_catalog
                extras["announcements"] = report_catalog(code, config)

            # 写 Markdown 文件（即使 partial 也写，保证有产物）
            markdown = result.markdown or ""
            if markdown and run is not None and run.stop_reason:
                markdown = f"> 本次研究结束原因：{run.reason_text}。已取得的有效资料保留如下。\n\n" + markdown
            # 可见拆分（issue #124/#125）：发布主文与维度子报告由同一渲染派生——
            # 模板只标记待移动的详文（业务/财务）；承载待移内容的子档全部写成
            # 后才发布去重主文，任一子档未写成（legacy 引擎/写失败）时主文保留
            # 全部明细（不丢证据）。
            from src.deep_research_dims.render import split_movable_business_profile

            markdown_main, markdown_dim = split_movable_business_profile(markdown)
            published = ""
            if markdown_dim:
                # 先写维度子报告（dim_<id>.md，单维度查看/下载用）；主文写失败时
                # 清掉刚写的全部子文件（含业务子文件本身未成的情况），保持
                # 「无报告记录则无子报告文件」的既有边界。写入判定用原带标记文
                # （issue #125 复审：完整文已剥标记，承载判定读原文）。
                dim_attempted = dims_payload is not None
                dim_reports_ok = dim_attempted and self._write_dim_reports(
                    report_id, markdown, name, code
                )
                published = markdown_main if dim_reports_ok else markdown_dim
                try:
                    md_path.write_text(published, encoding="utf-8")
                    write_ok = True
                except OSError as exc:
                    logger.error("[DeepResearch] 写报告文件失败 %s: %s", md_path, exc)
                    if dim_attempted:
                        for stale in md_path.parent.glob(f"{report_id}_dim_*.md"):
                            try:
                                stale.unlink()
                            except OSError:
                                pass
            markdown = published
        finally:
            if not write_ok:
                md_path.unlink(missing_ok=True)

        # 双轨引擎：维度 JSON 产物落盘（复算/钻取用）
        if write_ok and dims_payload is not None:
            dims_path = report_dir / f"{report_id}_dims.json"
            try:
                import json

                dims_path.write_text(
                    json.dumps(
                        {
                            "report_id": report_id,
                            "engine": "dual_track",
                            "run_id": run.run_id if run is not None else None,
                            "end_reason": run.stop_reason if run is not None else None,
                            # 生成用量的唯一归属快照：读取（历史/日缓存）引用此处，
                            # 不复制记录也不新增出站（issue #55）。
                            "model_usage": getattr(result, "usage", None),
                            "guardrail_events": guardrail_events,
                            "dimensions": dims_payload,
                            **extras,
                        },
                        ensure_ascii=False,
                        indent=2,
                        default=str,
                    ),
                    encoding="utf-8",
                )
            except (OSError, TypeError, ValueError) as exc:
                logger.warning("[DeepResearch] 写维度产物失败 %s: %s", dims_path, exc)

        # 写元数据到 SQLite（md_path 用绝对路径字符串）
        if write_ok:
            write_ok = get_db().save_deep_research_report(
                report_id=report_id,
                stock_code=code,
                stock_name=name,
                md_path=str(md_path),
                status=result.status,
                quality_score=result.quality_score,
                missing_layers=result.missing_layers,
                total_steps=result.total_steps,
                total_tokens=result.total_tokens,
                provider=result.provider,
            )
            # 清理超额（事务内删元数据，事务外删文件）
            if write_ok:
                self._prune_and_clean_files(_max_reports())

        # Use the same saved-report presentation as detail and download.
        from src.deep_research_dims.render import normalize_saved_markdown
        markdown = normalize_saved_markdown(markdown)
        done_event: Dict[str, Any] = {
            "type": "done",
            "run_id": run.run_id if run is not None else None,
            "end_reason": run.stop_reason if run is not None else None,
            "report_id": report_id if write_ok else None,
            "status": result.status,
            "quality_score": result.quality_score,
            "missing_layers": result.missing_layers,
            "markdown": markdown,
            "error": result.error if not result.success else None,
        }
        if dims_payload is not None:
            # 增量字段：旧前端可忽略（兼容 §7.3）
            done_event["engine"] = "dual_track"
            # B4 冻结接口：实际落盘的维度子报告（write_ok 后计算）
            done_event["available_dim_reports"] = (
                self._available_dim_reports(report_id) if write_ok else []
            )
            done_event.update(extras)
            done_event["dimensions"] = dims_payload
            done_event["guardrail_events"] = guardrail_events
            done_event["dims_degraded"] = list(result.missing_layers)
            done_event["final_conclusion"] = getattr(result, "final_conclusion", "") or ""
            # 追加用量元数据：本次 run_id 是传输身份，model_usage.origin_run_id
            # 是生成归属；数值接口（total_tokens）只含可确认合计。
            done_event["model_usage"] = getattr(result, "usage", None)
        if progress_callback:
            progress_callback(done_event)

        return_dict: Dict[str, Any] = {
            "run_id": run.run_id if run is not None else None,
            "end_reason": run.stop_reason if run is not None else None,
            "report_id": report_id if write_ok else None,
            "stock_code": code,
            "stock_name": name,
            "status": result.status,
            "quality_score": result.quality_score,
            "missing_layers": result.missing_layers,
            "markdown": markdown,
            "md_path": str(md_path) if write_ok else None,
            "total_steps": result.total_steps,
            "total_tokens": result.total_tokens,
            "provider": result.provider,
            "error": result.error if not result.success else None,
        }
        if dims_payload is not None:
            return_dict["engine"] = "dual_track"
            return_dict.update(extras)
            return_dict["dimensions"] = dims_payload
            return_dict["guardrail_events"] = guardrail_events
            # B4 冻结接口：日缓存命中路径的 done/返回值据此透传实际可用子报告
            return_dict["available_dim_reports"] = (
                self._available_dim_reports(report_id) if write_ok else []
            )
            # 终读结论必须进缓存 payload，否则日缓存命中路径的 done 事件会丢字段
            return_dict["final_conclusion"] = (
                getattr(result, "final_conclusion", "") or ""
            )
            return_dict["model_usage"] = getattr(result, "usage", None)

        # ── 写入报告日缓存（成功时，同一自然日内复用）────────────────────────
        if write_ok and return_dict.get("markdown") and _cacheable_report(return_dict):
            now = time.time()
            with _cache_lock:
                _report_cache[cache_key] = (report_id, now, return_dict)
            logger.info("[DeepResearch] 日缓存已写入 %s → %s", code, report_id)

        return return_dict

    def refresh_report_usage(self, run: "ResearchRun", report_id: str | None, code: str, dims: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
        """Re-derive usage after in-flight attempts finished (cleanup point).

        Late responses arriving between the render and the run cleanup keep
        their outbound facts and usage in the run ledger; this refresh rewrites
        the saved sidecar/DB/cache so the final done, history reads and the
        per-call audit agree. Idempotent on the normal path.
        """
        if run is None:
            return None
        try:
            from src.llm.attempt import known_total_tokens

            usage = _report_usage(run, report_id)
            if not report_id:
                # A cancelled run may have a late receipt but no publishable artifact.
                return usage
            total = known_total_tokens(usage)
            report_dir = get_deep_research_dir()
            dims_path = report_dir / f"{report_id}_dims.json"
            if dims_path.exists():
                import json as _json

                try:
                    payload = _json.loads(dims_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    payload = None
                if isinstance(payload, dict):
                    payload["model_usage"] = usage
                    try:
                        dims_path.write_text(_json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                    except OSError as exc:
                        logger.warning("[DeepResearch] 刷新用量产物失败 %s: %s", report_id, exc)
            get_db().update_deep_research_total_tokens(report_id, total)
            cache_key = run.report_cache_key or _date_key(code, dims)
            with _cache_lock:
                cached = _report_cache.get(cache_key)
                if cached and cached[0] == report_id:
                    cached[2]["model_usage"] = usage
                    cached[2]["total_tokens"] = total
            return usage
        except Exception as exc:  # noqa: BLE001 - 收尾刷新失败不改变终态语义
            logger.warning("[DeepResearch] 迟到用量刷新失败 %s: %s", report_id, exc)
            return None

    def _available_dim_reports(self, report_id: str) -> List[str]:
        """实际存在的维度子报告文件列表（B4 冻结接口：available_dim_reports）。

        由现有实际子文件存在性计算（`_dim_report_path` 同一事实源）；历史报告
        动态提供；未知/空不伪造链接。前端据此渲染可下载链接，不再按维度载荷
        猜测文件存在。
        """
        report_dir = get_deep_research_dir()
        try:
            return sorted(
                path.stem.split(f"{report_id}_dim_", 1)[1]
                for path in report_dir.glob(f"{report_id}_dim_*.md")
                if f"{report_id}_dim_" in path.stem
            )
        except (OSError, ValueError):
            return []

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def list_reports(
        self, limit: int = 50, offset: int = 0, stock_code: Optional[str] = None
    ) -> Tuple[List[Dict[str, Any]], int]:
        """分页列表（不含 Markdown 正文，仅元数据）。"""
        rows, total = get_db().get_deep_research_reports(
            stock_code=stock_code, offset=offset, limit=limit
        )
        return [r.to_dict() for r in rows], total

    def get_report(self, report_id: str) -> Optional[Dict[str, Any]]:
        """单条报告详情（含 Markdown 正文，从文件读取）。"""
        record = get_db().get_deep_research_report(report_id)
        if record is None:
            return None
        data = record.to_dict()
        from src.deep_research_dims.render import normalize_saved_markdown
        markdown = ""
        try:
            md_path = Path(record.md_path)
            if md_path.exists():
                markdown = md_path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("[DeepResearch] 读取报告正文失败 %s: %s", record.md_path, exc)
        data["markdown"] = normalize_saved_markdown(markdown)
        payload = self.get_dims_payload(report_id)
        if payload is not None:
            for key in ("announcements", "engine", "dimensions", "guardrail_events", "run_id", "end_reason", "model_usage"):
                if key in payload:
                    data[key] = payload[key]
        # B4 冻结接口：实际存在的维度子报告文件（历史动态提供，未知/空不伪造）
        data["available_dim_reports"] = self._available_dim_reports(report_id)
        return data

    def get_dims_payload(self, report_id: str) -> Optional[Dict[str, Any]]:
        """双轨维度 JSON 产物（legacy 报告无产物返回 None）。"""
        record = get_db().get_deep_research_report(report_id)
        if record is None:
            return None
        dims_path = get_deep_research_dir() / f"{report_id}_dims.json"
        try:
            if dims_path.exists():
                import json

                return cast(Dict[str, Any], json.loads(dims_path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            logger.warning("[DeepResearch] 读取维度产物失败 %s: %s", dims_path, exc)
        return None

    # ------------------------------------------------------------------
    # 按维度子报告（方向 A：dim_<id>.md 落盘/清理）
    # ------------------------------------------------------------------

    def _write_dim_reports(
        self, report_id: str, markdown: str, stock_name: str, stock_code: str
    ) -> bool:
        """把整份报告按章节锚点切成维度子报告落盘；返回待移详文是否全部有子档承载。

        ``markdown`` 是**原带待移标记**（``dsa-mv:begin``）的渲染文（issue
        #125 复审：``split_movable_business_profile`` 的完整文已剥标记，判定
        必须读原文）：含标记的章节（业务详文、财务详文）由对应维度子报告承
        载明细，产出子稿时剥标记（子稿=完整文）。**承载待移内容的子档只要
        一个未能发布**，发布主文就保留全部明细（不丢任何证据）；无标记段
        （未关联/未完成/历史渲染）时两份等同，返回 True。
        """
        from src.deep_research_dims.render import (
            _MOVABLE_PROFILE_BEGIN,
            _MOVABLE_PROFILE_END,
            build_dim_report,
            split_dim_sections,
        )

        sections = split_dim_sections(markdown)
        report_dir = get_deep_research_dir()
        movable_fully_written = True
        # 截断防护（issue #125 定点复审）：``split_dim_sections`` 遇内容值内
        # 一行 ``## `` 会提前结束 section——标记块被切走时子稿只承载原文前
        # 半段，发布主文却删完整标记块，两份皆丢。按「成功写出的子稿确实
        # 承载原文全部起止标记」决定是否删（含标记段未落入任何 section 的
        # 情形）；正常两份都写全时主报告照常去重、不重复。
        total_begins = markdown.count(_MOVABLE_PROFILE_BEGIN)
        total_ends = markdown.count(_MOVABLE_PROFILE_END)
        carried_begins = carried_ends = 0
        for dim_id, section_md in sections.items():
            body = section_md.replace(_MOVABLE_PROFILE_BEGIN, "").replace(_MOVABLE_PROFILE_END, "")
            written = False
            try:
                content = build_dim_report(
                    dim_id, body, stock_name, stock_code,
                    datetime.now().isoformat(timespec="seconds"),
                    report_id=report_id,
                )
                (report_dir / f"{report_id}_dim_{dim_id}.md").write_text(
                    content, encoding="utf-8"
                )
                written = True
            except (OSError, KeyError) as exc:
                logger.warning(
                    "[DeepResearch] 写维度子报告失败 %s/%s: %s", report_id, dim_id, exc
                )
            if written:
                carried_begins += section_md.count(_MOVABLE_PROFILE_BEGIN)
                carried_ends += section_md.count(_MOVABLE_PROFILE_END)
        if total_begins and (carried_begins != total_begins or carried_ends != total_ends):
            logger.warning(
                "[DeepResearch] 维度子报告未承载全部待移标记块（截断或未捕获），"
                "发布主文保留完整明细: %s", report_id,
            )
            movable_fully_written = False
        return movable_fully_written

    def _dim_report_path(self, report_id: str, dim_id: str) -> Optional[Path]:
        """返回维度子报告路径（文件必须存在）。"""
        path = get_deep_research_dir() / f"{report_id}_dim_{dim_id}.md"
        return path if path.exists() else None

    def get_dim_report(
        self, report_id: str, dim_id: str
    ) -> Optional[Dict[str, Any]]:
        """维度子报告（含正文），供端点直接返回。"""
        if get_db().get_deep_research_report(report_id) is None:
            return None
        path = self._dim_report_path(report_id, dim_id)
        if path is None:
            return None
        from src.deep_research_dims.render import normalize_saved_markdown
        try:
            return {
                "dim": dim_id,
                "path": str(path),
                "markdown": normalize_saved_markdown(path.read_text(encoding="utf-8")),
            }
        except OSError as exc:
            logger.warning("[DeepResearch] 读维度子报告失败 %s: %s", path, exc)
            return None

    @staticmethod
    def _remove_dim_artifacts(report_id: str) -> None:
        """Invalidate the day-cache entry on both manual deletion and retention cleanup."""
        with _cache_lock:
            for key, (cached_id, _, _) in list(_report_cache.items()):
                if cached_id == report_id:
                    del _report_cache[key]
        report_dir = get_deep_research_dir()
        targets = [report_dir / f"{report_id}_dims.json"]
        targets.extend(report_dir.glob(f"{report_id}_dim_*.md"))
        for p in targets:
            try:
                p.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("[DeepResearch] 删除维度产物失败 %s: %s", p, exc)

    # ------------------------------------------------------------------
    # 删除
    # ------------------------------------------------------------------

    def delete_report(self, report_id: str) -> bool:
        """删除报告（元数据 + .md + .pdf + 维度产物文件）。返回是否删除成功。"""
        paths = get_db().delete_deep_research_report(report_id)
        if paths is None:
            return False
        # 删文件（事务外，失败只记日志不影响元数据删除）；PDF 收全部版本产物
        for key in ("md_path", "pdf_path"):
            p = paths.get(key)
            if p:
                try:
                    Path(p).unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("[DeepResearch] 删除文件失败 %s: %s", p, exc)
        md = paths.get("md_path")
        if md:
            _remove_pdf_artifacts(md)
        self._remove_dim_artifacts(report_id)
        logger.info("[DeepResearch] 已删除报告 %s", report_id)
        return True

    # ------------------------------------------------------------------
    # PDF（P1 接入 md2pdf 后实现）
    # ------------------------------------------------------------------

    def get_pdf_path(self, report_id: str, markdown: Optional[str] = None) -> Optional[str]:
        """返回报告 PDF 路径。若未生成则触发惰性生成（P1 实现）。

        复用判定（issue #126 复审）：按同一 Markdown 是否含专项固定链接与
        已解析一次的有效基地址直接生成期望文件名——缓存 path 等于期望且
        文件存在才复用；否则（未生成/文件丢失/基地址变化/旧命名但正文含
        专项链接）惰性重导。真正无专项链接的旧 PDF（历史命名）继续复用。
        ``markdown``：调用方已读取的不可变正文（如 API 详情同一响应内已取
        得），传入即复用、不再二次读盘；缺省时回读旧档。
        """
        record = get_db().get_deep_research_report(report_id)
        if record is None:
            return None
        from src.deep_research_dims.render import normalize_saved_markdown

        site_base = _effective_site_base()  # 一次取有效 base（None=降级，非未提供）
        md_path = Path(record.md_path)
        if markdown is None and md_path.exists():
            try:
                markdown = md_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                markdown = None
        target = None
        if markdown:  # 空字符串 = 文件缺失（get_report 既有形态），与 None 同处理
            markdown = normalize_saved_markdown(markdown)
            if _SPECIALTY_LINK_RE.search(markdown):
                markdown = _resolve_specialty_pdf_links(markdown, base=site_base)
                has_links = True
            else:
                has_links = False
            target = _specialty_pdf_target(md_path, site_base, has_links)  # 一次算目标路径
        # 复用按期望目标完整性判定（只算一次；截断非空半成品无论是否已有
        # DB 指针都不命中，走重渲染）。已匹配 DB 路径直接返回；另一站点路径
        # 已完整才回填当前指针（不重写可能在服务的文件）。
        target_complete = (
            _pdf_render_complete(Path(target)) if target is not None else None
        )
        if target_complete and record.pdf_path == target:
            return record.pdf_path
        if target_complete:
            get_db().set_deep_research_pdf_path(record.id, target)
            return target
        if record.pdf_path and not markdown:
            # 旧正文缺失：仅单独判断已登记路径完整性——完整历史 PDF 原样保留
            # 既有下载行为；已登记的截断坏文件按 404 口径如实失败（可重试）。
            return record.pdf_path if _pdf_render_complete(Path(record.pdf_path)) else None
        if not markdown or target is None:
            return None  # 正文不可用且无既有 PDF：重导无输入，如实失败（可重试）
        return self._generate_pdf(record, markdown=markdown, target=target)

    def _generate_pdf(self, record: Any, markdown: str, target: str) -> Optional[str]:
        """惰性生成 PDF（P1 接入 src/md2pdf.py）；唯一 caller 是 get_pdf_path。

        ``markdown``（已规范化/链接改写）与 ``target``（一次算定的目标路径）
        由入口给定，本方法不重复读配置/正文（无镜像回读回算）。渲染写**每次独有的同目录
        临时文件**，完整产物经 ``os.link`` 原子不覆盖发布到目标——并发渲染
        只发布第一份完成文件（另一请求的已发布文件不改写）；已存在目标仅
        损坏时允许替换；失败优先清本次临时，不误删他人已发布文件。DB 回填
        失败只回收本次发布的新文件（无记录孤儿），旧成功缓存留给在发下载
        直到报告删除统一收档。
        """
        import tempfile

        try:
            from src.md2pdf import markdown_to_pdf_file
        except ImportError:
            logger.warning("[DeepResearch] md2pdf 未就绪（P1），PDF 暂不可用")
            return None

        if not Path(record.md_path).exists():
            return None

        target_path = Path(target)
        fd, temp_name = tempfile.mkstemp(
            dir=target_path.parent, prefix=f"{target_path.stem}.", suffix=".pdf.tmp",
        )
        os.close(fd)
        temp_path = Path(temp_name)
        published = False  # 目标是否由本次渲染发布（输给并发时为 False）
        try:
            result_path = markdown_to_pdf_file(markdown, str(temp_path))
            if not result_path or not _pdf_render_complete(temp_path):
                # 渲染失败/未完成：只清本次临时；旧目的（若有）与并发请求的
                # 已发布文件不受影响（重导可重试）
                return None
            try:
                # 外层捕获包住 os.link 与其 FileExistsError 修复分支（损坏
                # 恢复的 os.replace 同样可能因 DELETE 抢占文件缺失）。
                try:
                    os.link(temp_path, target_path)  # 原子不覆盖发布
                    published = True
                except FileExistsError:
                    if not _pdf_render_complete(target_path):
                        # 损坏恢复分支的最窄进程内发布锁：锁外渲染不变；锁内
                        # 复查仍损坏才替换，两份并发渲染只允许第一份成功产物
                        # 替换（第二份发现完整目标后改为复用，不覆盖已在服务
                        # 的 inode）。
                        with _PDF_PUBLISH_LOCK:
                            if not _pdf_render_complete(target_path):
                                os.replace(temp_path, target_path)
                                published = True
            except FileNotFoundError:
                # 发布瞬间的 DELETE 抢占：报告删除/保留期清理收走同报告临时
                # （或目标目录）。查询真实 DB 确认报告已删才返回 None 走既有
                # 下载 404（沿 finally 清本次临时）；与删除无关的文件缺失
                # 原样传播不吞。
                if get_db().get_deep_research_report(record.id) is None:
                    return None
                raise
        finally:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("[DeepResearch] 清理渲染临时文件失败 %s: %s", temp_path, exc)
        if not get_db().set_deep_research_pdf_path(record.id, str(target_path)):
            # 回填失败：保留完整可重用文件（未来可重试，删除/保留期统一清理）；
            # 只有本次确实发布且报告已删除（DB 无此行）才收走本次目标——
            # 不删并发请求发布或已在服务中的正式文件。
            if published and get_db().get_deep_research_report(record.id) is None:
                try:
                    target_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("[DeepResearch] 清理已删除报告的孤儿 PDF %s: %s", target_path, exc)
            return None
        return str(target_path)

    # ------------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------------

    def _prune_and_clean_files(self, max_reports: int) -> None:
        """清理超额报告：删元数据（事务内）+ 删文件（事务外，含维度产物）。"""
        if max_reports <= 0:
            return
        pruned = get_db().prune_deep_research_reports(max_reports)
        for paths in pruned:
            for key in ("md_path", "pdf_path"):
                p = paths.get(key)
                if p:
                    try:
                        Path(p).unlink(missing_ok=True)
                    except OSError as exc:
                        logger.warning("[DeepResearch] 清理删除文件失败 %s: %s", p, exc)
            md = paths.get("md_path")
            if md:
                _remove_pdf_artifacts(str(md))
                self._remove_dim_artifacts(Path(str(md)).stem)
        if pruned:
            logger.info("[DeepResearch] 清理超额报告 %d 份", len(pruned))


# 模块级单例（与现有 service 风格一致）
deep_research_service = DeepResearchService()
