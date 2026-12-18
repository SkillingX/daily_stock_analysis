# -*- coding: utf-8 -*-
"""共享涨跌/量比公式的 Layer 2 契约测试（issue #170 复审）。

工作流选定（``.github/workflows/type-safety.yml``，``ICONTRACT_SLOW=true``）：
覆盖 ``src/utils/data_processing.py`` 两个金融比值公式的结果保证——
有限输入的比值必须有限或缺失，任何路径不得产出 inf/NaN 流入存储与
上下文展示；真实零、溢出与单侧缺失按既有语义处理。
"""

import math

import pytest

from src.utils.data_processing import (
    finite_nonnegative_volume,
    finite_price_change_ratio,
    finite_volume_change_ratio,
)


class TestFiniteVolumeChangeRatioContract:
    def test_overflow_ratio_is_absent(self):
        """1e308 / 1e-308 在 float 里溢出为 inf：有限输入不得产出 inf。"""
        assert finite_volume_change_ratio(1e308, 1e-308) is None

    def test_large_but_finite_ratio_passes(self):
        result = finite_volume_change_ratio(1e308, 1e300)
        assert result is not None and math.isfinite(result)

    def test_real_zero_numerator_is_zero(self):
        assert finite_volume_change_ratio(0, 5) == 0.0

    def test_zero_denominator_is_absent(self):
        assert finite_volume_change_ratio(100, 0) is None

    def test_one_sided_missing_is_absent(self):
        assert finite_volume_change_ratio(None, 5) is None
        assert finite_volume_change_ratio(5, None) is None

    def test_normal_ratio(self):
        assert finite_volume_change_ratio(200, 100) == 2.0

    def test_non_finite_input_is_absent(self):
        assert finite_volume_change_ratio(float("inf"), 1) is None
        assert finite_volume_change_ratio(1, float("nan")) is None


class TestFinitePriceChangeRatioContract:
    def test_overflow_ratio_is_absent(self):
        """(1e308 - 1e-308) / 1e-308 * 100 溢出为 inf：结果必须缺失。"""
        assert finite_price_change_ratio(1e308, 1e-308) is None

    def test_large_but_finite_ratio_passes(self):
        result = finite_price_change_ratio(1e300, 1e290)
        assert result is not None and math.isfinite(result)

    def test_normal_ratio(self):
        assert finite_price_change_ratio(110, 100) == pytest.approx(10.0)

    def test_non_positive_price_is_absent(self):
        assert finite_price_change_ratio(0, 100) is None
        assert finite_price_change_ratio(100, 0) is None
        assert finite_price_change_ratio(-1, 100) is None

    def test_one_sided_missing_is_absent(self):
        assert finite_price_change_ratio(None, 100) is None
        assert finite_price_change_ratio(100, None) is None


class TestIcontractResultGuaranteeInPlace:
    """共享金融公式必须携带 icontract 后置条件（AGENTS §1.4 Layer 2）。"""

    def test_ratio_helpers_carry_postconditions(self):
        assert getattr(finite_volume_change_ratio, "__postconditions__", None)
        assert getattr(finite_price_change_ratio, "__postconditions__", None)

    def test_volume_qualifier_rejects_boolean(self):
        assert finite_nonnegative_volume(True) is None
        assert finite_nonnegative_volume(False) is None
