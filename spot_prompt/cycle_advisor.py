"""Modul evaluator & radar jadwal menabung berbasis AQCW (DCL & WCL) untuk CLI dan Wizard."""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from typing import Any, Callable, List, Literal, Optional, Sequence, Tuple
from dotenv import load_dotenv

from spot_prompt.analyzer import RawFactsAnalyzer
from spot_prompt.config import (
    AQCW_APPROACHING_DAYS_THRESHOLD,
    DEFAULT_WATCHLIST,
    ENV_WATCHLIST,
)
from spot_prompt.data_client import MarketContext, MarketDataClient
from spot_prompt.models import CycleTimingFacts, CycleWindowFacts
from spot_prompt.normalizer import is_btc_symbol, resolve_pair_and_currency

TimingLevel = Literal["IDEAL", "INFO", "WARN"]

_LEVEL_STYLES = {
    "IDEAL": ("IDEAL", "bright_green"),
    "INFO": ("INFO", "bright_cyan"),
    "WARN": ("SOFT WARNING", "bright_yellow"),
}


@dataclass(frozen=True)
class CycleTimingAssessment:
    """Hasil evaluasi kesesuaian waktu akumulasi koin terhadap jendela DCL & WCL AQCW."""

    symbol: str
    level: TimingLevel
    is_double_confluence: bool
    using_btc_proxy: bool
    headline: str
    detail: str
    next_ideal_hint: str
    days_to_window: Optional[int]
    dcl_phase: str
    wcl_phase: str
    dcl_window_str: str
    wcl_window_str: str
    days_to_window_end: Optional[int] = None
    extra_notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RadarRow:
    """Satu baris hasil pemindaian Multi-Coin Timing Radar."""

    symbol: str
    source_exchange: Optional[str]
    assessment: Optional[CycleTimingAssessment]
    error: Optional[str] = None


def _format_window_span(cw: Optional[CycleWindowFacts]) -> str:
    """Memformat rentang tanggal jendela primer (10th-90th) atau 'N/A'."""
    if cw is None or not cw.available or not cw.primary_start_date or not cw.primary_end_date:
        return "N/A"
    return f"{cw.primary_start_date} s/d {cw.primary_end_date}"


def _format_wcl_schedule(wcl: Optional[CycleWindowFacts]) -> str:
    """Meringkas jadwal jendela WCL untuk disematkan pada saran tindak lanjut."""
    if wcl is None or not wcl.available:
        return "WCL: N/A"
    if wcl.phase == "IN-WINDOW":
        rem = wcl.days_to_primary_end if wcl.days_to_primary_end is not None else 0
        return f"WCL IN-WINDOW ({wcl.primary_start_date} s/d {wcl.primary_end_date}, sisa {rem}h)"
    if wcl.phase == "PRE-WINDOW":
        if wcl.days_to_primary_start is not None:
            return f"WCL buka {wcl.primary_start_date} (~{wcl.days_to_primary_start} hari lagi)"
        return f"WCL buka {wcl.primary_start_date}"
    return f"WCL OVERDUE (batas 90th: {wcl.primary_end_date})"


def _evaluate_available_timing(
    symbol: str,
    timing: CycleTimingFacts,
    *,
    using_btc_proxy: bool = False,
    proxy_note: Optional[str] = None,
) -> CycleTimingAssessment:
    """Mengevaluasi objek CycleTimingFacts dengan DCL tersedia menjadi saran 3-level."""
    dcl = timing.dcl
    wcl = timing.wcl
    dcl_win = _format_window_span(dcl)
    wcl_win = _format_window_span(wcl)
    dcl_phase = dcl.phase or "N/A"
    wcl_phase = wcl.phase if wcl.available and wcl.phase else "N/A"
    wcl_summary = _format_wcl_schedule(wcl)
    extra: List[str] = []
    if proxy_note:
        extra.append(proxy_note)

    days_to_window_end: Optional[int] = dcl.days_to_primary_end

    if timing.is_double_confluence:
        level: TimingLevel = "INFO" if using_btc_proxy else "IDEAL"
        days_to_window: Optional[int] = 0
        rem_dcl = dcl.days_to_primary_end if dcl.days_to_primary_end is not None else 0
        rem_wcl = wcl.days_to_primary_end if wcl.days_to_primary_end is not None else 0
        headline = f"{symbol}: Double Confluence DCL + WCL (IN-WINDOW bersamaan)"
        detail = (
            f"DCL ({dcl_win}) dan WCL ({wcl_win}) sama-sama berada di jendela pemantauan aktif. "
            "Prinsip keras AQCW: 'time alone does not create a low' — konfirmasikan diskon harga "
            "pada Q-VWAP, POC 90H, atau 200W SMA sebelum menaikkan porsi Market Buy."
        )
        next_ideal_hint = (
            f"Jendela aktif DCL sisa ~{rem_dcl} hari (s/d {dcl.primary_end_date}); "
            f"WCL sisa ~{rem_wcl} hari (s/d {wcl.primary_end_date})."
        )
    elif dcl_phase == "IN-WINDOW":
        level = "INFO" if using_btc_proxy else "IDEAL"
        days_to_window = 0
        rem_dcl = dcl.days_to_primary_end if dcl.days_to_primary_end is not None else 0
        headline = f"{symbol}: Jendela DCL Aktif (IN-WINDOW)"
        detail = (
            f"Umur siklus DCL ({dcl.current_age} hari) berada dalam pita primer 10th-90th ({dcl_win}). "
            "Cocok untuk staging Smart DCA bertahap, tetap wajib tunduk pada bukti valuasi harga "
            "('time alone does not create a low')."
        )
        next_ideal_hint = f"Batas atas 90th DCL s/d {dcl.primary_end_date} (sisa ~{rem_dcl} hari) | {wcl_summary}."
    elif dcl_phase == "OVERDUE" and wcl_phase == "IN-WINDOW":
        level = "INFO" if using_btc_proxy else "IDEAL"
        days_to_window = 0
        days_to_window_end = wcl.days_to_primary_end
        rem_wcl = wcl.days_to_primary_end if wcl.days_to_primary_end is not None else 0
        headline = f"{symbol}: DCL Memanjang di Dalam Jendela WCL Aktif"
        detail = (
            f"DCL telah melewati batas 90th ({dcl.primary_end_date}), namun WCL sedang IN-WINDOW ({wcl_win}). "
            "Tetap tunggu konfirmasi pemulihan atau diskon harga sebelum agresif."
        )
        next_ideal_hint = f"Jendela WCL aktif s/d {wcl.primary_end_date} (sisa ~{rem_wcl} hari)."
    elif dcl_phase == "OVERDUE":
        level = "INFO"
        days_to_window = 0
        overdue_days = abs(dcl.days_to_primary_end) if dcl.days_to_primary_end is not None else 0
        headline = f"{symbol}: DCL OVERDUE (+{overdue_days} hari lewat batas 90th)"
        detail = (
            f"Siklus DCL sudah melewati batas atas 90th ({dcl.primary_end_date}) tanpa konfirmasi low baru. "
            "Waspadai pergeseran rezim atau structural break; jaga jaring limit order defensif."
        )
        next_ideal_hint = f"Pantau konfirmasi DCL baru berbasis candle [CLOSED] | {wcl_summary}."
    elif (
        dcl_phase == "PRE-WINDOW"
        and dcl.days_to_primary_start is not None
        and dcl.days_to_primary_start <= AQCW_APPROACHING_DAYS_THRESHOLD
    ):
        level = "INFO"
        days_to_window = dcl.days_to_primary_start
        headline = f"{symbol}: Mendekati Jendela DCL (~{days_to_window} hari lagi)"
        detail = (
            f"Jendela primer DCL (10th-90th) segera terbuka pada {dcl_win}. "
            "Siapkan budget dan siagakan jaring Limit Order bawah di area support valuasi."
        )
        next_ideal_hint = f"Jendela DCL dibuka {dcl.primary_start_date} (~{days_to_window} hari lagi) | {wcl_summary}."
    else:
        level = "WARN"
        days_to_window = dcl.days_to_primary_start
        days_label = f"~{days_to_window} hari" if days_to_window is not None else "belum terjadwal"
        headline = f"{symbol}: PRE-WINDOW Jauh ({days_label} menuju DCL)"
        detail = (
            f"Siklus DCL baru berumur {dcl.current_age} hari; terlalu dini untuk mengejar Market Buy agresif "
            "kecuali harga sudah menyentuh diskon ekstrem (mis. Q-VWAP -2σ atau 200W SMA)."
        )
        hint_countdown = f" (~{days_to_window} hari lagi)" if days_to_window is not None else ""
        next_ideal_hint = f"Jendela DCL dibuka {dcl.primary_start_date} s/d {dcl.primary_end_date}{hint_countdown} | {wcl_summary}."

    if using_btc_proxy:
        headline = f"{symbol} (Proksi BTC Macro): {headline.split(': ', 1)[1]}"

    return CycleTimingAssessment(
        symbol=symbol,
        level=level,
        is_double_confluence=timing.is_double_confluence,
        using_btc_proxy=using_btc_proxy,
        headline=headline,
        detail=detail,
        next_ideal_hint=next_ideal_hint,
        days_to_window=days_to_window,
        dcl_phase=dcl_phase,
        wcl_phase=wcl_phase,
        dcl_window_str=dcl_win,
        wcl_window_str=wcl_win,
        days_to_window_end=days_to_window_end,
        extra_notes=tuple(extra),
    )


def evaluate_cycle_timing(
    symbol: str,
    cycle_timing: Optional[CycleTimingFacts],
    btc_macro_cycle_timing: Optional[CycleTimingFacts] = None,
) -> CycleTimingAssessment:
    """Menghasilkan saran timing menabung (IDEAL / INFO / WARN) dari hasil kalibrasi AQCW."""
    clean_sym = symbol.upper()
    if cycle_timing is not None and cycle_timing.dcl.available:
        return _evaluate_available_timing(clean_sym, cycle_timing)

    completed = cycle_timing.dcl.completed_cycles if cycle_timing is not None else 0
    if btc_macro_cycle_timing is not None and btc_macro_cycle_timing.dcl.available:
        proxy_note = f"Acuan: BTC Macro Benchmark (riwayat koin baru {completed}/8 siklus DCL)"
        return _evaluate_available_timing(
            clean_sym,
            btc_macro_cycle_timing,
            using_btc_proxy=True,
            proxy_note=proxy_note,
        )

    reason = (
        cycle_timing.dcl.unavailable_reason
        if cycle_timing is not None and cycle_timing.dcl.unavailable_reason
        else "Data siklus historis belum mencukupi"
    )
    return CycleTimingAssessment(
        symbol=clean_sym,
        level="INFO",
        is_double_confluence=False,
        using_btc_proxy=False,
        headline=f"{clean_sym}: Jadwal Siklus AQCW Belum Tersedia (N/A)",
        detail=f"Kalibrasi siklus aset maupun proksi BTC tidak mencukupi ({reason}).",
        next_ideal_hint="Gunakan jangkar valuasi harga (Q-VWAP, POC 90H, dan ATR-14) sebagai acuan entri.",
        days_to_window=None,
        dcl_phase="N/A",
        wcl_phase="N/A",
        dcl_window_str="N/A",
        wcl_window_str="N/A",
    )


def assess_market_context(display_symbol: str, context: MarketContext) -> CycleTimingAssessment:
    """Mengevaluasi timing AQCW langsung dari MarketContext melalui enkapsulasi RawFactsAnalyzer."""
    cycle_timing, btc_macro = RawFactsAnalyzer.extract_cycle_timing_from_context(context)
    return evaluate_cycle_timing(display_symbol, cycle_timing, btc_macro_cycle_timing=btc_macro)


def resolve_watchlist(raw_timing: Optional[str] = None) -> List[str]:
    """Menentukan daftar simbol koin tabungan dari argumen CLI atau SPOT_PROMPT_WATCHLIST di .env."""
    load_dotenv()

    source = raw_timing.strip() if raw_timing is not None else ""
    if not source:
        source = os.environ.get(ENV_WATCHLIST, "").strip()

    if not source:
        return list(DEFAULT_WATCHLIST)

    tokens = [tok.strip().upper() for tok in re.split(r"[,\s]+", source) if tok.strip()]
    unique_tokens: List[str] = []
    seen = set()
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            unique_tokens.append(tok)
    return unique_tokens or list(DEFAULT_WATCHLIST)


def _radar_sort_key(row: RadarRow) -> Tuple[int, int, str]:
    """Kunci pengurutan prioritas Radar: Double Confluence > IDEAL > INFO > WARN > N/A > Error."""
    if row.error or row.assessment is None:
        return (5, 999999, row.symbol)
    a = row.assessment
    if a.level == "IDEAL" and a.is_double_confluence:
        rank = 0
    elif a.level == "IDEAL":
        rank = 1
    elif a.level == "INFO" and (a.dcl_phase != "N/A" or a.using_btc_proxy):
        rank = 2
    elif a.level == "WARN":
        rank = 3
    else:
        rank = 4
    days_sort = a.days_to_window if a.days_to_window is not None else 999999
    return (rank, days_sort, row.symbol)


def scan_timing_radar(
    symbols: Sequence[str],
    data_client: Optional[MarketDataClient] = None,
    proxy: Optional[str] = None,
    on_fallback: Optional[Callable[[str, str, Optional[Any]], None]] = None,
) -> List[RadarRow]:
    """Memindai banyak koin sekaligus dengan 1x shared fetch BTCUSDT dan mengurutkan prioritas."""
    client = data_client or MarketDataClient(proxy=proxy, on_fallback=on_fallback)
    normalized_pairs: List[Tuple[str, Optional[str], bool, Optional[str]]] = []
    seen_globals = set()

    for raw_sym in symbols:
        try:
            global_sym, base, _ = resolve_pair_and_currency(raw_sym)
            canon = global_sym.upper()
            if canon in seen_globals:
                continue
            seen_globals.add(canon)
            normalized_pairs.append((base, global_sym, is_btc_symbol(global_sym), None))
        except Exception as exc:
            label = (raw_sym or "").strip().upper() or "<KOSONG>"
            normalized_pairs.append((label, None, False, str(exc)))

    # Tarik BTCUSDT maksimal 1 kali untuk dipakai oleh BTC sendiri dan proksi makro altcoin
    btc_exchange: Optional[str] = None
    btc_timing: Optional[CycleTimingFacts] = None
    btc_fetch_error: Optional[str] = None

    try:
        btc_daily, btc_weekly, btc_exchange = client.fetch_market_klines(
            "BTCUSDT",
            daily_limit=1000,
            weekly_limit=500,
            notify_fallback=False,
        )
        btc_timing = RawFactsAnalyzer.extract_cycle_timing_from_raw(btc_daily, btc_weekly)
    except Exception as exc:
        btc_fetch_error = str(exc)

    rows: List[RadarRow] = []
    for display_base, global_sym, is_btc, parse_err in normalized_pairs:
        if parse_err is not None or global_sym is None:
            rows.append(
                RadarRow(
                    symbol=display_base,
                    source_exchange=None,
                    assessment=None,
                    error=parse_err or "Simbol tidak valid",
                )
            )
            continue

        if is_btc:
            if btc_timing is None:
                rows.append(
                    RadarRow(
                        symbol=display_base,
                        source_exchange=None,
                        assessment=None,
                        error=btc_fetch_error or "Gagal mengambil data BTCUSDT",
                    )
                )
            else:
                rows.append(
                    RadarRow(
                        symbol=display_base,
                        source_exchange=btc_exchange,
                        assessment=evaluate_cycle_timing(display_base, btc_timing),
                    )
                )
            continue

        try:
            df_d, df_w, exch = client.fetch_market_klines(
                global_sym,
                daily_limit=1000,
                weekly_limit=500,
            )
            timing = RawFactsAnalyzer.extract_cycle_timing_from_raw(df_d, df_w)
            assessment = evaluate_cycle_timing(
                display_base,
                timing,
                btc_macro_cycle_timing=btc_timing,
            )
            rows.append(
                RadarRow(
                    symbol=display_base,
                    source_exchange=exch,
                    assessment=assessment,
                )
            )
        except Exception as exc:
            rows.append(
                RadarRow(
                    symbol=display_base,
                    source_exchange=None,
                    assessment=None,
                    error=str(exc),
                )
            )

    rows.sort(key=_radar_sort_key)
    return rows


def format_cycle_assessment_lines(assessment: CycleTimingAssessment) -> List[Tuple[str, str, bool]]:
    """Menghasilkan baris berformat (teks, warna, bold) untuk kotak AQCW Advisor di CLI/Wizard."""
    badge, color = _LEVEL_STYLES.get(assessment.level, ("INFO", "cyan"))
    lines: List[Tuple[str, str, bool]] = [
        (f"  [{badge} AQCW] {assessment.headline}", color, True),
        (f"    {assessment.detail}", "white", False),
        (f"    -> {assessment.next_ideal_hint}", "cyan", False),
    ]
    for note in assessment.extra_notes:
        lines.append((f"    * {note}", "yellow", False))
    return lines


def format_cycle_cli_summary(assessment: CycleTimingAssessment) -> str:
    """Memformat ringkasan AQCW non-blocking dalam teks polos untuk stderr saat --stdout aktif."""
    badge, _ = _LEVEL_STYLES.get(assessment.level, ("INFO", "cyan"))
    parts = [
        f"[{badge} AQCW] {assessment.headline}",
        assessment.detail,
        f"-> {assessment.next_ideal_hint}",
    ]
    parts.extend(f"* {note}" for note in assessment.extra_notes)
    return " | ".join(parts)


def _build_radar_hint(a: CycleTimingAssessment) -> str:
    """Menyusun teks ringkas kolom Saran / Countdown pada tabel Radar."""
    if a.dcl_phase == "IN-WINDOW":
        if a.days_to_window_end is not None:
            hint = f"Aktif (sisa ~{a.days_to_window_end}h) — konfirmasi harga"
        else:
            hint = "Jendela aktif — konfirmasi diskon harga"
    elif a.dcl_phase == "OVERDUE" and a.wcl_phase == "IN-WINDOW":
        if a.days_to_window_end is not None:
            hint = f"DCL overdue, WCL aktif (sisa ~{a.days_to_window_end}h)"
        else:
            hint = "DCL overdue, WCL aktif — konfirmasi harga"
    elif a.dcl_phase == "OVERDUE":
        hint = "Lewat batas 90th — pantau candle [CLOSED]"
    elif a.days_to_window is not None:
        hint = f"Tunggu ~{a.days_to_window} hari lagi"
    elif a.dcl_phase == "PRE-WINDOW":
        hint = "PRE-WINDOW (tunggu jendela buka)"
    else:
        hint = "Riwayat < 8 siklus"

    if a.using_btc_proxy:
        hint = f"{hint} (proksi BTC)"
    return hint


def format_radar_table(rows: Sequence[RadarRow]) -> str:
    """Memformat hasil Multi-Coin Timing Radar menjadi tabel ASCII rapi."""
    headers = ("Koin", "Status", "DCL", "WCL", "Jendela DCL (10th-90th)", "Saran / Countdown")
    table_data: List[Tuple[str, str, str, str, str, str]] = []

    for row in rows:
        if row.error or row.assessment is None:
            err_msg = (row.error or "Gagal ambil data").splitlines()[0][:45]
            table_data.append((row.symbol, "ERROR", "-", "-", "-", err_msg))
            continue

        a = row.assessment
        badge = _LEVEL_STYLES.get(a.level, ("INFO", "cyan"))[0]
        if a.is_double_confluence and a.level == "IDEAL":
            status_str = "IDEAL (2x)"
        elif a.using_btc_proxy:
            status_str = f"{badge} (BTC)"
        else:
            status_str = badge

        table_data.append(
            (
                a.symbol,
                status_str,
                a.dcl_phase,
                a.wcl_phase,
                a.dcl_window_str,
                _build_radar_hint(a),
            )
        )

    widths = [len(h) for h in headers]
    for r in table_data:
        for idx, col in enumerate(r):
            widths[idx] = max(widths[idx], len(col))

    def _fmt_row(cols: Tuple[str, ...]) -> str:
        return " | ".join(col.ljust(widths[idx]) for idx, col in enumerate(cols))

    sep = "-+-".join("-" * w for w in widths)
    out = [_fmt_row(headers), sep]
    out.extend(_fmt_row(r) for r in table_data)
    return "\n".join(out)
