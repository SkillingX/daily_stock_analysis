# -*- coding: utf-8 -*-
"""供应链分析表单式报告编排服务。

职责（编排层，不含 LLM/数据获取细节）：
1. 校验和规范化 ``topic`` / ``research_hint``（分析主题必填，线索可选、一次性）。
2. 生成唯一 ``report_id``（``sc_{YYYYMMDDHHmm}_{数字后缀}``，纯 ASCII，安全）。
3. 组装本轮 prompt（线索非空时注入线索调查指令）。
4. 调用 :class:`SupplyChainExecutor.chat`（内部 session ``supply_chain_report:{report_id}``，
   与旧聊天会话 ``supply_chain:`` 隔离），从 ``AgentResult`` 派生 status。
5. 报告存盘：Markdown 写文件（``reports/supply_chain/``）+ 元数据写 SQLite。
6. 列表/详情/删除代理 + PDF 惰性生成入口（复用共享 ``src/md2pdf.py``）+ 超额清理。

不直接跑 ReAct 循环（在 executor）；不直接做 PDF 渲染（在 md2pdf）。
不新增配置项：报告保留数量用模块常量 ``_MAX_REPORTS``。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from src.config import agent_profile_scope, get_config
from src.services.report_file_claim import claim_stock_report
from src.services.report_pdf import get_or_render_pdf
from src.services.report_prune_cleanup import unlink_pruned_report_files
from src.services.run_diagnostics import sanitize_diagnostic_text
from src.storage import get_db
from src.utils.sanitize import sanitize_decision_signal_text

if TYPE_CHECKING:
    # 仅类型检查期导入（from __future__ annotations 使运行期注解为字符串，无循环 import）
    from src.agent.supply_chain_executor import SupplyChainExecutor
    from src.config import Config

logger = logging.getLogger(__name__)


# 报告产物目录：项目根/reports/supply_chain/
_REPORTS_ROOT = Path(__file__).parent.parent.parent / "reports"
_SUPPLY_CHAIN_DIR = _REPORTS_ROOT / "supply_chain"

# 报告保留数量上限（第一阶段用常量，不新增配置项）
_MAX_REPORTS = 200

# 共享 emoji 剥离函数从 src.md2pdf 导入，PDF 渲染统一在那里处理。
# （按 docs/pdf-generation-unification-plan.md §6.4：原 supply_chain 局部 strip_emoji_for_pdf
# 与 _EMOJI_STRIP_RE 已下沉到 src/md2pdf.py，本 service 不再重复定义。）

# 保留向后兼容 re-export：旧 import 路径仍可工作（业务代码、测试可能仍在用）。
from src.md2pdf import strip_emoji_for_pdf  # noqa: E402,F401  (re-export for back-compat)

_executor_instance: Optional["SupplyChainExecutor"] = None
_executor_config: Optional["Config"] = None
_executor_lock = threading.Lock()


class SupplyChainReportInputError(ValueError):
    """输入校验错误（分析主题为空等），endpoint 转 HTTP 400/422。"""


def get_supply_chain_report_dir() -> Path:
    """返回供应链报告目录，确保存在（Docker volume 子目录首次写入需 mkdir）。"""
    _SUPPLY_CHAIN_DIR.mkdir(parents=True, exist_ok=True)
    return _SUPPLY_CHAIN_DIR


def _get_executor() -> "SupplyChainExecutor":
    """获取（缓存的）SupplyChainExecutor 单例（复用问股工具集 + 供应链打分工具）。

    执行器与其构建时使用的确切 Config 对象一起缓存，检查与返回都在同一
    把锁内完成（``get_config`` 也在锁内读一次）：读者不会看到「新执行器
    旧配置」的错配，也不会用过时的锁前快照覆写缓存。按对象同一性判定：
    调度进程 YAML 重载（``reload_for_scheduler``）或 Web 设置保存
    （``reset_instance``）替换单例后重建已缓存执行器——同端点的参数/
    凭据/开关变化同样生效（issue #186 验收项：独立 Scheduler 的热身
    执行器不得在重载后继续向旧端点出站）。同一 Config 快照内保持温暖。
    """
    global _executor_instance, _executor_config
    with _executor_lock:
        config = get_config()
        if _executor_instance is None or config is not _executor_config:
            from src.agent.factory import build_supply_chain_executor

            _executor_instance = build_supply_chain_executor(config)
            _executor_config = config
        return _executor_instance


def build_supply_chain_user_message(topic: str, research_hint: Optional[str]) -> str:
    """组装本轮 user message（线索非空时注入一次性调查指令）。

    - 无线索：只发分析主题（行为与普通供应链报告一致）。
    - 有线索：把用户线索包装成高优先级调查目标（不代表事实）。
    """
    base = f"分析主题：\n{topic}"
    hint = (research_hint or "").strip()
    if not hint:
        return base
    return (
        f"{base}\n\n"
        "高优先级供应链线索（只对本轮报告生效，不代表事实）：\n"
        f"{hint}\n\n"
        "本轮必须围绕该线索执行：\n"
        "1. 主动搜索公告、财报、新闻、行业资料、上下游公司信息。\n"
        "2. 对关键说法至少做两类来源交叉验证；无法验证时标注“待核验”。\n"
        "3. 同时寻找支持、冲突、证伪信息。\n"
        "4. 把验证结果写入最终报告的“线索验证”部分。\n"
        "5. 说明该线索如何影响供应链层级排序、候选标的、瓶颈分和风险判断。"
    )


def _status_from_result(success: bool, markdown: str) -> str:
    """从 AgentResult 派生报告状态：success / partial / failed。

    - success=True → ``success``。
    - success=False 但有正文 → ``partial``（落盘可查）。
    - success=False 且无正文 → ``failed``。
    """
    if success:
        return "success"
    return "partial" if (markdown or "").strip() else "failed"


def _claim_report_file(ts: datetime) -> Tuple[str, Path]:
    """会话启动前独占路径。随机数字后缀避免报告删除后复用旧会话。"""
    return claim_stock_report(
        get_supply_chain_report_dir(), f"sc_{ts:%Y%m%d%H%M}", get_db().get_supply_chain_report,
    )


class SupplyChainReportService:
    """供应链分析表单式报告编排服务（无状态，方法可独立调用）。"""

    # [v3 PR-C] 灰度开关：默认关闭，PR-C 上线后逐步开启
    _DEEP_DIVE_ENABLED_ENV = "SERENITY_DEEP_DIVE_V3_ENABLED"

    @classmethod
    def _is_deep_dive_enabled(cls) -> bool:
        """从环境变量读取灰度开关（默认 False）。"""
        import os

        val = os.environ.get(cls._DEEP_DIVE_ENABLED_ENV, "false").strip().lower()
        return val in {"1", "true", "yes", "on"}

    def _extract_deep_dive_section(self, markdown: str) -> "Optional[Dict[str, Any]]":
        """[v3 PR-C] 从 LLM 输出的完整报告中提取 §6-§10 + 脚注 段。

        灰度关闭 / 段不存在 → 返回 None。

        数据持久化语义（两层兜底）：
        - 备份层（必走）：把 §6-§10 段原文作为 ``_raw_markdown_section`` 存入 deep_dive_json，
          保证 Markdown 渲染层永远有可用数据。
        - 结构化层（可选）：当上游 executor 已经解析为 :class:`SupplyChainDeepDiveV3`
          字段集合（含 ``ticker``/``company`` 顶层键，且不含 ``_raw_markdown_section``），
          走 schema 校验闭环，写入 ``deep_dive_obj``；失败回退到备份层并记录 warning。
        """
        if not self._is_deep_dive_enabled():
            return None
        try:
            from src.services.supply_chain.deep_dive_renderer import (
                extract_deep_dive_section_from_markdown,
            )

            section = extract_deep_dive_section_from_markdown(markdown or "")
            if not section:
                return None
            # 备份层：§6-§10 段原文（渲染层兜底用）
            return {"_raw_markdown_section": section}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[SupplyChainReport v3] extract_deep_dive 失败: %s", exc)
            return None

    @staticmethod
    def _validate_deep_dive_payload(
        payload: "Optional[Dict[str, Any]]",
    ) -> "Optional[Dict[str, Any]]":
        """[v3 PR-C+] 对 ``deep_dive_obj`` 形式的 payload 走 schema 校验闭环。

        仅识别「顶层含 ticker/company 且不含 _raw_markdown_section」的 dict，
        通过 :meth:`SupplyChainDeepDiveV3.model_validate` 走完整 @model_validator
        （一致性 / TAM 不崩 / 占比加和容忍）后重新 dump。任何校验失败 → 返回 None，
        让调用方走备份层渲染路径。返回的 dict 与输入是 schema 标准化后的结果，
        可安全地 ``json.dumps`` 持久化。
        """
        if not isinstance(payload, dict):
            return None
        if "_raw_markdown_section" in payload:
            return None
        if not {"ticker", "company"}.issubset(payload.keys()):
            return None
        try:
            from src.schemas.supply_chain import SupplyChainDeepDiveV3
        except ImportError:
            return None
        try:
            validated = SupplyChainDeepDiveV3.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[SupplyChainReport v3] deep_dive schema 校验失败, 走备份层: %s", exc
            )
            return None
        # 使用 mode='json' 让 Pydantic 把 datetime/date 等转 ISO 字符串，
        # 否则 json.dumps() 会抛 ``TypeError: Object of type datetime is not
        # JSON serializable``（影响 fresh_at / sections_executed 等时间字段）。
        return validated.model_dump(mode="json")

    @staticmethod
    def _resolve_generate_report_inputs(
        raw_topic: str,
        raw_hint: Optional[str],
        raw_code: Optional[str],
        raw_name: Optional[str],
    ) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
        """[拆分] 归一化生成报告入参：topic / hint / 6 位 A 股代码 / 名称。

        Returns:
            (topic, hint, code, name)
        """
        topic = (raw_topic or "").strip()
        if not topic:
            raise SupplyChainReportInputError("分析主题不能为空")
        hint = (raw_hint or "").strip() or None
        code: Optional[str] = None
        if raw_code:
            code = SupplyChainReportService._normalize_stock_code(raw_code)
        name = (str(raw_name).strip() if raw_name else "") or None
        # 名称未提供时，用代码兜底（让 helper 渲染为 ``600519（600519）...``）
        if code and not name:
            name = code
        return topic, hint, code, name

    @staticmethod
    def _normalize_stock_code(raw_code: Any) -> Optional[str]:
        """[拆分] 单股代码归一化（与 deep_research / policy_minesweeper 一致）。"""
        from src.services.stock_code_utils import supply_chain_identity

        return supply_chain_identity(str(raw_code)) if raw_code else None

    def _collect_deep_dive_json(self, markdown: str, result: Any) -> Optional[str]:
        """[拆分] 合并 deep_dive 备份层 + 结构化层（schema 校验闭环）成 JSON 字符串。

        两层并行（结构化层不依赖备份层是否成功）：
        - 备份层：始终尝试提取 §6-§10 原文
        - 结构化层：直接对 result.deep_dive_obj 做 schema 校验（不依赖灰度开关）
        """
        # 备份层：提取 §6-§10 原文（灰度关闭时仍工作，保证渲染层有数据）
        deep_dive_data = self._extract_deep_dive_section(markdown)

        # 结构化层：直接校验 result.deep_dive_obj（独立于灰度开关）
        deep_dive_obj = getattr(result, "deep_dive_obj", None)
        validated_obj = self._validate_deep_dive_payload(deep_dive_obj)
        if validated_obj is not None:
            if deep_dive_data is None:
                deep_dive_data = {}
            deep_dive_data["deep_dive_obj"] = validated_obj

        if deep_dive_data is None:
            return None
        import json as _json

        return _json.dumps(deep_dive_data, ensure_ascii=False)

    @staticmethod
    def _write_markdown_file(md_path: Path, markdown: str) -> bool:
        """[拆分] 把 markdown 写到磁盘，失败返回 False（不抛）。"""
        if not markdown:
            return False
        try:
            md_path.write_text(markdown, encoding="utf-8")
            return True
        except OSError as exc:
            logger.error("[SupplyChainReport] 写报告文件失败 %s: %s", md_path, exc)
            return False

    @staticmethod
    def _save_report_to_db(
        report_id: str,
        topic: str,
        hint: Optional[str],
        code: Optional[str],
        name: Optional[str],
        md_path: Path,
        status: str,
        result: Any,
        result_error: Optional[str],
        deep_dive_json: Optional[str],
        analysis_trace_id: Optional[str] = None,
    ) -> bool:
        """[拆分] 落库 supply_chain_reports 表（含所有字段映射），返回落库结果。"""
        return bool(
            get_db().save_supply_chain_report(
                report_id=report_id,
                topic=topic,
                research_hint=hint,
                stock_code=code,
                stock_name=name,
                md_path=str(md_path),
                status=status,
                total_steps=int(getattr(result, "total_steps", 0) or 0),
                total_tokens=int(getattr(result, "total_tokens", 0) or 0),
                provider=str(getattr(result, "provider", "") or ""),
                model=getattr(result, "model", None),
                error=result_error if status != "success" else None,
                deep_dive_json=deep_dive_json,
                analysis_trace_id=analysis_trace_id,
            )
        )

    # ------------------------------------------------------------------
    # 生成
    # ------------------------------------------------------------------

    def generate_report(
        self,
        raw_topic: str,
        raw_hint: Optional[str] = None,
        raw_code: Optional[str] = None,
        raw_name: Optional[str] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        analysis_trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """生成一份供应链报告并落盘。返回 {report_id, status, markdown, ...}。

        可选绑定单股（按 docs/pdf-download-filename-plan.md §供应链报告边界）：
        - ``raw_code``：6 位 A 股代码（自动归一化剥后缀 / 前缀）
        - ``raw_name``：股票中文名
        两者至少给一个时，PDF 文件名遵循 ``股票名（代码）报告类型YYYYMMDD.pdf``；
        都为空时仍走主题型命名（向后兼容历史报告）。
        ``analysis_trace_id`` 用于精确关联到某次分析任务，便于后续回填 report_url。
        """
        topic, hint, code, name = self._resolve_generate_report_inputs(
            raw_topic, raw_hint, raw_code, raw_name
        )

        if analysis_trace_id and raw_code and not code:
            raise SupplyChainReportInputError("调度报告的证券身份无法核验")
        report_id, md_path = _claim_report_file(datetime.now())
        write_ok = False
        try:
            message = build_supply_chain_user_message(topic, hint)
            session_id = f"supply_chain_report:{report_id}"

            executor = _get_executor()
            from src.llm.attempt import ENTRY_AGENT, ModelAttempt, attempt_collector, attempt_scope

            attempts: list[ModelAttempt] = []
            token = attempt_collector.set(attempts)
            try:
                with attempt_scope(ENTRY_AGENT, "supply_chain", stock_code=code if code and analysis_trace_id else ""):
                    result = executor.chat(
                        message=message,
                        session_id=session_id,
                        context={"stock_code": code, "stock_name": name} if code and analysis_trace_id else None,
                        progress_callback=progress_callback,
                    )
            finally:
                attempt_collector.reset(token)
                parent = attempt_collector.get()
                if parent is not None:
                    parent.extend(attempts)
                for attempt in attempts:
                    logger.info(
                        "[SerenityAsync] action=model_attempt report_id=%s trace_id=%s attempt_id=%s stock=%s "
                        "usage_id=%s outbound=%s status=%s phase=%s queue_s=%s exec_s=%s",
                        report_id, analysis_trace_id, attempt.attempt_id, attempt.stock_code, attempt.usage_record_id,
                        attempt.outbound, attempt.status, attempt.timeout_phase,
                        attempt.queue_seconds, attempt.exec_seconds,
                    )

            for call in getattr(result, "tool_calls_log", ()):
                if call.get("argument_fingerprint"):
                    logger.info(
                        "[SerenityAsync] action=tool_read report_id=%s step=%s tool=%s fingerprint=%s cached=%s status=%s",
                        report_id, call["step"], call["tool"], call["argument_fingerprint"],
                        call["cached"], call["status"],
                    )
            markdown = getattr(result, "content", "") or ""
            status = _status_from_result(bool(getattr(result, "success", False)), markdown)
            deep_dive_json = self._collect_deep_dive_json(markdown, result)

            write_ok = self._write_markdown_file(md_path, markdown)
        finally:
            if not write_ok:
                md_path.unlink(missing_ok=True)

        result_error: Optional[str] = getattr(result, "error", None)
        saved_ok = False
        if write_ok:
            saved_ok = self._save_report_to_db(
                report_id=report_id,
                topic=topic,
                hint=hint,
                code=code,
                name=name,
                md_path=md_path,
                status=status,
                result=result,
                result_error=result_error,
                deep_dive_json=deep_dive_json,
                analysis_trace_id=analysis_trace_id,
            )
            if saved_ok:
                self._prune_and_clean_files(_MAX_REPORTS)

        if progress_callback:
            progress_callback(
                {
                    "type": "done",
                    "success": saved_ok,
                    "report_id": report_id if saved_ok else None,
                    "status": status,
                    "markdown": markdown,
                    "total_steps": int(getattr(result, "total_steps", 0) or 0),
                    "total_tokens": int(getattr(result, "total_tokens", 0) or 0),
                    "provider": str(getattr(result, "provider", "") or ""),
                    "error": result_error
                    if not getattr(result, "success", False)
                    else None,
                }
            )

        return {
            "report_id": report_id if saved_ok else None,
            # 附加轻量标记：元数据落库失败时后台不得把 report ID 当可读产物回填。
            "archived": bool(write_ok and saved_ok),
            "topic": topic,
            "research_hint": hint,
            "stock_code": code,
            "stock_name": name,
            "status": status,
            "markdown": markdown,
            "md_path": str(md_path) if write_ok else None,
            "total_steps": int(getattr(result, "total_steps", 0) or 0),
            "total_tokens": int(getattr(result, "total_tokens", 0) or 0),
            "provider": str(getattr(result, "provider", "") or ""),
            "model": getattr(result, "model", None),
            "error": result_error if not getattr(result, "success", False) else None,
        }

    # ------------------------------------------------------------------
    # 后台生成（方案 C：独立任务类型，复用 watchlist/market_review 调度框架）
    # ------------------------------------------------------------------

    @staticmethod
    def _log_report_terminal(
        stock_code: str,
        trace_id: str,
        status: str,
        report_id: Optional[str],
        error: Any,
        generate_status: Optional[str] = None,
        level: int = logging.WARNING,
    ) -> None:
        """终态日志唯一格式：status 区分 success/partial/failed/unarchived。

        error 组合两个通用脱敏器（裸 token/sk- 先脱，引号 JSON/字典字段再脱并
        限长），不记录响应全文或凭据；供应商诊断短文本保留。
        """
        if status == "success":
            level = logging.INFO
        logger.log(
            level,
            "[SerenityAsync] component=serenity_async action=report_terminal "
            "status=%s generate_status=%s stock_code=%s trace_id=%s report_id=%s error=%s",
            status,
            generate_status or status,
            stock_code,
            trace_id,
            report_id,
            sanitize_diagnostic_text(sanitize_decision_signal_text(error)) or "",
        )

    @agent_profile_scope()
    def generate_report_async(
        self,
        stock_code: str,
        stock_name: str,
        trace_id: str,
    ) -> Dict[str, Any]:
        """后台生成 Serenity 深度报告，绑定 trace_id 用于后续回填。

        复用 ``generate_report`` 核心逻辑并落库；成功后不回填 history（由
        调用方 main.py 定时任务线程负责）。终态（成功/部分落盘/未落盘/异常）
        输出一条 ``action=report_terminal`` 结构化日志，可按个股 query ID 追踪。
        """
        logger.info(
            "[SerenityAsync] 开始生成: stock_code=%s trace_id=%s", stock_code, trace_id
        )
        try:
            result = self.generate_report(
                raw_topic=f"股票 {stock_code} {stock_name} 供应链深度分析",
                raw_hint="聚焦产能展望、供应链瓶颈、竞争格局",
                raw_code=stock_code,
                raw_name=stock_name,
                analysis_trace_id=trace_id,
            )
        except Exception as exc:
            self._log_report_terminal(
                stock_code,
                trace_id,
                status="failed",
                report_id=None,
                error=f"{type(exc).__name__}: {exc}",
                level=logging.ERROR,
            )
            return {
                "report_id": None,
                "status": "failed",
                "error": str(exc),
                "trace_id": trace_id,
            }
        status = str(result.get("status", ""))
        report_id = result.get("report_id")
        if not result.get("archived"):
            # 元数据落库失败（写盘成功）：报告非可读产物，后台不返回可用 ID，
            # 调度侧现有回填判定自然跳过；终态按 unarchived 报告。
            report_id = None
            result["report_id"] = None
        # failed 且无正文从未写盘 → failed；已有成功/部分结果但缺存档 → unarchived。
        if report_id:
            terminal_status = status
        elif status == "failed":
            terminal_status = "failed"
        else:
            terminal_status = "unarchived"
        self._log_report_terminal(
            stock_code,
            trace_id,
            status=terminal_status,
            report_id=report_id,
            error=result.get("error"),
            generate_status=status,
        )
        return result

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def list_reports(
        self, limit: int = 50, offset: int = 0
    ) -> Tuple[List[Dict[str, Any]], int]:
        """分页列表（不含 Markdown 正文，仅元数据）。"""
        rows, total = get_db().get_supply_chain_reports(offset=offset, limit=limit)
        return [r.to_dict() for r in rows], total

    def get_report(self, report_id: str) -> Optional[Dict[str, Any]]:
        """单条报告详情（含 Markdown 正文，从文件读取）。"""
        record = get_db().get_supply_chain_report(report_id)
        if record is None:
            return None
        data = record.to_dict()
        markdown = ""
        try:
            md_path = Path(record.md_path)
            if md_path.exists():
                markdown = md_path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "[SupplyChainReport] 读取报告正文失败 %s: %s", record.md_path, exc
            )
        data["markdown"] = markdown
        return data

    def get_latest_by_stock_code(
        self, stock_code: str, max_age_days: int = 30
    ) -> Optional[Dict[str, Any]]:
        """按股票代码查询最新的 Serenity 报告（30天内）。

        Returns:
            报告字典（含 md_path, report_id, created_at 等）或 None。
        用于个股分析时检查是否已有缓存报告。
        """
        record = get_db().get_latest_supply_chain_report_by_stock(stock_code)
        if record is None:
            return None
        # 检查是否在 max_age_days 内
        if record.created_at is None:
            return None
        from datetime import timedelta

        age = datetime.now() - record.created_at
        if age > timedelta(days=max_age_days):
            logger.debug(
                "[SerenityAsync] 报告已过期: stock_code=%s created_at=%s age=%.1fd > %dd",
                stock_code,
                record.created_at,
                age.total_seconds() / 86400,
                max_age_days,
            )
            return None
        return record.to_dict()

    # ------------------------------------------------------------------
    # 删除
    # ------------------------------------------------------------------

    def delete_report(self, report_id: str) -> bool:
        """删除报告（元数据 + .md + .pdf 文件）。"""
        paths = get_db().delete_supply_chain_report(report_id)
        if paths is None:
            return False
        for key in ("md_path", "pdf_path"):
            p = paths.get(key)
            if p:
                try:
                    Path(p).unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("[SupplyChainReport] 删除文件失败 %s: %s", p, exc)
        logger.info("[SupplyChainReport] 已删除报告 %s", report_id)
        return True

    # ------------------------------------------------------------------
    # PDF（复用共享 md2pdf）
    # ------------------------------------------------------------------

    def get_pdf_path(self, report_id: str) -> Optional[str]:
        """返回报告 PDF 路径；未生成则触发惰性生成（共享 src/services/report_pdf）。"""
        db = get_db()
        record = db.get_supply_chain_report(report_id)
        if record is None:
            return None
        return get_or_render_pdf(
            record.md_path,
            record.pdf_path,
            lambda path: db.set_supply_chain_pdf_path(record.id, path),
        )

    # ------------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------------

    def _prune_and_clean_files(self, max_reports: int) -> None:
        """清理超额报告：删元数据（事务内）+ 删文件（事务外）。"""
        if max_reports <= 0:
            return
        pruned = get_db().prune_supply_chain_reports(max_reports)
        unlink_pruned_report_files(pruned, logger, "SupplyChainReport")


# 模块级单例（与现有 service 风格一致）
supply_chain_report_service = SupplyChainReportService()
