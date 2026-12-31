"""Adapted from ZhuLinsen/daily_stock_analysis #2858, src/core/intraday_volume.py at f697714e.

Parse the full date field locally so malformed suffixes cannot pass as valid sessions.
"""
from datetime import date, datetime

import pandas as pd


def normalize_daily_bar_dates(series: pd.Series) -> pd.Series:
    """Normalize mixed daily bar ``date`` values to exchange-local naive midnight Timestamps.

    Daily OHLCV bars carry exchange-local calendar dates (e.g. ``2026-12-16 00:00+09:00``
    in ``Asia/Tokyo`` or ``datetime.date(2026, 12, 16)``). Converting tz-aware daily
    timestamps to UTC would shift UTC+ markets back to the prior calendar day; instead
    we preserve each entry's own local ``(year, month, day)``.
    """
    values = []
    for raw in series:
        if raw is None or raw is pd.NaT:
            values.append(pd.NaT)
            continue
        try:
            # Require a complete trading date. Timestamp("today") and year-only
            # strings otherwise acquire a day which the provider never supplied.
            day = raw if isinstance(raw, date) else datetime.fromisoformat(str(raw).strip().replace("/", "-"))
            values.append(pd.Timestamp(year=day.year, month=day.month, day=day.day))
        except (ValueError, TypeError, OverflowError):
            values.append(pd.NaT)
    return pd.Series(values, index=series.index)


def concat_aligned_daily_frames(base_df: pd.DataFrame, extra_df: pd.DataFrame) -> pd.DataFrame:
    """Concatenate daily OHLCV DataFrames while keeping ``date`` column dtype homogeneous."""
    work_base = base_df
    work_extra = extra_df.copy()
    if "date" in work_base.columns and "date" in work_extra.columns:
        base_dates = work_base["date"]
        extra_local = normalize_daily_bar_dates(work_extra["date"])
        if pd.api.types.is_datetime64_any_dtype(base_dates):
            tz = getattr(base_dates.dtype, "tz", None)
            if tz is not None:
                extra_local = extra_local.dt.tz_localize(tz)
            work_extra["date"] = extra_local
        else:
            non_null = base_dates.dropna()
            if not non_null.empty and any(isinstance(v, pd.Timestamp) for v in non_null):
                work_base = work_base.copy()
                work_base.attrs.update(base_df.attrs)
                work_base["date"] = normalize_daily_bar_dates(work_base["date"])
                work_extra["date"] = extra_local
            elif not non_null.empty and isinstance(non_null.iloc[-1], str):
                work_extra["date"] = extra_local.dt.strftime("%Y-%m-%d")
            else:
                work_extra["date"] = extra_local.dt.date
    if not work_extra.empty:
        keep_cols = [
            col for col in work_extra.columns
            if col == "date" or not bool(work_extra[col].isna().all())
        ]
        missing_all_na = [
            col for col in work_extra.columns
            if col not in keep_cols and col not in work_base.columns
        ]
        work_extra = work_extra[keep_cols]
    else:
        missing_all_na = []
    combined = pd.concat([work_base, work_extra], ignore_index=True)
    for col in missing_all_na:
        combined[col] = None
    combined.attrs.update(base_df.attrs)
    return combined


def ordered_daily_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Order by exchange day before choosing the latest bar or counting samples."""
    dates = normalize_daily_bar_dates(df["date"])
    ordered = df.assign(date=dates).dropna(subset=["date"])
    if not ordered["date"].is_monotonic_increasing:
        ordered = ordered.sort_values("date", kind="stable")
    return ordered.reset_index(drop=True)
