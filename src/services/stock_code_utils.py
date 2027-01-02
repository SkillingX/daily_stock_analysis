# -*- coding: utf-8 -*-
"""
Shared stock code utilities.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from data_provider.base import is_bse_code


# Known exchange prefixes (case-insensitive) and the digit lengths they accept.
# e.g. SH600519 -> 600519, HK00700 -> 00700
_PREFIX_DIGIT_LENS: dict[str, Any] = {
    "SH": (6,),
    "SZ": (6,),
    "SS": (6,),
    "BJ": (6,),
    "HK": (1, 2, 3, 4, 5),
}

_SUFFIX_DIGIT_LENS: dict[str, Any] = {
    ".SH": (6,),
    ".SZ": (6,),
    ".SS": (6,),
    ".BJ": (6,),
    ".HK": (1, 2, 3, 4, 5),
}


def _valid_exchange_code(exchange: str, base: str, digit_lens: tuple[int, ...]) -> bool:
    if not (base.isdigit() and len(base) in digit_lens):
        return False
    if exchange == "BJ":
        return is_bse_code(base)
    return True


def _strip_exchange_prefix(text: str) -> Optional[str]:
    """Strip leading exchange prefix (SH/SZ/HK etc.) and return the bare digits, or None."""
    for prefix, digit_lens in _PREFIX_DIGIT_LENS.items():
        if text.startswith(prefix):
            base = text[len(prefix):]
            if _valid_exchange_code(prefix, base, digit_lens):
                return base.zfill(5) if prefix == "HK" else base
    return None


def _strip_exchange_suffix(text: str) -> Optional[str]:
    """Strip exchange suffix (.SH/.SZ/.SS/.HK) and return normalized bare digits, or None."""
    for suffix, digit_lens in _SUFFIX_DIGIT_LENS.items():
        if text.endswith(suffix):
            base = text[: -len(suffix)].strip()
            exchange = suffix.lstrip(".")
            if _valid_exchange_code(exchange, base, digit_lens):
                return base.zfill(5) if suffix == ".HK" else base
    return None


def is_code_like(value: str) -> bool:
    """Check if string looks like a stock code (5-6 digits, 1-5 letters, or prefixed code)."""
    text = value.strip().upper()
    if not text:
        return False
    if text.isdigit() and len(text) in (5, 6):
        return True
    if _strip_exchange_suffix(text) is not None:
        return True
    if re.match(r"^[A-Z]{1,5}(?:\.(?:US|[A-Z]))?$", text):
        return True
    # Support exchange-prefixed codes: SH600519, SZ000001, BJ920493, HK00700
    if _strip_exchange_prefix(text) is not None:
        return True
    return False


def normalize_code(raw: str) -> Optional[str]:
    """Normalize and validate a single stock code.

    Supports:
    - Plain digit codes: 600519, 00700
    - Suffix format: 600519.SH, 600519.SZ, 920493.BJ, 00700.HK
    - Prefix format: SH600519, SZ000001, BJ920493, HK00700 (case-insensitive)
    - US ticker symbols: AAPL, TSLA
    """
    text = raw.strip().upper()
    if not text:
        return None
    if text.isdigit() and len(text) in (5, 6):
        return text
    if re.match(r"^[A-Z]{1,5}(?:\.(?:US|[A-Z]))?$", text):
        return text
    stripped_suffix = _strip_exchange_suffix(text)
    if stripped_suffix is not None:
        return stripped_suffix
    # Support exchange-prefixed codes: SH600519 -> 600519, BJ920493 -> 920493
    stripped = _strip_exchange_prefix(text)
    if stripped is not None:
        return stripped
    return None


def normalize_research_code(raw: str, *, require_stock_exchange: bool = False) -> Optional[str]:
    """所有研究入口在去掉交易所之前核对个股身份，与供应商开关无关。"""
    code = normalize_code(raw)
    if not code or raw.strip() == code:
        return code
    from data_provider.ifind_daily_adapter import qualified_daily_identity
    identity = raw.strip().upper().replace(" ", "")
    if identity.startswith("SS"):
        identity = "SH" + identity[2:]
    if identity in {f"{code}.BJ", f"BJ{code}"}:
        return code
    expected = qualified_daily_identity(code)
    if (expected or require_stock_exchange) and not (expected and qualified_daily_identity(identity) == expected):
        return None
    return code


def supply_chain_identity(raw: str) -> Optional[str]:
    """保留显式交易所验证，避免上证指数与同号深市个股共用报告。"""
    from data_provider.base import normalize_stock_code
    from data_provider.ifind_daily_adapter import qualified_daily_identity

    code = normalize_stock_code(raw.strip()).upper()
    if len(code) == 6 and code.isdigit():
        expected = qualified_daily_identity(code)
        if expected:
            return code if qualified_daily_identity(raw) == expected else None
        return normalize_research_code(raw, require_stock_exchange=True)
    if code.startswith("HK") and len(code) == 7 and code[2:].isdigit():
        return code
    if code.isascii() and code.isalpha() and len(code) <= 5:
        return code
    return None
