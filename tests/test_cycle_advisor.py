"""Unit dan integration test bebas jaringan untuk AQCW Cycle-Low Timing Advisor & Radar."""

from unittest.mock import MagicMock
import pandas as pd
import requests

from spot_prompt.cycle_advisor import (
    evaluate_cycle_timing,
    format_cycle_assessment_lines,
    format_cycle_cli_summary,
    format_radar_table,
    resolve_watchlist,
    scan_timing_radar,
)
from spot_prompt.data_client import MarketDataClient
from spot_prompt.models import CycleTimingFacts, CycleWindowFacts


def _make_window(
    timeframe: str,
    phase: str,
    *,
    available: bool = True,
    days_to_start: int = 0,
    days_to_end: int = 5,
    completed_cycles: int = 10,
) -> CycleWindowFacts:
    """Membuat fixture CycleWindowFacts deterministik untuk pengujian advisor."""
    unit = "hari" if timeframe == "DCL" else "minggu"
    if not available:
        return CycleWindowFacts(
            timeframe=timeframe,
            unit=unit,
            available=False,
            unavailable_reason=f"Baru {completed_cycles} dari minimal 8 siklus selesai",
            completed_cycles=completed_cycles,
        )
    return CycleWindowFacts(
        timeframe=timeframe,
        unit=unit,
        available=True,
        completed_cycles=completed_cycles,
        lookback_cycles_used=min(completed_cycles, 20),
        last_anchor_low_date="2026-10-15",
        last_anchor_conf_date="2026-10-19",
        current_age=45 if timeframe == "DCL" else 20,
        primary_start_offset=50 if timeframe == "DCL" else 24,
        primary_end_offset=65 if timeframe == "DCL" else 33,
        primary_start_date="2026-12-04",
        primary_end_date="2026-12-19",
        high_conf_start_offset=46 if timeframe == "DCL" else 22,
        high_conf_end_offset=70 if timeframe == "DCL" else 36,
        high_conf_start_date="2026-11-30",
        high_conf_end_date="2026-12-24",
        phase=phase,
        days_to_primary_start=days_to_start,
        days_to_primary_end=days_to_end,
    )


def test_evaluate_cycle_timing_all_levels_and_btc_proxy():
    """Memverifikasi pemetaan IDEAL / INFO / WARN termasuk Double Confluence dan Proksi BTC."""
    # 1. IDEAL: Double Confluence (DCL & WCL sama-sama IN-WINDOW)
    dc_timing = CycleTimingFacts(
        dcl=_make_window("DCL", "IN-WINDOW", days_to_start=0, days_to_end=8),
        wcl=_make_window("WCL", "IN-WINDOW", days_to_start=0, days_to_end=14),
    )
    a_dc = evaluate_cycle_timing("BTC", dc_timing)
    assert a_dc.level == "IDEAL"
    assert a_dc.is_double_confluence is True
    assert a_dc.days_to_window == 0
    assert "Double Confluence" in a_dc.headline

    # 2. IDEAL: DCL IN-WINDOW saja (WCL PRE-WINDOW)
    dcl_only = CycleTimingFacts(
        dcl=_make_window("DCL", "IN-WINDOW", days_to_start=0, days_to_end=6),
        wcl=_make_window("WCL", "PRE-WINDOW", days_to_start=21, days_to_end=49),
    )
    a_dcl = evaluate_cycle_timing("ETH", dcl_only)
    assert a_dcl.level == "IDEAL"
    assert a_dcl.is_double_confluence is False

    # 3. IDEAL: DCL OVERDUE + WCL IN-WINDOW
    overdue_wcl = CycleTimingFacts(
        dcl=_make_window("DCL", "OVERDUE", days_to_start=0, days_to_end=-3),
        wcl=_make_window("WCL", "IN-WINDOW", days_to_start=0, days_to_end=10),
    )
    a_ov_wcl = evaluate_cycle_timing("SOL", overdue_wcl)
    assert a_ov_wcl.level == "IDEAL"

    # 4. INFO: DCL OVERDUE tanpa WCL IN-WINDOW
    overdue_only = CycleTimingFacts(
        dcl=_make_window("DCL", "OVERDUE", days_to_start=0, days_to_end=-4),
        wcl=_make_window("WCL", "PRE-WINDOW", days_to_start=30, days_to_end=60),
    )
    a_ov = evaluate_cycle_timing("SOL", overdue_only)
    assert a_ov.level == "INFO"
    assert "+4 hari" in a_ov.headline

    # 5. INFO: PRE-WINDOW dekat (<= 7 hari)
    near_timing = CycleTimingFacts(
        dcl=_make_window("DCL", "PRE-WINDOW", days_to_start=5, days_to_end=20),
        wcl=_make_window("WCL", "PRE-WINDOW", days_to_start=25, days_to_end=55),
    )
    a_near = evaluate_cycle_timing("AVAX", near_timing)
    assert a_near.level == "INFO"
    assert a_near.days_to_window == 5

    # 6. WARN: PRE-WINDOW jauh (> 7 hari)
    far_timing = CycleTimingFacts(
        dcl=_make_window("DCL", "PRE-WINDOW", days_to_start=18, days_to_end=33),
        wcl=_make_window("WCL", "PRE-WINDOW", days_to_start=40, days_to_end=70),
    )
    a_far = evaluate_cycle_timing("ADA", far_timing)
    assert a_far.level == "WARN"
    assert a_far.days_to_window == 18

    # 7. Fallback Koin Muda ke BTC Macro Benchmark (level dibatasi max INFO saat BTC IDEAL, atau WARN saat BTC jauh)
    young_timing = CycleTimingFacts(
        dcl=_make_window("DCL", "N/A", available=False, completed_cycles=3),
        wcl=_make_window("WCL", "N/A", available=False, completed_cycles=1),
    )
    a_proxy_ideal = evaluate_cycle_timing("SUI", young_timing, btc_macro_cycle_timing=dc_timing)
    assert a_proxy_ideal.using_btc_proxy is True
    assert a_proxy_ideal.level == "INFO"
    assert any("3/8 siklus DCL" in note for note in a_proxy_ideal.extra_notes)

    a_proxy_warn = evaluate_cycle_timing("SUI", young_timing, btc_macro_cycle_timing=far_timing)
    assert a_proxy_warn.using_btc_proxy is True
    assert a_proxy_warn.level == "WARN"

    # 8. Keduanya N/A -> INFO dengan panduan valuasi
    a_na = evaluate_cycle_timing("NEWCOIN", young_timing, btc_macro_cycle_timing=None)
    assert a_na.level == "INFO"
    assert a_na.dcl_phase == "N/A"
    assert a_na.days_to_window is None


def test_resolve_watchlist_parsing_env_and_default(monkeypatch, tmp_path):
    """resolve_watchlist mem-parse input CLI, membaca SPOT_PROMPT_WATCHLIST, dan fallback default."""
    monkeypatch.chdir(tmp_path)  # Pastikan .env repo tidak mengganggu isolasi test
    monkeypatch.delenv("SPOT_PROMPT_WATCHLIST", raising=False)

    assert resolve_watchlist(None) == ["BTC", "ETH", "SOL"]
    assert resolve_watchlist("AUTO") == ["AUTO"]
    assert resolve_watchlist("btc, eth sol, BTC") == ["BTC", "ETH", "SOL"]

    monkeypatch.setenv("SPOT_PROMPT_WATCHLIST", "btc, sui, hype, eth")
    assert resolve_watchlist(None) == ["BTC", "SUI", "HYPE", "ETH"]
    assert resolve_watchlist("") == ["BTC", "SUI", "HYPE", "ETH"]


def _make_ohlc_with_cycles(start: str, step_days: int, cycle_lengths: list, tail_bars: int) -> pd.DataFrame:
    troughs = [10]
    for length in cycle_lengths:
        troughs.append(troughs[-1] + length)
    total = troughs[-1] + tail_bars + 1
    trough_set = set(troughs)
    dates = pd.date_range(start=start, periods=total, freq=f"{step_days}D", tz="UTC")
    rows = []
    for i in range(total):
        dist = min(abs(i - t) for t in troughs)
        price = 100.0 + min(dist, 12) * 3.0
        if i in trough_set:
            rows.append([int(dates[i].value // 10**6), str(price - 4), str(price - 3), str(price - 8), str(price - 6), "1000"])
        else:
            rows.append([int(dates[i].value // 10**6), str(price), str(price + 1.5), str(price - 1), str(price + 0.5), "1000"])
    return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"]).astype(
        {"timestamp": "int64", "open": "float64", "high": "float64", "low": "float64", "close": "float64", "volume": "float64"}
    )


def _df_to_json(df: pd.DataFrame) -> list:
    return [[int(r["timestamp"]), str(r["open"]), str(r["high"]), str(r["low"]), str(r["close"]), str(r["volume"])] for _, r in df.iterrows()]


def test_scan_timing_radar_shared_btc_fetch_priority_sort_and_error_isolation():
    """scan_timing_radar menarik BTCUSDT hanya 1 kali, mengurutkan prioritas, dan mengisolasi koin error."""
    # BTC sedang IN-WINDOW (tail_bars=58 pada siklus ~58-60)
    btc_d = _df_to_json(_make_ohlc_with_cycles("2022-01-01", 1, [58, 60, 56, 62, 59, 61, 57, 60, 58], tail_bars=58))
    btc_w = _df_to_json(_make_ohlc_with_cycles("2015-01-05", 7, [28, 30, 29, 31, 30, 27, 32, 29, 30], tail_bars=10))
    # ETH sedang PRE-WINDOW jauh (tail_bars=12)
    eth_d = _df_to_json(_make_ohlc_with_cycles("2022-01-01", 1, [58, 60, 56, 62, 59, 61, 57, 60, 58], tail_bars=12))
    eth_w = _df_to_json(_make_ohlc_with_cycles("2015-01-05", 7, [28, 30, 29, 31, 30, 27, 32, 29, 30], tail_bars=10))
    # SUI koin muda (< 8 siklus) -> fallback proksi BTC (INFO)
    sui_d = _df_to_json(_make_ohlc_with_cycles("2025-01-01", 1, [40, 45], tail_bars=10))
    sui_w = _df_to_json(_make_ohlc_with_cycles("2025-01-06", 7, [15], tail_bars=4))

    def _resp(payload, code=200):
        r = MagicMock()
        r.status_code = code
        r.json.return_value = payload
        r.raise_for_status.return_value = None
        return r

    sess = MagicMock(spec=requests.Session)
    btc_calls = []

    def side_effect(url, params=None, timeout=None):
        sym = (params or {}).get("symbol") or (params or {}).get("currency_pair", "")
        iv = (params or {}).get("interval", "")
        is_daily = iv in ("1d",)
        if "BTC" in sym:
            btc_calls.append((sym, iv))
            return _resp(btc_d if is_daily else btc_w)
        if "ETH" in sym:
            return _resp(eth_d if is_daily else eth_w)
        if "SUI" in sym:
            return _resp(sui_d if is_daily else sui_w)
        return _resp({"code": -1121, "msg": "Invalid symbol."}, code=400)

    sess.get.side_effect = side_effect
    client = MarketDataClient(session=sess)

    rows = scan_timing_radar(["ETH", "INVALIDCOIN", "SUI", "BTC"], data_client=client)
    assert len(rows) == 4
    # BTCUSDT hanya ditarik 1x (1d & 1w) walaupun dipakai BTC dan proksi SUI
    assert len(btc_calls) == 2

    # Urutan prioritas: BTC (IDEAL) -> SUI (INFO proksi BTC) -> ETH (WARN) -> INVALIDCOIN (ERROR)
    assert [r.symbol for r in rows] == ["BTC", "SUI", "ETH", "INVALIDCOIN"]
    assert rows[0].assessment.level == "IDEAL"
    assert rows[1].assessment.using_btc_proxy is True
    assert rows[2].assessment.level == "WARN"
    assert rows[3].error is not None

    table_str = format_radar_table(rows)
    assert "Koin" in table_str
    assert "IDEAL" in table_str
    assert "INFO (BTC)" in table_str
    assert "ERROR" in table_str

    lines = format_cycle_assessment_lines(rows[0].assessment)
    assert len(lines) >= 3
    summary = format_cycle_cli_summary(rows[0].assessment)
    assert "[IDEAL AQCW]" in summary


def test_radar_deduplication_invalid_symbol_isolation_and_edge_formatting():
    """Menguji deduplikasi BTC/BTCUSDT, isolasi simbol kosong/invalid, DCL OVERDUE+WCL IN-WINDOW, dan PRE-WINDOW None."""
    from spot_prompt.cycle_advisor import RadarRow

    # 1. PRE-WINDOW dengan days_to_primary_start=None harus masuk WARN (bukan INFO ~0 hari)
    pre_none = CycleTimingFacts(
        dcl=CycleWindowFacts(
            timeframe="DCL",
            unit="hari",
            available=True,
            completed_cycles=10,
            lookback_cycles_used=10,
            current_age=10,
            primary_start_date="2026-12-20",
            primary_end_date="2027-01-05",
            phase="PRE-WINDOW",
            days_to_primary_start=None,
            days_to_primary_end=None,
        ),
        wcl=CycleWindowFacts(timeframe="WCL", unit="minggu", available=False),
    )
    a_none = evaluate_cycle_timing("TEST", pre_none)
    assert a_none.level == "WARN"
    assert a_none.days_to_window is None

    # 2. DCL OVERDUE + WCL IN-WINDOW di format_radar_table harus menyebut WCL aktif & sisa hari
    overdue_wcl = CycleTimingFacts(
        dcl=_make_window("DCL", "OVERDUE", days_to_start=0, days_to_end=-3),
        wcl=_make_window("WCL", "IN-WINDOW", days_to_start=0, days_to_end=10),
    )
    a_ov_wcl = evaluate_cycle_timing("SOL", overdue_wcl)
    tbl = format_radar_table([RadarRow(symbol="SOL", source_exchange="Binance Spot", assessment=a_ov_wcl)])
    assert "DCL overdue, WCL aktif (sisa ~10h)" in tbl

    # 3. scan_timing_radar: BTC & BTCUSDT dideduplikasi; simbol kosong "" terisolasi sebagai ERROR
    btc_d = _df_to_json(_make_ohlc_with_cycles("2022-01-01", 1, [58, 60, 56, 62, 59, 61, 57, 60, 58], tail_bars=58))
    btc_w = _df_to_json(_make_ohlc_with_cycles("2015-01-05", 7, [28, 30, 29, 31, 30, 27, 32, 29, 30], tail_bars=10))

    def _resp(payload, code=200):
        r = MagicMock()
        r.status_code = code
        r.json.return_value = payload
        r.raise_for_status.return_value = None
        return r

    sess = MagicMock(spec=requests.Session)
    sess.get.side_effect = lambda url, params=None, timeout=None: _resp(
        btc_d if (params or {}).get("interval") == "1d" else btc_w
    )
    rows = scan_timing_radar(["BTC", "", "BTCUSDT"], data_client=MarketDataClient(session=sess))
    assert len(rows) == 2
    assert rows[0].symbol == "BTC"
    assert rows[1].symbol == "<KOSONG>" and rows[1].error is not None
