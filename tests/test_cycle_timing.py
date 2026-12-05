"""Unit dan integration test bebas jaringan untuk AQCW Cycle-Low Timing (DCL & WCL)."""

from typing import List
from unittest.mock import MagicMock
import pandas as pd
import requests

from spot_prompt.analyzer import (
    AQCW_MAX_LOOKBACK,
    AQCW_MIN_CYCLES,
    _AQCW_PARAMS_MAP,
    RawFactsAnalyzer,
    _detect_confirmed_cycles,
    calculate_aqcw_window,
    calculate_cycle_timing,
)
from spot_prompt.data_client import MarketContext, MarketDataClient
from spot_prompt.models import ExecutionConfig
from spot_prompt.pipeline import PipelineOptions, PromptPipeline


def _make_periodic_ohlc(
    start_date: str,
    step_days: int,
    cycle_lengths: List[int],
    tail_bars: int = 15,
    base_price: float = 100.0,
) -> pd.DataFrame:
    """Membuat deret OHLC sintetis dengan lembah siklus (trough) yang terdefinisi presisi."""
    trough_indices: List[int] = [10]
    for length in cycle_lengths:
        trough_indices.append(trough_indices[-1] + length)

    total_bars = trough_indices[-1] + tail_bars + 1
    trough_set = set(trough_indices)

    dates = pd.date_range(start=start_date, periods=total_bars, freq=f"{step_days}D", tz="UTC")
    rows = []
    for i in range(total_bars):
        dist = min(abs(i - t) for t in trough_indices)
        price = base_price + min(dist, 12) * 3.0
        if i in trough_set:
            low = price - 8.0
            close = price - 6.0
            high = price - 3.0
            open_p = price - 4.0
        else:
            low = price - 1.0
            high = price + 1.5
            close = price + 0.5
            open_p = price
        rows.append(
            {
                "timestamp": int(dates[i].value // 10**6),
                "open": float(open_p),
                "high": float(high),
                "low": float(low),
                "close": float(close),
                "volume": 1000.0,
            }
        )
    return pd.DataFrame(rows)


def _df_to_binance_rows(df: pd.DataFrame) -> list:
    """Mengonversi DataFrame OHLCV ke format list klines Binance untuk mock session HTTP."""
    return [
        [
            int(row["timestamp"]),
            str(row["open"]),
            str(row["high"]),
            str(row["low"]),
            str(row["close"]),
            str(row["volume"]),
        ]
        for _, row in df.iterrows()
    ]


def test_dcl_aqcw_periodic_cycles_quantiles_and_phases():
    """AQCW DCL menghitung kuantil asimetris dan klasifikasi PRE-WINDOW / IN-WINDOW / OVERDUE."""
    cycle_lengths = [50, 55, 60, 65, 52, 58, 62, 64, 56, 60]  # 10 siklus selesai

    df_pre = _make_periodic_ohlc("2023-01-01", 1, cycle_lengths, tail_bars=10)
    res_pre = calculate_aqcw_window(df_pre, "DCL")
    assert res_pre.available is True
    assert res_pre.timeframe == "DCL"
    assert res_pre.unit == "hari"
    assert res_pre.completed_cycles == len(cycle_lengths)
    assert res_pre.lookback_cycles_used == len(cycle_lengths)
    assert res_pre.phase == "PRE-WINDOW"
    assert res_pre.days_to_primary_start is not None and res_pre.days_to_primary_start > 0
    assert res_pre.days_to_primary_end is not None and res_pre.days_to_primary_end >= res_pre.days_to_primary_start
    assert res_pre.high_conf_start_offset <= res_pre.primary_start_offset
    assert res_pre.primary_start_offset <= res_pre.primary_end_offset
    assert res_pre.primary_end_offset <= res_pre.high_conf_end_offset

    df_in = _make_periodic_ohlc("2023-01-01", 1, cycle_lengths, tail_bars=58)
    res_in = calculate_aqcw_window(df_in, "DCL")
    assert res_in.available is True
    assert res_in.phase == "IN-WINDOW"
    assert res_in.days_to_primary_start == 0
    assert res_in.days_to_primary_end is not None and res_in.days_to_primary_end >= 0

    df_over = _make_periodic_ohlc("2023-01-01", 1, cycle_lengths, tail_bars=90)
    res_over = calculate_aqcw_window(df_over, "DCL")
    assert res_over.available is True
    assert res_over.phase == "OVERDUE"
    assert res_over.days_to_primary_start == 0
    assert res_over.days_to_primary_end is not None and res_over.days_to_primary_end < 0

    # Uji is_double_confluence == True dari calculate_cycle_timing (DCL IN-WINDOW + WCL IN-WINDOW)
    df_w_in = _make_periodic_ohlc("2015-01-05", 7, [28, 30, 29, 31, 30, 27, 32, 29, 30], tail_bars=29)
    ct_dc = calculate_cycle_timing(df_in, df_w_in)
    assert ct_dc.dcl.phase == "IN-WINDOW"
    assert ct_dc.wcl.phase == "IN-WINDOW"
    assert ct_dc.is_double_confluence is True


def test_dcl_causal_no_lookahead_and_right_neighborhood_delay():
    """Detektor DCL bebas lookahead: 3 bar terakhir tidak pernah jadi kandidat & ledger lampau stabil."""
    cycle_lengths = [55, 60, 58, 62, 57, 61, 59, 60, 56]
    df_base = _make_periodic_ohlc("2023-01-01", 1, cycle_lengths, tail_bars=20)
    dcl_params = _AQCW_PARAMS_MAP["DCL"]
    cycles_before = _detect_confirmed_cycles(df_base, dcl_params)

    df_ext = df_base.copy()
    last_ts = int(df_ext["timestamp"].iloc[-1])
    extra_rows = pd.DataFrame(
        [
            {"timestamp": last_ts + 86_400_000, "open": 80.0, "high": 82.0, "low": 40.0, "close": 45.0, "volume": 1000.0},
            {"timestamp": last_ts + 2 * 86_400_000, "open": 45.0, "high": 90.0, "low": 44.0, "close": 88.0, "volume": 1000.0},
        ]
    )
    df_ext = pd.concat([df_ext, extra_rows], ignore_index=True)
    cycles_after = _detect_confirmed_cycles(df_ext, dcl_params)

    assert cycles_after == cycles_before


def test_dcl_confirmation_rules_isolated_and_causal_recog_idx():
    """Menguji ketiga syarat konfirmasi DCL secara terisolasi dan menolak spike sesaat sebelum recog_idx."""
    dates = pd.date_range("2024-01-01", periods=25, freq="1D", tz="UTC")
    dcl_params = _AQCW_PARAMS_MAP["DCL"]

    def _base_trough_df() -> pd.DataFrame:
        # 10 bar awal turun dari 200 ke 110, bar 10 = trough low=50, bar 11..24 datar rendah di bawah SMA_10 & short_high
        rows = []
        for i in range(25):
            if i < 10:
                c = 200.0 - i * 8.0
                rows.append({"timestamp": int(dates[i].value // 10**6), "open": c, "high": c + 10.0, "low": c - 2.0, "close": c, "volume": 1000.0})
            elif i == 10:
                rows.append({"timestamp": int(dates[i].value // 10**6), "open": 60.0, "high": 65.0, "low": 50.0, "close": 55.0, "volume": 1000.0})
            else:
                # Tetap di atas low=50 namun di bawah SMA_10 & short_high, dan tidak mencetak 2 higher closes
                c = 60.0 if i % 2 == 1 else 58.0
                rows.append({"timestamp": int(dates[i].value // 10**6), "open": c, "high": c + 2.0, "low": 55.0, "close": c, "volume": 1000.0})
        return pd.DataFrame(rows)

    # 0. Tanpa bukti konfirmasi valid pada bar 13..20 -> tidak terkonfirmasi
    df_none = _base_trough_df()
    # Lonjakan sesaat di bar 11 (sebelum recog_idx=13) yang langsung gugur di bar 12..13 tidak boleh mengonfirmasi
    df_none.loc[11, "close"] = 250.0
    assert _detect_confirmed_cycles(df_none, dcl_params) == []

    # 1. Syarat 1: Close > SMA_10 saja (tetap di bawah short_high=154, tanpa 2 higher closes)
    df_sma = _base_trough_df()
    df_sma.loc[15, "close"] = 110.0  # SMA_10 sekitar ~68, short_high[7..9] = 154
    cycles_sma = _detect_confirmed_cycles(df_sma, dcl_params)
    assert len(cycles_sma) == 1
    assert cycles_sma[0][0] == dates[10]
    assert cycles_sma[0][1] == dates[15]

    # 2. Syarat 2: Break short_high pada bar 13 (recog_idx)
    df_sh = _base_trough_df()
    df_sh.loc[13, "close"] = 160.0
    cycles_sh = _detect_confirmed_cycles(df_sh, dcl_params)
    assert len(cycles_sh) == 1
    assert cycles_sh[0][1] == dates[13]

    # 3. Syarat 3: 2 consecutive higher closes saja (di bawah SMA_10 & short_high)
    df_two = _base_trough_df()
    df_two.loc[13, "close"] = 58.0
    df_two.loc[14, "close"] = 59.0
    df_two.loc[15, "close"] = 60.0
    cycles_two = _detect_confirmed_cycles(df_two, dcl_params)
    assert len(cycles_two) == 1
    assert cycles_two[0][1] == dates[15]


def test_min_spacing_filters_half_cycle_noise_dcl_and_wcl():
    """Lembah half-cycle < 25 hari (DCL) dan < 12 minggu (WCL) harus diabaikan."""
    # DCL min spacing 25 hari
    df_d = _make_periodic_ohlc("2023-01-01", 1, [60] * 9, tail_bars=15)
    df_d.loc[20, "low"] = 70.0
    df_d.loc[20, "close"] = 72.0
    df_d.loc[23, "close"] = 130.0
    res_d = calculate_aqcw_window(df_d, "DCL")
    assert res_d.available is True
    assert res_d.completed_cycles == 9

    # WCL min spacing 12 minggu
    df_w = _make_periodic_ohlc("2015-01-05", 7, [30] * 9, tail_bars=10)
    df_w.loc[15, "low"] = 70.0  # Hanya 5 minggu sesudah trough pertama (indeks 10)
    df_w.loc[15, "close"] = 72.0
    df_w.loc[16, "close"] = 135.0
    res_w = calculate_aqcw_window(df_w, "WCL")
    assert res_w.available is True
    assert res_w.completed_cycles == 9


def test_dcl_burn_in_exact_boundary_and_lookback_cap_20():
    """< 8 siklus -> N/A; tepat 8 siklus -> aktif; > 20 siklus -> hanya 20 siklus terakhir."""
    df_7 = _make_periodic_ohlc("2024-01-01", 1, [60] * 7, tail_bars=10)
    res_7 = calculate_aqcw_window(df_7, "DCL")
    assert res_7.available is False
    assert res_7.completed_cycles == 7
    assert f"minimal {AQCW_MIN_CYCLES}" in (res_7.unavailable_reason or "")

    df_8 = _make_periodic_ohlc("2023-06-01", 1, [60] * 8, tail_bars=10)
    res_8 = calculate_aqcw_window(df_8, "DCL")
    assert res_8.available is True
    assert res_8.completed_cycles == 8
    assert res_8.lookback_cycles_used == 8

    df_long = _make_periodic_ohlc("2019-01-01", 1, [90] * 5 + [45] * 20, tail_bars=10)
    res_long = calculate_aqcw_window(df_long, "DCL")
    assert res_long.available is True
    assert res_long.completed_cycles == 25
    assert res_long.lookback_cycles_used == AQCW_MAX_LOOKBACK
    assert res_long.primary_start_offset == 45
    assert res_long.primary_end_offset <= 52


def test_wcl_monday_start_and_non_monday_guard():
    """WCL aktif pada candle mingguan mulai Senin UTC dan degradasi ke N/A bila bukan Senin."""
    cycle_lengths_w = [26, 28, 30, 32, 29, 31, 27, 30, 28]
    df_weekly_mon = _make_periodic_ohlc("2015-01-05", 7, cycle_lengths_w, tail_bars=8)
    res_mon = calculate_aqcw_window(df_weekly_mon, "WCL")
    assert res_mon.available is True
    assert res_mon.timeframe == "WCL"
    assert res_mon.unit == "minggu"
    assert res_mon.completed_cycles == len(cycle_lengths_w)
    assert res_mon.phase == "PRE-WINDOW"

    df_weekly_wed = df_weekly_mon.copy()
    df_weekly_wed["timestamp"] = df_weekly_wed["timestamp"] + 2 * 86_400_000
    res_wed = calculate_aqcw_window(df_weekly_wed, "WCL")
    assert res_wed.available is False
    assert res_wed.unavailable_reason == "non-Monday weekly alignment"


def test_hybrid_altcoin_prompt_renders_aqcw_btc_benchmark_and_partial_degradation():
    """Pipeline altcoin merender AQCW per-aset, BTC Macro Benchmark (termasuk parsial), dan Aturan 8."""
    df_alt_daily = _make_periodic_ohlc("2024-06-01", 1, [50] * 4, tail_bars=10, base_price=150.0)
    df_alt_weekly = _make_periodic_ohlc("2024-06-03", 7, [20] * 2, tail_bars=5, base_price=150.0)
    df_btc_daily = _make_periodic_ohlc("2022-01-01", 1, [55, 60, 58, 62, 57, 61, 59, 60, 58], tail_bars=12, base_price=60000.0)
    df_btc_weekly = _make_periodic_ohlc("2015-01-05", 7, [28, 30, 29, 31, 30, 27, 32, 29, 30], tail_bars=8, base_price=60000.0)

    context = MarketContext(
        symbol="SOLUSDT",
        df_daily=df_alt_daily,
        df_weekly=df_alt_weekly,
        source_exchange="Binance Spot",
        fear_greed_score=45,
        fear_greed_text="Fear",
        perf_vs_btc_30d=4.5,
        df_btc_daily=df_btc_daily,
        df_btc_weekly=df_btc_weekly,
    )

    mock_client = MagicMock(spec=MarketDataClient)
    mock_client.fetch_context.return_value = context

    pipeline = PromptPipeline(data_client=mock_client)
    res = pipeline.execute(
        ExecutionConfig(symbol="SOLUSDT", budget=300.0, mode="conservative"),
        options=PipelineOptions(save_to_disk=False, copy_clipboard=False),
    )

    assert res.facts is not None
    assert res.facts.cycle_timing.dcl.available is False
    assert res.facts.cycle_timing.is_double_confluence is False
    assert res.facts.btc_macro_cycle_timing.dcl.available is True
    assert res.facts.btc_macro_cycle_timing.wcl.available is True
    assert res.facts.btc_macro_cycle_timing.dcl.days_to_primary_start is not None
    assert res.facts.btc_macro_cycle_timing.dcl.days_to_primary_end is not None

    prompt = res.rendered_prompt
    assert "Adaptive Quantile-Calibrated Cycle Window (AQCW — Closed-Candle Baseline)" in prompt
    assert "AQCW mengkalibrasi jendela waktu siklus berbasis kuantil empiris bergulir" in prompt
    assert "Double Confluence (DCL & WCL sama-sama IN-WINDOW): N/A" in prompt
    assert "Double Confluence BTC (DCL & WCL sama-sama IN-WINDOW):" in prompt
    assert "[SOFT WARNING" not in prompt

    # Uji tampilan fase OVERDUE pada template prompt BTC
    df_btc_over = _make_periodic_ohlc("2022-01-01", 1, [55, 60, 58, 62, 57, 61, 59, 60, 58], tail_bars=90, base_price=60000.0)
    btc_over_ctx = MarketContext(
        symbol="BTCUSDT",
        df_daily=df_btc_over,
        df_weekly=df_btc_weekly,
        source_exchange="Binance Spot",
        fear_greed_score=40,
        fear_greed_text="Fear",
        btc_perf_30d=-5.0,
        btc_perf_90d=10.0,
    )
    mock_btc_client = MagicMock(spec=MarketDataClient)
    mock_btc_client.fetch_context.return_value = btc_over_ctx
    res_over_prompt = PromptPipeline(data_client=mock_btc_client).execute(
        ExecutionConfig(symbol="BTCUSDT", budget=300.0, mode="moderate"),
        options=PipelineOptions(save_to_disk=False, copy_clipboard=False),
    )
    assert "Lewat batas 90th: +" in res_over_prompt.rendered_prompt
    assert "BTC Macro Cycle Benchmark (AQCW — Acuan Siklus Induk Bitcoin)" in prompt
    assert "Jendela Primer (10th–90th)" in prompt
    assert "Jendela High-Confidence (5th–95th)" in prompt
    assert "CYCLE TIMING PACING GUARDRAIL" in prompt
    assert "time alone does not create a low" in prompt

    # Degradasi parsial: hanya df_btc_daily tersedia (df_btc_weekly=None) -> BTC DCL tetap aktif, WCL N/A
    partial_facts = RawFactsAnalyzer.extract_facts(
        symbol="SOLUSDT",
        df_daily=df_alt_daily,
        df_weekly=df_alt_weekly,
        fear_greed=(45, "Fear"),
        df_btc_daily=df_btc_daily,
        df_btc_weekly=None,
    )
    assert partial_facts.btc_macro_cycle_timing is not None
    assert partial_facts.btc_macro_cycle_timing.dcl.available is True
    assert partial_facts.btc_macro_cycle_timing.wcl.available is False


def test_data_client_session_limits_btc_no_double_fetch_and_reuse():
    """Menguji limit default 1000/500, nol double-fetch BTC, reuse df_btc_daily, dan degradasi aman."""
    df_daily = _make_periodic_ohlc("2024-01-01", 1, [40] * 3, tail_bars=10)
    df_weekly = _make_periodic_ohlc("2024-01-01", 7, [15] * 2, tail_bars=5)
    daily_json = _df_to_binance_rows(df_daily)
    weekly_json = _df_to_binance_rows(df_weekly)

    def _make_resp(payload, status_code=200):
        resp = MagicMock()
        resp.status_code = status_code
        resp.json.return_value = payload
        resp.raise_for_status.return_value = None
        return resp

    # 1. BTCUSDT: hanya 3 panggilan HTTP (1d limit=1000, 1w limit=500, fng) — nol double-fetch BTC
    btc_calls = []
    sess_btc = MagicMock(spec=requests.Session)

    def btc_side_effect(url, params=None, timeout=None):
        btc_calls.append((url, params))
        if "alternative.me" in url:
            return _make_resp({"data": [{"value": "50", "value_classification": "Neutral"}]})
        return _make_resp(daily_json if params["interval"] == "1d" else weekly_json)

    sess_btc.get.side_effect = btc_side_effect
    ctx_btc = MarketDataClient(session=sess_btc).fetch_context("BTCUSDT")
    assert ctx_btc.btc_perf_30d is not None
    assert ctx_btc.btc_perf_90d is not None
    assert len(btc_calls) == 3
    assert btc_calls[0][1]["limit"] == 1000
    assert btc_calls[1][1]["limit"] == 500

    # 2. Altcoin saat SOLBTC 404: df_btc_daily dipakai ulang untuk perf_vs_btc_30d (tanpa tarik BTCUSDT kedua kali)
    alt_calls = []
    sess_alt = MagicMock(spec=requests.Session)

    def alt_side_effect(url, params=None, timeout=None):
        alt_calls.append((url, params))
        if "alternative.me" in url:
            return _make_resp({"data": [{"value": "50", "value_classification": "Neutral"}]})
        sym = (params or {}).get("symbol") or (params or {}).get("currency_pair", "")
        if "SOLBTC" in sym or "SOL_BTC" in sym:
            return _make_resp({"code": -1121, "msg": "Invalid symbol."}, status_code=400)
        return _make_resp(daily_json if (params or {}).get("interval") in ("1d",) else weekly_json)

    sess_alt.get.side_effect = alt_side_effect
    ctx_alt = MarketDataClient(session=sess_alt).fetch_context("SOLUSDT")
    assert ctx_alt.df_btc_daily is not None
    assert ctx_alt.perf_vs_btc_30d is not None
    btc_kline_calls = [c for c in alt_calls if (c[1] or {}).get("symbol") == "BTCUSDT"]
    assert len(btc_kline_calls) == 2  # Hanya 1d & 1w sekali, dipakai ulang untuk rasio sintetis

    # 3. Altcoin saat penarikan sekunder BTCUSDT gagal: degradasi aman ke None tanpa menggagalkan SOLUSDT
    sess_fail = MagicMock(spec=requests.Session)

    def fail_btc_side_effect(url, params=None, timeout=None):
        if "alternative.me" in url:
            return _make_resp({"data": [{"value": "50", "value_classification": "Neutral"}]})
        sym = (params or {}).get("symbol") or (params or {}).get("currency_pair", "")
        if "SOLUSDT" in sym or "SOL_USDT" in sym:
            return _make_resp(daily_json if (params or {}).get("interval") == "1d" else weekly_json)
        raise requests.exceptions.Timeout("Simulasi timeout sekunder")

    sess_fail.get.side_effect = fail_btc_side_effect
    ctx_fail = MarketDataClient(session=sess_fail).fetch_context("SOLUSDT")
    assert ctx_fail.symbol == "SOLUSDT"
    assert ctx_fail.df_btc_daily is None
    assert ctx_fail.df_btc_weekly is None
