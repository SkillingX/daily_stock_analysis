import hashlib
import random
import re
import secrets
import socket
import threading
import time
import requests
import json
import uuid
import logging
from contextvars import ContextVar
from typing import Any, Optional
from urllib.parse import urlparse
from fake_useragent import UserAgent

logger = logging.getLogger(__name__)

request_deadline: ContextVar[Optional[float]] = ContextVar("fundamental_request_deadline", default=None)
# 板块专项东财公共行情出站代理（opt-in）：仅 sector 数据 worker 在线程内 bind
# （submit 不继承调用方 ContextVar），值=已校验代理 URL；未 bind 时所有请求
# 走既有直连/环境路径。patched_request 只按本 ContextVar + 主机精确匹配路由，
# 不因「正在生成板块报告」而路由全部请求。
sector_eastmoney_proxy: ContextVar[Optional[str]] = ContextVar("sector_eastmoney_proxy_url", default=None)

_auth_patch_enabled = False
_read_budget_installed = False
_patch_lock = threading.Lock()
original_request = requests.Session.request

# 板块分析实际使用的东财公共行情/历史主机（精确主机匹配，不做子串/后缀放宽）：
# push2.eastmoney.com、push2his.eastmoney.com 及其数字分片子域（如 17.push2、
# 7.push2his）。datacenter/anonflow2/quote 等其他东财主机不在此列，保持既有路径。
_SECTOR_QUOTE_HOST_RE = re.compile(r"(?:\d{1,3}\.)?push2(?:his)?\.eastmoney\.com")


def is_scoped_sector_quote_url(url: Any) -> bool:
    """URL 主机是否属于板块专项代理 allowlist（正确解析主机，防子串/后缀欺骗）。

    ``evilpush2.eastmoney.com``、``push2.eastmoney.com.attacker.com``、
    ``datacenter.eastmoney.com`` 均不匹配；解析失败按不匹配处理（不路由比
    错误路由安全）。hostname 已做小写规范化。
    """
    try:
        host = urlparse(str(url)).hostname
    except ValueError:
        return False
    return bool(host and _SECTOR_QUOTE_HOST_RE.fullmatch(host))


class SectorScopedRedirectError(requests.RequestException):
    """scoped 代理下的东财行情接口返回 3xx：不跟随重定向、不采纳响应体。

    消息只含状态码与语义，不含代理地址/Location——重定向目标可能是其他域，
    自动跟随会把 scoped 路径泄漏给第三方；合法形状的响应体也不得被业务采纳。
    归入 requests.RequestException 家族以复用既有「供应商显式失败」缺口语义。
    """


def _reject_scoped_http_status(response: "requests.Response") -> Optional[requests.RequestException]:
    """scoped 请求 3xx/4xx/5xx 在**共享传输边界**转为显式供应商失败（供 SDK 解析体之前）。

    已安装的 AkShare ``stock_board_industry_hist_em`` 等多个公共接口解析
    ``r.json()`` 前不调 ``raise_for_status``：HTTP 4xx/5xx + 合法形状响应体
    会被直接采为业务数据。此处在响应回到任何 SDK 之前按状态码拒绝：3xx 保持 ``SectorScopedRedirectError``（不跟随重定向）；
    4xx/5xx 归入 requests 既有 ``HTTPError`` 类别（RequestException 家族，
    供应商显式失败缺口语义不变）。失败响应一律 close（连接/缓冲不悬挂）。
    消息只含状态码与语义，不含任何 URL（代理地址部署敏感，目标 URL 亦不必
    进异常文案）。返回待抛异常；状态正常返回 None。
    """
    status = response.status_code
    if 300 <= status < 400:
        return SectorScopedRedirectError(
            f"sector scoped proxy: HTTP {status} redirect "
            "not followed (explicit supplier failure)"
        )
    if status >= 400:
        return requests.HTTPError(
            f"sector scoped proxy: HTTP {status} error rejected before "
            "supplier parsing (explicit supplier failure)",
            response=response,
        )
    return None


ua = UserAgent()


class AuthCache:
    def __init__(self):
        self.data = None
        self.expire_at = 0
        self.lock = threading.Lock()
        self.ttl = 20


_cache = AuthCache()


class ScheduledStopRequested(requests.RequestException):
    """调度停止后拦截新出站请求时抛出（仅抑制新派发，不影响在途读取的既有预算）。

    与研究取消（ResearchStopped）分类相互独立：所属调度上下文无停止 Event 时
    不抛出，独立 API/非调度请求不受影响。
    """


class PatchSign:
    def __init__(self):
        self.patched = False

    def set_patch(self, patched):
        self.patched = patched

    def is_patched(self):
        return self.patched


_patch_sign = PatchSign()


def _get_nid(user_agent):
    """
    获取东方财富的 NID 授权令牌

    Args:
        user_agent (str): 用户代理字符串，用于模拟不同的浏览器访问

    Returns:
        str: 返回获取到的 NID 授权令牌，如果获取失败则返回 None

    功能说明:
        该函数通过向东方财富的授权接口发送请求来获取 NID 令牌，
        用于后续的数据访问授权。函数实现了缓存机制来避免频繁请求。
    """
    now = time.time()
    # 检查缓存是否有效，避免重复请求
    if _cache.data and now < _cache.expire_at:
        return _cache.data
    # 使用线程锁确保并发安全
    with _cache.lock:
        try:

            def generate_uuid_md5():
                """
                生成 UUID 并对其进行 MD5 哈希处理
                :return: MD5 哈希值（32位十六进制字符串）
                """
                # 生成 UUID
                unique_id = str(uuid.uuid4())
                # 对 UUID 进行 MD5 哈希
                md5_hash = hashlib.md5(unique_id.encode("utf-8")).hexdigest()
                return md5_hash

            def generate_st_nvi():
                """
                生成 st_nvi 值的方法
                :return: 返回生成的 st_nvi 值
                """
                HASH_LENGTH = 4  # 截取哈希值的前几位

                def generate_random_string(length=21):
                    """
                    生成指定长度的随机字符串
                    :param length: 字符串长度，默认为 21
                    :return: 随机字符串
                    """
                    charset = "useandom-26T198340PX75pxJACKVERYMINDBUSHWOLF_GQZbfghjklqvwyzrict"
                    return "".join(secrets.choice(charset) for _ in range(length))

                def sha256(input_str):
                    """
                    计算 SHA-256 哈希值
                    :param input_str: 输入字符串
                    :return: 哈希值（十六进制）
                    """
                    return hashlib.sha256(input_str.encode("utf-8")).hexdigest()

                random_str = generate_random_string()
                hash_prefix = sha256(random_str)[:HASH_LENGTH]
                return random_str + hash_prefix

            url = "https://anonflow2.eastmoney.com/backend/api/webreport"
            # 随机选择屏幕分辨率，增加请求的真实性
            screen_resolution = random.choice(["1920X1080", "2560X1440", "3840X2160"])
            payload = json.dumps(
                {
                    "osPlatform": "Windows",
                    "sourceType": "WEB",
                    "osversion": "Windows 10.0",
                    "language": "zh-CN",
                    "timezone": "Asia/Shanghai",
                    "webDeviceInfo": {
                        "screenResolution": screen_resolution,
                        "userAgent": user_agent,
                        "canvasKey": generate_uuid_md5(),
                        "webglKey": generate_uuid_md5(),
                        "fontKey": generate_uuid_md5(),
                        "audioKey": generate_uuid_md5(),
                    },
                }
            )
            headers = {
                "Cookie": f"st_nvi={generate_st_nvi()}",
                "Content-Type": "application/json",
            }
            # 增加超时，防止无限等待
            response = requests.request(
                "POST", url, headers=headers, data=payload, timeout=30
            )
            response.raise_for_status()  # 对 4xx/5xx 响应抛出 HTTPError

            data = response.json()
            nid = data["data"]["nid"]

            _cache.data = nid
            _cache.expire_at = int(now) + _cache.ttl
            return nid
        except requests.exceptions.RequestException as e:
            if isinstance(e, ScheduledStopRequested):
                # 任务停止不是供应商授权失败，不得写共享失败缓存。
                raise
            logger.warning(f"请求东方财富授权接口失败: {e}")
            _cache.data = None
            # 该接口请求失败时，方案可能已失效，后续大概率会继续失败，因无法成功获取，下次会继续请求，设置较长过期时间，可避免频繁请求
            _cache.expire_at = int(now) + 5 * 60
            return None
        except (KeyError, json.JSONDecodeError) as e:
            logger.warning(f"解析东方财富授权接口响应失败: {e}")
            _cache.data = None
            # 该接口请求失败时，方案可能已失效，后续大概率会继续失败，因无法成功获取，下次会继续请求，设置较长过期时间，可避免频繁请求
            _cache.expire_at = int(now) + 5 * 60
            return None


def eastmoney_patch(*, budget_only: bool = False) -> None:
    """Keep optional authentication behavior while enforcing task-local HTTP budgets."""
    global _auth_patch_enabled, _read_budget_installed, original_request
    with _patch_lock:
        if not _read_budget_installed:
            original_readinto = socket.SocketIO.readinto

            def readinto(self: socket.SocketIO, buffer: Any) -> Optional[int]:
                deadline = request_deadline.get()
                if deadline is None:
                    return original_readinto(self, buffer)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("fundamental request deadline exhausted")
                # CPython HTTP and HTTPS makefile reads share SocketIO._sock.
                # Re-budget every recv, including partial headers/chunks; requests'
                # inactivity timeout alone never expires for a continuously slow peer.
                sock = self._sock
                configured = sock.gettimeout()
                sock.settimeout(min(configured, remaining) if configured is not None else remaining)
                try:
                    return original_readinto(self, buffer)
                finally:
                    sock.settimeout(configured)

            socket.SocketIO.readinto = readinto
            _read_budget_installed = True
        if not budget_only:
            _auth_patch_enabled = True
        if _patch_sign.is_patched():
            return
        original_request = requests.Session.request
        request_before_patch = original_request

        def patched_request(self: requests.Session, method: str, url: str, **kwargs: Any) -> requests.Response:
            from src.core.research_run import current_research, parent_cancel_check
            run = current_research.get()
            if run is not None:
                run.check()
            _parent = parent_cancel_check.get()
            if _parent is not None:
                _parent()  # 窄父回调：深研联动 scope 清了 current_research，实际派发前仍核对父取消
            # issue #66 PR 复审 P2：候选内部的新 HTTP 派发同样受所属调度停止
            # Event 约束（在途请求不中断，沿既有有界读取收尾）。
            from src.scheduler import stop_requested
            if stop_requested():
                logger.warning(
                    "[HTTP边界] component=eastmoney_patch action=stop_suppressed "
                    "method=%s detail=调度停止后不派发新出站请求",
                    method,
                )
                raise ScheduledStopRequested(
                    "scheduler stop requested; new HTTP dispatch suppressed"
                )
            deadline = request_deadline.get()
            if deadline is not None and deadline <= time.monotonic():
                raise requests.Timeout("fundamental request deadline exhausted")
            is_target = any(d in (url or "") for d in ("fund.eastmoney.com", "push2.eastmoney.com", "push2his.eastmoney.com"))
            if _auth_patch_enabled and is_target:
                user_agent = ua.random
                headers = kwargs.get("headers", {})
                headers["User-Agent"] = user_agent
                nid = _get_nid(user_agent)
                if nid:
                    headers["Cookie"] = f"nid18={nid}"
                kwargs["headers"] = headers
                pause = random.uniform(1, 4)
                if deadline is not None and deadline - time.monotonic() <= pause:
                    raise requests.Timeout("fundamental request deadline exhausted")
                time.sleep(pause)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise requests.Timeout("fundamental request deadline exhausted")
                configured = kwargs.get("timeout")
                if isinstance(configured, tuple):
                    kwargs["timeout"] = tuple(min(float(value), remaining) if value is not None else remaining for value in configured)
                else:
                    kwargs["timeout"] = min(float(configured), remaining) if isinstance(configured, (int, float)) else remaining
            if run is not None:
                run.check()
            if _parent is not None:
                _parent()  # auth/throttle 后派发前同一窄父核对
            # auth/throttle 之后、真正派发前的停止复查：auth 阶段（网络授权 +
            # 随机暂停）期间到达的停止同样不得出站。
            if stop_requested():
                logger.warning(
                    "[HTTP边界] component=eastmoney_patch action=stop_suppressed_after_auth "
                    "method=%s detail=auth/throttle 后派发前复查停止意图",
                    method,
                )
                raise ScheduledStopRequested(
                    "scheduler stop requested; HTTP dispatch suppressed after auth/throttle"
                )
            # 板块专项 scoped 代理路由（opt-in）：显式 proxies 覆盖环境
            # HTTP(S)_PROXY/NO_PROXY 合并结果（requests 请求级 proxies 优先），
            # 不改进程环境变量、Session 全局默认与原 SDK 优先级；目标主机不在
            # allowlist 时（datacenter F10/搜索/腾讯/iFinD/LLM 等一切非板块
            # 行情出站）保持既有路径。scoped 请求不跟随重定向（3xx 不把
            # scoped 路径泄漏到其他域，合法形状响应体也不采纳）；3xx/4xx/5xx
            # 在任何 SDK 解析响应体之前按显式供应商失败拒绝（多个 AkShare/
            # Efinance 公共接口解析前不查状态码，502 + 合法形状体会被采为
            # 业务数据）。
            scoped_proxy = sector_eastmoney_proxy.get()
            scoped = bool(scoped_proxy) and is_scoped_sector_quote_url(url)
            if scoped:
                kwargs["proxies"] = {"http": scoped_proxy, "https": scoped_proxy}
                kwargs["allow_redirects"] = False
            response = request_before_patch(self, method, url, **kwargs)
            if scoped:
                rejection = _reject_scoped_http_status(response)
                if rejection is not None:
                    response.close()
                    raise rejection
            return response

        requests.Session.request = patched_request  # type: ignore[assignment]
        _patch_sign.set_patch(True)
