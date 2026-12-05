"""Modul analisis fakta indikator teknikal deterministik (Raw Facts Layer)."""

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import numpy as np
import pandas as pd

from spot_prompt.config import (
    ATR_WINDOW,
    BOLLINGER_STD_DEV,
    BOLLINGER_WINDOW,
    EMA_50D_WINDOW,
    MIN_NOTIONAL_IDR,
    MIN_NOTIONAL_USDT,
    POC_BINS,
    POC_DAYS,
    RSI_WINDOW,
    SMA_200D_WINDOW,
    SMA_200W_WINDOW,
    VALUE_AREA_PCT,
    VWAP_ROLLING_DAYS,
)
from spot_prompt.data_client import MarketContext
from spot_prompt.models import (
    BollingerBands,
    CycleTimingFacts,
    CycleWindowFacts,
    ExecutionGuardrails,
    IndicatorFacts,
    MiniCandle,
    PriceRange30D,
    VolumePOC,
    VWAPFacts,
)
from spot_prompt.normalizer import is_btc_symbol

# Konstanta Kalibrasi Jendela Siklus AQCW (Faiz & Vernanda, 2026 — ADR-0009)
AQCW_MIN_CYCLES = 8
AQCW_MAX_LOOKBACK = 20


@dataclass(frozen=True)
class _AQCWParams:
    """Bundel parameter deterministik detektor siklus AQCW untuk satu timeframe."""
    timeframe: str
    unit: str
    unit_days: int
    left_bars: int
    right_bars: int
    confirm_horizon: int
    min_spacing_units: int
    sma_window: int


_AQCW_PARAMS_MAP: Dict[str, _AQCWParams] = {
    "DCL": _AQCWParams(
        timeframe="DCL",
        unit="hari",
        unit_days=1,
        left_bars=3,
        right_bars=3,
        confirm_horizon=10,
        min_spacing_units=25,
        sma_window=10,
    ),
    "WCL": _AQCWParams(
        timeframe="WCL",
        unit="minggu",
        unit_days=7,
        left_bars=1,
        right_bars=1,
        confirm_horizon=4,
        min_spacing_units=12,
        sma_window=10,
    ),
}


def _calculate_sma(series: pd.Series, window: int) -> pd.Series:
    """Menghitung Simple Moving Average (SMA)."""
    return series.rolling(window=window).mean()


def _calculate_ema(series: pd.Series, window: int) -> pd.Series:
    """Menghitung Exponential Moving Average (EMA)."""
    return series.ewm(span=window, adjust=False).mean()


def _calculate_rsi(series: pd.Series, window: int = RSI_WINDOW) -> pd.Series:
    """Menghitung Relative Strength Index (RSI) dengan metode penghalusan Wilder."""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(alpha=1.0 / window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / window, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(100.0)


def _calculate_bollinger_bands(
    series: pd.Series,
    window: int = BOLLINGER_WINDOW,
    num_std: float = BOLLINGER_STD_DEV,
) -> Tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    """Menghitung Upper Band, Middle Band, Lower Band, dan metrik %B."""
    middle = series.rolling(window=window).mean()
    std = series.rolling(window=window).std()
    upper = middle + (num_std * std)
    lower = middle - (num_std * std)

    bandwidth = upper - lower
    pct_b = (series - lower) / bandwidth.replace(0, np.nan)
    return upper, middle, lower, pct_b


def _calculate_atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    window: int = ATR_WINDOW,
) -> pd.Series:
    """Menghitung Average True Range (ATR) dengan Wilder's smoothing."""
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / window, adjust=False).mean()


def _calculate_volume_poc(
    df_daily: pd.DataFrame,
    days: int = POC_DAYS,
    num_bins: int = POC_BINS,
    value_area_pct: float = VALUE_AREA_PCT,
) -> Optional[VolumePOC]:
    """Menghitung Point of Control (POC) dan 70% Value Area (VAH & VAL) selama 90 hari terakhir."""
    if len(df_daily) == 0:
        return None

    df_window = df_daily.tail(days).copy()
    if len(df_window) == 0:
        return None

    min_price = float(df_window["low"].min())
    max_price = float(df_window["high"].max())
    total_vol = float(df_window["volume"].sum())

    if min_price >= max_price:
        return VolumePOC(
            poc_price=min_price,
            poc_range_low=min_price,
            poc_range_high=max_price,
            total_volume=total_vol,
            vah_price=max_price,
            val_price=min_price,
        )

    bin_edges = np.linspace(min_price, max_price, num_bins + 1)
    bin_volumes = np.zeros(num_bins)

    for _, row in df_window.iterrows():
        c_low = row["low"]
        c_high = row["high"]
        c_vol = row["volume"]

        if c_high <= c_low or c_vol <= 0:
            idx = int(np.clip(np.searchsorted(bin_edges, c_low) - 1, 0, num_bins - 1))
            bin_volumes[idx] += c_vol
            continue

        start_idx = int(np.clip(np.searchsorted(bin_edges, c_low) - 1, 0, num_bins - 1))
        end_idx = int(np.clip(np.searchsorted(bin_edges, c_high) - 1, 0, num_bins - 1))

        covered_bins = max(1, end_idx - start_idx + 1)
        distributed_vol = c_vol / covered_bins
        bin_volumes[start_idx : end_idx + 1] += distributed_vol

    max_idx = int(np.argmax(bin_volumes))
    poc_low = float(bin_edges[max_idx])
    poc_high = float(bin_edges[max_idx + 1])
    poc_price = (poc_low + poc_high) / 2.0

    binned_total = float(np.sum(bin_volumes))
    target_va_vol = binned_total * value_area_pct
    va_low_idx = max_idx
    va_high_idx = max_idx
    accum_vol = float(bin_volumes[max_idx])

    while accum_vol < target_va_vol and (va_low_idx > 0 or va_high_idx < num_bins - 1):
        left_vol = float(bin_volumes[va_low_idx - 1]) if va_low_idx > 0 else -1.0
        right_vol = float(bin_volumes[va_high_idx + 1]) if va_high_idx < num_bins - 1 else -1.0

        if left_vol >= right_vol and left_vol >= 0:
            va_low_idx -= 1
            accum_vol += left_vol
        elif right_vol >= 0:
            va_high_idx += 1
            accum_vol += right_vol
        else:
            break

    val_price = float(bin_edges[va_low_idx])
    vah_price = float(bin_edges[va_high_idx + 1])

    return VolumePOC(
        poc_price=poc_price,
        poc_range_low=poc_low,
        poc_range_high=poc_high,
        total_volume=total_vol,
        vah_price=vah_price,
        val_price=val_price,
    )


def _calculate_price_range_30d(df_daily: pd.DataFrame) -> PriceRange30D:
    """Menghitung rentang harga 30 hari dan posisi persentil harga terkini."""
    df_30 = df_daily.tail(30)
    low_30 = float(df_30["low"].min())
    high_30 = float(df_30["high"].max())
    current_price = float(df_daily["close"].iloc[-1])

    if high_30 <= low_30:
        percentile = 50.0
    else:
        percentile = ((current_price - low_30) / (high_30 - low_30)) * 100.0
        percentile = float(np.clip(percentile, 0.0, 100.0))

    return PriceRange30D(low=low_30, high=high_30, percentile=percentile)


def _calculate_mini_candles(df_daily: pd.DataFrame, count: int = 5) -> List[MiniCandle]:
    """Menyiapkan ringkasan 5 candle harian terakhir dengan isolasi rata-rata volume closed."""
    if len(df_daily) == 0:
        return []

    subset = df_daily.tail(count + 21).copy().reset_index(drop=True)

    if len(subset) > 1:
        closed_vol_mean = subset["volume"].iloc[:-1].rolling(20, min_periods=1).mean()
        last_closed_mean = float(closed_vol_mean.iloc[-1]) if not np.isnan(closed_vol_mean.iloc[-1]) else 0.0
        vol_mean_series = pd.concat([closed_vol_mean, pd.Series([last_closed_mean])], ignore_index=True)
    else:
        vol_mean_series = subset["volume"].rolling(20, min_periods=1).mean()

    subset["vol_ratio"] = subset["volume"] / vol_mean_series.replace(0, np.nan)
    tail_subset = subset.tail(count).reset_index(drop=True)
    total_tail = len(tail_subset)

    result: List[MiniCandle] = []
    for idx, row in tail_subset.iterrows():
        ts = row["timestamp"]
        dt = pd.to_datetime(ts, unit="ms", utc=True)
        date_str = dt.strftime("%Y-%m-%d")

        open_val = float(row["open"])
        close_val = float(row["close"])
        change_pct = ((close_val - open_val) / open_val) * 100.0 if open_val > 0 else 0.0
        v_ratio = float(row["vol_ratio"]) if not np.isnan(row["vol_ratio"]) else 1.0
        is_closed = not (idx == total_tail - 1 and len(df_daily) > 1)

        result.append(
            MiniCandle(
                date_str=date_str,
                close=close_val,
                change_pct=change_pct,
                volume_ratio=v_ratio,
                is_closed=is_closed,
            )
        )
    return result


def _compute_volume_weighted_vwap(
    candles_df: pd.DataFrame,
    current_price: float,
) -> Optional[Tuple[float, float, float]]:
    """Menghitung mean VWAP, simpangan baku tertimbang volume, dan % deviasi dari current_price."""
    if len(candles_df) == 0:
        return None

    vol = candles_df["volume"].astype(float).clip(lower=0.0)
    total_vol = float(vol.sum())
    if not np.isfinite(total_vol) or total_vol <= 0:
        return None

    typical_price = (
        candles_df["high"].astype(float)
        + candles_df["low"].astype(float)
        + candles_df["close"].astype(float)
    ) / 3.0
    mean_val = float((typical_price * vol).sum() / total_vol)
    if not np.isfinite(mean_val):
        return None

    variance = float((vol * (typical_price - mean_val) ** 2).sum() / total_vol)
    std_val = float(np.sqrt(max(0.0, variance))) if np.isfinite(variance) else 0.0
    dev_pct = float(((current_price - mean_val) / mean_val) * 100.0) if mean_val > 0 else 0.0
    return mean_val, std_val, dev_pct


def _calculate_vwap_facts(df_daily: pd.DataFrame, current_price: float) -> VWAPFacts:
    """Menghitung Q-VWAP (±1σ/±2σ) dan 365D R-VWAP dari Closed-Candle Baseline."""
    if len(df_daily) <= 1:
        return VWAPFacts(available_closed_days=0)

    # Gunakan candle harian tertutup saja; running candle hanya menjadi acuan kuartal UTC berjalan
    closed_df = df_daily.iloc[:-1].copy()
    available_closed_days = len(closed_df)

    ref_dt = pd.to_datetime(df_daily["timestamp"].iloc[-1], unit="ms", utc=True)
    ref_year = int(ref_dt.year)
    ref_quarter = int(ref_dt.quarter)
    quarter_start_month = (ref_quarter - 1) * 3 + 1
    quarter_label = f"{ref_year}-Q{ref_quarter}"
    quarter_start_date = f"{ref_year:04d}-{quarter_start_month:02d}-01"

    closed_dt = pd.to_datetime(closed_df["timestamp"], unit="ms", utc=True)
    quarter_df = closed_df[(closed_dt.dt.year == ref_year) & (closed_dt.dt.quarter == ref_quarter)]
    quarter_candles_count = len(quarter_df)

    q_vwap = None
    q_vwap_upper_1 = None
    q_vwap_lower_1 = None
    q_vwap_upper_2 = None
    q_vwap_lower_2 = None
    q_vwap_dev_pct = None

    if quarter_candles_count > 0:
        q_stats = _compute_volume_weighted_vwap(quarter_df, current_price)
        if q_stats is not None:
            mean_val, std_val, dev_pct = q_stats
            q_vwap = mean_val
            q_vwap_upper_1 = mean_val + std_val
            q_vwap_lower_1 = mean_val - std_val
            q_vwap_upper_2 = mean_val + 2.0 * std_val
            q_vwap_lower_2 = mean_val - 2.0 * std_val
            if mean_val > 0:
                q_vwap_dev_pct = dev_pct

    r_vwap_365d = None
    r_vwap_365d_dev_pct = None
    r_vwap_365d_available = False

    if available_closed_days >= VWAP_ROLLING_DAYS:
        rolling_df = closed_df.tail(VWAP_ROLLING_DAYS)
        r_stats = _compute_volume_weighted_vwap(rolling_df, current_price)
        if r_stats is not None:
            r_vwap_365d, _, r_dev_pct = r_stats
            r_vwap_365d_available = True
            if r_vwap_365d > 0:
                r_vwap_365d_dev_pct = r_dev_pct

    return VWAPFacts(
        q_vwap=q_vwap,
        q_vwap_upper_1=q_vwap_upper_1,
        q_vwap_lower_1=q_vwap_lower_1,
        q_vwap_upper_2=q_vwap_upper_2,
        q_vwap_lower_2=q_vwap_lower_2,
        q_vwap_dev_pct=q_vwap_dev_pct,
        quarter_label=quarter_label,
        quarter_start_date=quarter_start_date,
        quarter_candles_count=quarter_candles_count,
        r_vwap_365d=r_vwap_365d,
        r_vwap_365d_dev_pct=r_vwap_365d_dev_pct,
        r_vwap_365d_available=r_vwap_365d_available,
        available_closed_days=available_closed_days,
    )


def _positive_or_none(value: Optional[float]) -> Optional[float]:
    """Mengembalikan nilai float hanya jika valid (finite) dan bernilai positif (> 0)."""
    if value is None:
        return None
    val = float(value)
    if np.isfinite(val) and val > 0:
        return val
    return None


def resolve_execution_guardrails(facts: IndicatorFacts) -> ExecutionGuardrails:
    """Menghitung seluruh batas guardrail kuantitatif dari IndicatorFacts di lapisan Python."""
    atr = float(facts.atr_14_daily or 0.0)
    has_positive_atr = np.isfinite(atr) and atr > 0.0
    half_atr = (atr * 0.5) if has_positive_atr else 0.0

    max_l1_price = _positive_or_none(facts.current_price - half_atr) if has_positive_atr else None
    crash_3x_price = _positive_or_none(facts.current_price - (3.0 * atr)) if has_positive_atr else None
    crash_5x_price = _positive_or_none(facts.current_price - (5.0 * atr)) if has_positive_atr else None

    q_vwap_lower_2_target = _positive_or_none(facts.vwap.q_vwap_lower_2) if facts.vwap else None
    r_vwap_365d_target = (
        _positive_or_none(facts.vwap.r_vwap_365d)
        if (facts.vwap and facts.vwap.r_vwap_365d_available)
        else None
    )
    sma_200w_target = (
        _positive_or_none(facts.sma_200w)
        if facts.sma_200w_available
        else None
    )
    consolidation_threshold = float(facts.min_notional) * 2.0

    return ExecutionGuardrails(
        half_atr=half_atr,
        max_l1_price=max_l1_price,
        crash_3x_price=crash_3x_price,
        crash_5x_price=crash_5x_price,
        q_vwap_lower_2_target=q_vwap_lower_2_target,
        r_vwap_365d_target=r_vwap_365d_target,
        sma_200w_target=sma_200w_target,
        consolidation_threshold=consolidation_threshold,
    )


def _is_monday_start_weekly(df_weekly_closed: pd.DataFrame) -> bool:
    """Memverifikasi apakah seluruh candle mingguan tertutup berawal di hari Senin UTC."""
    if len(df_weekly_closed) == 0 or "timestamp" not in df_weekly_closed.columns:
        return False
    timestamps = pd.to_datetime(df_weekly_closed["timestamp"], unit="ms", utc=True)
    return bool((timestamps.dt.day_of_week == 0).all())


def _detect_confirmed_cycles(
    df_closed: pd.DataFrame,
    params: _AQCWParams,
) -> List[Tuple[pd.Timestamp, pd.Timestamp]]:
    """Mendeteksi pasangan (tanggal low, tanggal konfirmasi kausal) untuk siklus DCL/WCL."""
    n = len(df_closed)
    if n < params.left_bars + params.right_bars + 2 or "timestamp" not in df_closed.columns:
        return []

    ordered = df_closed.sort_values("timestamp").reset_index(drop=True)
    dates = pd.to_datetime(ordered["timestamp"], unit="ms", utc=True)
    lows = ordered["low"].astype(float).to_numpy()
    highs = ordered["high"].astype(float).to_numpy()
    closes = ordered["close"].astype(float).to_numpy()
    sma = pd.Series(closes).rolling(window=params.sma_window).mean().to_numpy()

    confirmed_cycles: List[Tuple[pd.Timestamp, pd.Timestamp]] = []
    last_low_dt: Optional[pd.Timestamp] = None
    unit_seconds = 86400.0 * params.unit_days

    # Hanya evaluasi hingga n - right_bars - 1 agar bebas lookahead (kausal penuh)
    for i in range(params.left_bars, n - params.right_bars):
        window_lows = lows[i - params.left_bars : i + params.right_bars + 1]
        min_low = float(np.min(window_lows))
        max_low = float(np.max(window_lows))
        # Tolak plateau datar; kandidat harus minimum lokal sekaligus lebih rendah dari puncak neighborhood
        if lows[i] > min_low or lows[i] >= max_low:
            continue

        cand_dt = dates.iloc[i]
        if last_low_dt is not None:
            elapsed_units = (cand_dt - last_low_dt).total_seconds() / unit_seconds
            if elapsed_units < params.min_spacing_units:
                continue

        short_high = float(np.max(highs[i - params.left_bars : i]))
        recog_idx = i + params.right_bars
        max_conf_idx = min(n - 1, i + params.confirm_horizon)

        conf_idx: Optional[int] = None
        # Evaluasi konfirmasi mulai dari recog_idx agar bukti pemulihan benar-benar valid saat kausal dikenali
        for j in range(recog_idx, max_conf_idx + 1):
            cond_sma = (not np.isnan(sma[j])) and (closes[j] > sma[j])
            cond_short_high = closes[j] > short_high
            cond_two_higher = (
                j >= i + 2
                and closes[j] > closes[j - 1]
                and closes[j - 1] > closes[j - 2]
            )
            if cond_sma or cond_short_high or cond_two_higher:
                conf_idx = j
                break

        if conf_idx is not None:
            confirmed_cycles.append((cand_dt, dates.iloc[conf_idx]))
            last_low_dt = cand_dt

    return confirmed_cycles


def calculate_aqcw_window(df_closed: pd.DataFrame, timeframe: str) -> CycleWindowFacts:
    """Menghitung jendela kalibrasi kuantil adaptif (AQCW) untuk DCL atau WCL."""
    tf = timeframe.upper()
    params = _AQCW_PARAMS_MAP.get(tf)
    if params is None:
        raise ValueError(f"Timeframe AQCW tidak dikenal: {timeframe}")

    if len(df_closed) == 0 or "timestamp" not in df_closed.columns:
        return CycleWindowFacts(
            timeframe=params.timeframe,
            unit=params.unit,
            available=False,
            unavailable_reason="Data candle tertutup tidak tersedia",
        )

    if params.timeframe == "WCL" and not _is_monday_start_weekly(df_closed):
        return CycleWindowFacts(
            timeframe=params.timeframe,
            unit=params.unit,
            available=False,
            unavailable_reason="non-Monday weekly alignment",
        )

    cycles = _detect_confirmed_cycles(df_closed=df_closed, params=params)

    completed_count = max(0, len(cycles) - 1)
    last_low_str = cycles[-1][0].strftime("%Y-%m-%d") if cycles else None
    last_conf_str = cycles[-1][1].strftime("%Y-%m-%d") if cycles else None

    if completed_count < AQCW_MIN_CYCLES:
        return CycleWindowFacts(
            timeframe=params.timeframe,
            unit=params.unit,
            available=False,
            unavailable_reason=(
                f"Baru {completed_count} dari minimal {AQCW_MIN_CYCLES} siklus selesai"
            ),
            completed_cycles=completed_count,
            last_anchor_low_date=last_low_str,
            last_anchor_conf_date=last_conf_str,
        )

    unit_seconds = 86400.0 * params.unit_days
    low_to_low: List[float] = []
    low_to_conf: List[float] = []
    for idx in range(1, len(cycles)):
        prev_low_dt = cycles[idx - 1][0]
        curr_low_dt, curr_conf_dt = cycles[idx]
        low_to_low.append((curr_low_dt - prev_low_dt).total_seconds() / unit_seconds)
        low_to_conf.append((curr_conf_dt - prev_low_dt).total_seconds() / unit_seconds)

    l_hist = np.array(low_to_low[-AQCW_MAX_LOOKBACK:], dtype=float)
    c_hist = np.array(low_to_conf[-AQCW_MAX_LOOKBACK:], dtype=float)

    p10 = int(np.floor(float(np.quantile(l_hist, 0.10, method="linear"))))
    p90 = int(np.ceil(float(np.quantile(c_hist, 0.90, method="linear"))))
    p05 = int(np.floor(float(np.quantile(l_hist, 0.05, method="linear"))))
    p95 = int(np.ceil(float(np.quantile(c_hist, 0.95, method="linear"))))

    last_low_dt, _ = cycles[-1]
    latest_closed_dt = pd.to_datetime(df_closed["timestamp"].max(), unit="ms", utc=True)
    current_age = int(max(0, (latest_closed_dt - last_low_dt).total_seconds() // unit_seconds))

    primary_start_dt = last_low_dt + pd.Timedelta(days=p10 * params.unit_days)
    primary_end_dt = last_low_dt + pd.Timedelta(days=p90 * params.unit_days)
    high_conf_start_dt = last_low_dt + pd.Timedelta(days=p05 * params.unit_days)
    high_conf_end_dt = last_low_dt + pd.Timedelta(days=p95 * params.unit_days)

    if latest_closed_dt < primary_start_dt:
        phase = "PRE-WINDOW"
    elif latest_closed_dt <= primary_end_dt:
        phase = "IN-WINDOW"
    else:
        phase = "OVERDUE"

    days_to_start = int(max(0, np.ceil((primary_start_dt - latest_closed_dt).total_seconds() / 86400.0)))
    days_to_end = int(np.floor((primary_end_dt - latest_closed_dt).total_seconds() / 86400.0))

    return CycleWindowFacts(
        timeframe=params.timeframe,
        unit=params.unit,
        available=True,
        completed_cycles=completed_count,
        lookback_cycles_used=len(l_hist),
        last_anchor_low_date=last_low_str,
        last_anchor_conf_date=last_conf_str,
        current_age=current_age,
        primary_start_offset=p10,
        primary_end_offset=p90,
        primary_start_date=primary_start_dt.strftime("%Y-%m-%d"),
        primary_end_date=primary_end_dt.strftime("%Y-%m-%d"),
        high_conf_start_offset=p05,
        high_conf_end_offset=p95,
        high_conf_start_date=high_conf_start_dt.strftime("%Y-%m-%d"),
        high_conf_end_date=high_conf_end_dt.strftime("%Y-%m-%d"),
        phase=phase,
        days_to_primary_start=days_to_start,
        days_to_primary_end=days_to_end,
    )


def _slice_closed_candles(df: Optional[pd.DataFrame]) -> pd.DataFrame:
    """Mengisolasi deret candle yang sudah resmi tertutup sesuai Closed-Candle Baseline."""
    if df is None or len(df) == 0:
        return pd.DataFrame()
    if len(df) > 1:
        return df.iloc[:-1].copy()
    return df.copy()


def calculate_cycle_timing(
    df_daily_closed: pd.DataFrame,
    df_weekly_closed: pd.DataFrame,
) -> CycleTimingFacts:
    """Menghitung pasangan kalibrasi AQCW DCL dan WCL dari Closed-Candle Baseline."""
    return CycleTimingFacts(
        dcl=calculate_aqcw_window(df_daily_closed, "DCL"),
        wcl=calculate_aqcw_window(df_weekly_closed, "WCL"),
    )


class RawFactsAnalyzer:
    """Modul mendalam untuk ekstraksi fakta kuantitatif valuasi dan momentum Spot DCA."""

    @classmethod
    def extract_cycle_timing_from_raw(
        cls,
        df_daily: Optional[pd.DataFrame],
        df_weekly: Optional[pd.DataFrame],
    ) -> CycleTimingFacts:
        """Mengekstrak fakta AQCW DCL & WCL dari DataFrame mentah dengan isolasi closed-candle."""
        return calculate_cycle_timing(
            _slice_closed_candles(df_daily),
            _slice_closed_candles(df_weekly),
        )

    @classmethod
    def extract_cycle_timing_from_context(
        cls,
        context: MarketContext,
    ) -> Tuple[CycleTimingFacts, Optional[CycleTimingFacts]]:
        """Mengekstrak fakta siklus aset target dan BTC Macro Cycle Benchmark dari MarketContext."""
        asset_timing = cls.extract_cycle_timing_from_raw(context.df_daily, context.df_weekly)
        btc_macro: Optional[CycleTimingFacts] = None
        if not is_btc_symbol(context.symbol) and (
            context.df_btc_daily is not None or context.df_btc_weekly is not None
        ):
            btc_macro = cls.extract_cycle_timing_from_raw(
                context.df_btc_daily, context.df_btc_weekly
            )
        return asset_timing, btc_macro

    @classmethod
    def analyze_context(
        cls,
        context: MarketContext,
        currency: str = "USDT",
        fx_rate: Optional[float] = None,
        min_notional: Optional[float] = None,
        display_symbol: Optional[str] = None,
    ) -> IndicatorFacts:
        """Mengekstrak fakta indikator langsung dari MarketContext."""
        return cls.extract_facts(
            symbol=context.symbol,
            df_daily=context.df_daily,
            df_weekly=context.df_weekly,
            fear_greed=(context.fear_greed_score, context.fear_greed_text),
            perf_vs_btc_30d=context.perf_vs_btc_30d,
            btc_perf_30d=context.btc_perf_30d,
            btc_perf_90d=context.btc_perf_90d,
            source_exchange=context.source_exchange,
            currency=currency,
            fx_rate=fx_rate,
            min_notional=min_notional,
            display_symbol=display_symbol or context.symbol,
            df_btc_daily=context.df_btc_daily,
            df_btc_weekly=context.df_btc_weekly,
        )

    @classmethod
    def extract_facts(
        cls,
        symbol: str,
        df_daily: pd.DataFrame,
        df_weekly: pd.DataFrame,
        fear_greed: Tuple[Optional[int], Optional[str]],
        perf_vs_btc_30d: Optional[float] = None,
        btc_perf_30d: Optional[float] = None,
        btc_perf_90d: Optional[float] = None,
        source_exchange: str = "Binance Spot",
        currency: str = "USDT",
        fx_rate: Optional[float] = None,
        min_notional: Optional[float] = None,
        display_symbol: Optional[str] = None,
        df_btc_daily: Optional[pd.DataFrame] = None,
        df_btc_weekly: Optional[pd.DataFrame] = None,
    ) -> IndicatorFacts:
        """Mengagregasikan fakta teknikal dengan pemisahan Closed-Candle Baseline vs Live Price."""
        current_price = float(df_daily["close"].iloc[-1])
        price_range_30 = _calculate_price_range_30d(df_daily)

        df_daily_closed = _slice_closed_candles(df_daily)
        df_weekly_closed = _slice_closed_candles(df_weekly)

        # 1. Moving Averages Harian
        sma_200d_series = _calculate_sma(df_daily_closed["close"], SMA_200D_WINDOW)
        sma_200d = float(sma_200d_series.iloc[-1]) if not np.isnan(sma_200d_series.iloc[-1]) else None
        sma_200d_dev = (((current_price - sma_200d) / sma_200d) * 100.0) if sma_200d else None

        ema_50d_series = _calculate_ema(df_daily_closed["close"], EMA_50D_WINDOW)
        ema_50d = float(ema_50d_series.iloc[-1]) if not np.isnan(ema_50d_series.iloc[-1]) else None
        ema_50d_dev = (((current_price - ema_50d) / ema_50d) * 100.0) if ema_50d else None

        # 2. 200W SMA
        sma_200w = None
        sma_200w_dev = None
        sma_200w_avail = False
        if len(df_weekly_closed) >= SMA_200W_WINDOW:
            sma_200w_series = _calculate_sma(df_weekly_closed["close"], SMA_200W_WINDOW)
            val = sma_200w_series.iloc[-1]
            if not np.isnan(val):
                sma_200w = float(val)
                sma_200w_dev = ((current_price - sma_200w) / sma_200w) * 100.0
                sma_200w_avail = True

        # 3. Volume Profile 90-Hari & Jangkar VWAP
        poc = _calculate_volume_poc(df_daily_closed, days=POC_DAYS, num_bins=POC_BINS)
        vwap_facts = _calculate_vwap_facts(df_daily, current_price=current_price)

        # 4. Momentum: RSI Daily & Weekly
        rsi_daily_series = _calculate_rsi(df_daily_closed["close"], RSI_WINDOW)
        rsi_daily = float(rsi_daily_series.iloc[-1]) if not np.isnan(rsi_daily_series.iloc[-1]) else None

        rsi_weekly = None
        if len(df_weekly_closed) >= RSI_WINDOW:
            rsi_weekly_series = _calculate_rsi(df_weekly_closed["close"], RSI_WINDOW)
            val = rsi_weekly_series.iloc[-1]
            if not np.isnan(val):
                rsi_weekly = float(val)

        # 5. Bollinger Bands (20, 2) Daily
        bb_u, bb_m, bb_l, _ = _calculate_bollinger_bands(
            df_daily_closed["close"], BOLLINGER_WINDOW, BOLLINGER_STD_DEV
        )
        upper_val = float(bb_u.iloc[-1])
        middle_val = float(bb_m.iloc[-1])
        lower_val = float(bb_l.iloc[-1])
        bandwidth_val = upper_val - lower_val
        pct_b_live = ((current_price - lower_val) / bandwidth_val) if bandwidth_val > 0 else 0.5

        bollinger = BollingerBands(
            upper=upper_val,
            middle=middle_val,
            lower=lower_val,
            percent_b=float(pct_b_live),
        )

        # 6. ATR-14 Daily
        atr_series = _calculate_atr(
            df_daily_closed["high"], df_daily_closed["low"], df_daily_closed["close"], ATR_WINDOW
        )
        atr_val = float(atr_series.iloc[-1]) if not np.isnan(atr_series.iloc[-1]) else 0.0
        atr_pct = (atr_val / current_price) * 100.0 if current_price > 0 else 0.0

        # 7. Snapshot 5 Candle Harian Terakhir
        mini_candles = _calculate_mini_candles(df_daily, count=5)

        # 8. Kalibrasi Jendela Waktu Siklus AQCW (DCL & WCL) berbasis Closed-Candle Baseline
        cycle_timing = calculate_cycle_timing(df_daily_closed, df_weekly_closed)

        fg_score, fg_text = fear_greed
        is_btc = is_btc_symbol(symbol)

        btc_macro_cycle_timing: Optional[CycleTimingFacts] = None
        if not is_btc and (df_btc_daily is not None or df_btc_weekly is not None):
            btc_macro_cycle_timing = cls.extract_cycle_timing_from_raw(
                df_btc_daily, df_btc_weekly
            )

        resolved_min_notional = min_notional if min_notional is not None else (
            MIN_NOTIONAL_IDR if currency.upper() == "IDR" else MIN_NOTIONAL_USDT
        )

        facts = IndicatorFacts(
            symbol=display_symbol or symbol,
            current_price=current_price,
            price_range_30d=price_range_30,
            sma_200w=sma_200w,
            sma_200w_dev_pct=sma_200w_dev,
            sma_200w_available=sma_200w_avail,
            sma_200d=sma_200d,
            sma_200d_dev_pct=sma_200d_dev,
            ema_50d=ema_50d,
            ema_50d_dev_pct=ema_50d_dev,
            poc_90d=poc,
            vwap=vwap_facts,
            rsi_14_daily=rsi_daily,
            rsi_14_weekly=rsi_weekly,
            bollinger=bollinger,
            atr_14_daily=atr_val,
            atr_14_pct_of_price=atr_pct,
            fear_greed_score=fg_score,
            fear_greed_text=fg_text,
            perf_vs_btc_30d_pct=perf_vs_btc_30d,
            btc_perf_30d_pct=btc_perf_30d,
            btc_perf_90d_pct=btc_perf_90d,
            is_btc=is_btc,
            source_exchange=source_exchange,
            recent_candles=mini_candles,
            cycle_timing=cycle_timing,
            btc_macro_cycle_timing=btc_macro_cycle_timing,
            currency=currency.upper(),
            fx_rate=fx_rate,
            min_notional=resolved_min_notional,
            display_symbol=display_symbol or symbol,
        )
        facts.guardrails = resolve_execution_guardrails(facts)
        return facts
