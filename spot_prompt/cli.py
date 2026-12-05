"""Antarmuka baris perintah (CLI) spot-prompt menggunakan Click."""

import sys
from typing import Any, Callable, List, Optional, Tuple

from spot_prompt.config import (
    DEFAULT_CURRENCY,
    DEFAULT_MODE,
    RISK_MODES,
    SUPPORTED_CURRENCIES,
)
from spot_prompt.models import ExecutionConfig
from spot_prompt.normalizer import (
    resolve_pair_and_currency,
    sanitize_budget_input,
)

# Pasangan (nama_modul_import, nama_paket_pip) untuk dependensi runtime inti CLI.
_REQUIRED_RUNTIME_PACKAGES: Tuple[Tuple[str, str], ...] = (
    ("click", "click"),
    ("requests", "requests"),
    ("pandas", "pandas"),
    ("numpy", "numpy"),
    ("jinja2", "jinja2"),
    ("pyperclip", "pyperclip"),
    ("dotenv", "python-dotenv"),
)

_STARTUP_IMPORT_ERROR: Optional[str] = None
try:
    import click
    from spot_prompt.cycle_advisor import (
        CycleTimingAssessment,
        assess_market_context,
        evaluate_cycle_timing,
        format_cycle_assessment_lines,
        format_cycle_cli_summary,
        format_radar_table,
        resolve_watchlist,
        scan_timing_radar,
    )
    from spot_prompt.data_client import (
        FALLBACK_REASON_BLOCKED,
        FALLBACK_REASON_SHORT_CIRCUIT,
        DataFetchError,
        MarketContext,
        ProviderConnectionError,
    )
    from spot_prompt.pipeline import PipelineOptions, PromptPipeline
except ImportError as exc:
    click = None  # type: ignore[assignment]
    CycleTimingAssessment = None  # type: ignore[assignment,misc]
    assess_market_context = None  # type: ignore[assignment]
    evaluate_cycle_timing = None  # type: ignore[assignment]
    format_cycle_assessment_lines = None  # type: ignore[assignment]
    format_cycle_cli_summary = None  # type: ignore[assignment]
    format_radar_table = None  # type: ignore[assignment]
    resolve_watchlist = None  # type: ignore[assignment]
    scan_timing_radar = None  # type: ignore[assignment]
    MarketContext = None  # type: ignore[assignment,misc]
    PromptPipeline = None  # type: ignore[assignment,misc]
    PipelineOptions = None  # type: ignore[assignment,misc]
    DataFetchError = Exception  # type: ignore[assignment,misc]
    ProviderConnectionError = Exception  # type: ignore[assignment,misc]
    FALLBACK_REASON_BLOCKED = "blocked"
    FALLBACK_REASON_SHORT_CIRCUIT = "short_circuit"
    _STARTUP_IMPORT_ERROR = exc.name or str(exc)


def _format_missing_dependency_message(missing_packages: List[str]) -> str:
    """Menyusun pesan galat instalasi yang ramah tanpa traceback mentah."""
    package_list = ", ".join(missing_packages)
    return (
        f"\n❌ Dependensi runtime spot-prompt belum terpasang: {package_list}\n\n"
        "Pastikan Anda menggunakan Python >= 3.10 dan virtual environment sudah aktif,\n"
        "lalu jalankan salah satu perintah berikut:\n"
        "  1. Instalasi paket CLI penuh (mengaktifkan perintah 'spot-prompt'):\n"
        "     pip install -e .\n"
        "  2. Instalasi dependensi pustaka saja (jalankan lewat 'python -m spot_prompt'):\n"
        "     pip install -r requirements.txt\n\n"
        "Catatan: spot-prompt adalah utilitas Zero-Auth single-paste tanpa SDK atau API Key LLM.\n"
    )


def _collect_missing_dependencies_on_error() -> List[str]:
    """Mengidentifikasi paket dependensi yang hilang khusus saat jalur error startup dipicu."""
    missing: List[str] = []
    for module_name, package_name in _REQUIRED_RUNTIME_PACKAGES:
        try:
            __import__(module_name)
        except ImportError:
            missing.append(package_name)
    if not missing and _STARTUP_IMPORT_ERROR:
        missing.append(_STARTUP_IMPORT_ERROR)
    return missing


def _exit_missing_dependency() -> None:
    """Menghentikan eksekusi CLI pada jalur gagal import startup dengan pesan instalasi ramah."""
    missing = _collect_missing_dependencies_on_error()
    message = _format_missing_dependency_message(missing)
    if click is not None and "click" not in missing:
        click.echo(message, err=True)
    else:
        print(message, file=sys.stderr)
    sys.exit(1)


def make_fallback_logger(symbol_name: str) -> Callable[[str, str, Optional[Any]], None]:
    """Membuat callback logger fallback yang menampilkan pesan transisi sesuai alasan kegagalan."""
    def on_fallback_provider(prev: str, next_prov: str, reason: Optional[Any] = None) -> None:
        if click is None:
            return
        if "Indodax" in prev or "CoinGecko" in next_prov:
            click.echo(
                f"  ⚠️  {click.style(f'Koneksi ke {prev} gagal.', fg='yellow')} "
                f"Mengalihkan penarikan kurs ke {click.style(next_prov, fg='yellow', bold=True)}..."
            )
        elif reason in ("short_circuit", FALLBACK_REASON_SHORT_CIRCUIT):
            click.echo(
                f"  ⚡ {click.style(f'Penyedia {prev} dilewati (domain short-circuit).', fg='yellow')} "
                f"Mengalihkan ke {click.style(next_prov, fg='yellow', bold=True)}..."
            )
        elif reason in ("blocked", FALLBACK_REASON_BLOCKED) or isinstance(reason, ProviderConnectionError):
            click.echo(
                f"  ⚠️  {click.style(f'Akses ke {prev} diblokir atau gagal koneksi.', fg='yellow')} "
                f"Mengalihkan ke {click.style(next_prov, fg='yellow', bold=True)}..."
            )
        else:
            click.echo(
                f"  ℹ️  Simbol '{symbol_name}' tidak ditemukan di {prev}. "
                f"Mengalihkan ke {click.style(next_prov, fg='yellow')}..."
            )

    return on_fallback_provider


def _print_cycle_assessment(assessment: "CycleTimingAssessment", *, as_stderr: bool = False) -> None:
    """Mencetak ringkasan saran timing AQCW ke terminal atau stderr (saat --stdout aktif)."""
    if click is None:
        return
    if as_stderr:
        click.echo(format_cycle_cli_summary(assessment), err=True)
        return
    click.echo("")
    for line_text, fg_color, is_bold in format_cycle_assessment_lines(assessment):
        click.echo(click.style(line_text, fg=fg_color, bold=is_bold))
    click.echo("")


def _run_radar_mode(raw_timing: Optional[str], proxy: Optional[str]) -> None:
    """Menjalankan Multi-Coin Timing Radar dan mencetak tabel jadwal prioritas menabung."""
    symbols = resolve_watchlist(raw_timing)
    click.echo(
        f"\n📡 Memindai AQCW Cycle-Low Timing Radar untuk: {click.style(', '.join(symbols), bold=True, fg='cyan')}"
    )
    click.echo("  ⏳ Mengambil data OHLC tertutup & mengkalibrasi kuantil DCL/WCL...\n")
    rows = scan_timing_radar(symbols, proxy=proxy)
    click.echo(format_radar_table(rows))
    click.echo("\n💡 Catatan: Peringkat teratas (IDEAL) adalah prioritas pantau; tetap konfirmasi diskon harga (time alone does not create a low).\n")


def run_interactive_prompts(
    pipeline: Optional["PromptPipeline"] = None,
    proxy: Optional[str] = None,
) -> Tuple[Optional[ExecutionConfig], Optional["MarketContext"]]:
    """Menjalankan wizard interaktif jika CLI dijalankan tanpa argumen."""
    click.echo("\n🎯 === Spot DCA Prompt Generator (Interactive Mode) ===\n")

    raw_symbol = click.prompt(
        "Masukkan simbol koin (contoh: SOL, BTC, BTCIDR, ETH, SUI — atau ketik 'radar' untuk cek jadwal multi-koin)",
        type=str,
    ).strip()

    if raw_symbol.lower() == "radar":
        default_list = ",".join(resolve_watchlist())
        radar_input = click.prompt(
            "Masukkan daftar koin radar (pisah koma)",
            default=default_list,
            show_default=True,
        )
        _run_radar_mode(radar_input, proxy=proxy)
        return None, None

    _, base_sym, auto_curr = resolve_pair_and_currency(raw_symbol)

    preloaded_context: Optional["MarketContext"] = None
    if pipeline is not None:
        click.echo(f"  ⏳ Memeriksa jadwal siklus AQCW (DCL & WCL) untuk {click.style(base_sym, bold=True, fg='cyan')}...")
        prefetched = pipeline.prefetch_context(
            raw_symbol,
            options=PipelineOptions(
                proxy=proxy,
                on_fallback=make_fallback_logger(raw_symbol),
            ),
        )
        if MarketContext is not None and isinstance(prefetched, MarketContext):
            preloaded_context = prefetched
            assessment = assess_market_context(base_sym, prefetched)
            _print_cycle_assessment(assessment, as_stderr=False)

    currency = click.prompt(
        "Pilih mata uang budget",
        type=click.Choice(SUPPORTED_CURRENCIES, case_sensitive=False),
        default=auto_curr,
        show_default=True,
    ).upper()

    budget_prompt_text = (
        f"Masukkan budget akumulasi periode ini dalam {currency} (contoh: {'1.500.000' if currency == 'IDR' else '300'}, tekan Enter untuk lewati)"
    )
    budget_input = click.prompt(
        budget_prompt_text,
        default="",
        show_default=False,
    )
    budget: Optional[float] = None
    if budget_input.strip():
        budget = sanitize_budget_input(budget_input)
        if budget is None:
            click.echo("⚠️  Format budget tidak valid, melanjutkan tanpa nominal angka spesifik.")

    mode = click.prompt(
        "Pilih profil risiko DCA",
        type=click.Choice(RISK_MODES, case_sensitive=False),
        default=DEFAULT_MODE,
        show_default=True,
    )

    return (
        ExecutionConfig(
            symbol=raw_symbol,
            budget=budget,
            currency=currency,
            mode=mode.lower(),
        ),
        preloaded_context,
    )


def _execute_cli(
    symbol: Optional[str],
    budget: Optional[str],
    currency: str,
    fx_rate: Optional[float],
    mode: str,
    proxy: Optional[str],
    output_dir: str,
    stdout: bool,
    no_clipboard: bool,
    timing: Optional[str] = None,
    radar: bool = False,
) -> None:
    """Menjalankan alur eksekusi CLI utama menggunakan PromptPipeline atau Timing Radar."""
    try:
        if radar or timing is not None:
            _run_radar_mode(timing, proxy=proxy)
            return

        pipeline = PromptPipeline()
        preloaded_context: Optional["MarketContext"] = None

        if symbol is None:
            config, preloaded_context = run_interactive_prompts(pipeline=pipeline, proxy=proxy)
            if config is None:
                return
            if fx_rate is not None:
                config.fx_rate = fx_rate
        else:
            parsed_budget = sanitize_budget_input(budget) if budget is not None else None
            config = ExecutionConfig(
                symbol=symbol,
                budget=parsed_budget,
                currency=currency.upper(),
                mode=mode.lower(),
                fx_rate=fx_rate,
            )

        advisor_already_shown = preloaded_context is not None

        click.echo(f"\n🚀 Memproses analisis Spot DCA untuk: {click.style(config.symbol, bold=True, fg='cyan')}")
        click.echo("  ⏳ Mengambil data pasar dan mengalkulasi fakta teknikal...")

        options = PipelineOptions(
            proxy=proxy,
            output_dir=output_dir,
            save_to_disk=True,
            copy_clipboard=not no_clipboard,
            on_fallback=make_fallback_logger(config.symbol),
            preloaded_context=preloaded_context,
        )

        result = pipeline.execute(config, options=options)

        click.echo(f"  ✅ Data klines diperoleh dari {click.style(result.source_exchange, fg='green', bold=True)}.")
        if result.facts and result.facts.currency == "IDR" and result.facts.fx_rate:
            rate_int = int(round(result.facts.fx_rate))
            click.echo(f"  💵 Kurs acuan USDT/IDR: {click.style(f'Rp {rate_int:,}'.replace(',', '.'), fg='green', bold=True)}")

        if result.facts and result.facts.cycle_timing is not None and (not advisor_already_shown or stdout):
            assessment = evaluate_cycle_timing(
                result.symbol,
                result.facts.cycle_timing,
                btc_macro_cycle_timing=result.facts.btc_macro_cycle_timing,
            )
            _print_cycle_assessment(assessment, as_stderr=stdout)

        if result.saved_filepath:
            click.echo(f"  ✅ Prompt berhasil disimpan ke: {click.style(result.saved_filepath, fg='green')}")

        if not no_clipboard:
            if result.copied_to_clipboard:
                click.echo("  📋 " + click.style("Prompt telah disalin ke clipboard! Siap di-paste ke LLM.", fg='green', bold=True))
            else:
                click.echo("  ℹ️  Tidak dapat menyalin ke clipboard (lingkungan headless atau tool clipboard tidak terdeteksi).")

        if stdout:
            click.echo("\n" + "=" * 80)
            click.echo(result.rendered_prompt)
            click.echo("=" * 80 + "\n")

        click.echo("\n✨ Selesai! Kamu tinggal menempelkan prompt tersebut ke ChatGPT, Claude, Gemini, atau DeepSeek.\n")

    except DataFetchError as dfe:
        click.echo(f"\n❌ {click.style('Kesalahan Pengambilan Data:', fg='red', bold=True)} {dfe}", err=True)
        sys.exit(1)
    except Exception as exc:
        click.echo(f"\n❌ {click.style('Terjadi Kesalahan:', fg='red', bold=True)} {exc}", err=True)
        sys.exit(1)


if _STARTUP_IMPORT_ERROR is not None or click is None:
    def main(*args: Any, **kwargs: Any) -> None:
        """Titik masuk pengganti saat dependensi runtime gagal diimpor."""
        _exit_missing_dependency()
else:
    @click.command(context_settings=dict(help_option_names=["-h", "--help"]))
    @click.option(
        "-s", "--symbol",
        type=str,
        default=None,
        help="Simbol koin (misal: SOL, BTC, BTCIDR, SOL/IDR, SOLUSDT).",
    )
    @click.option(
        "-b", "--budget",
        type=str,
        default=None,
        help="Nominal budget DCA periode ini (misal: 300, 1500000, atau 1.500.000).",
    )
    @click.option(
        "-c", "--currency",
        type=click.Choice(SUPPORTED_CURRENCIES, case_sensitive=False),
        default=DEFAULT_CURRENCY,
        help="Mata uang budget (default: USDT). Pilihan: USDT, IDR.",
    )
    @click.option(
        "-r", "--fx-rate",
        type=float,
        default=None,
        help="Nilai tukar manual USDT/IDR (misal: 16200.0) untuk override kurs live.",
    )
    @click.option(
        "-m", "--mode",
        type=click.Choice(RISK_MODES, case_sensitive=False),
        default=DEFAULT_MODE,
        help="Profil risiko akumulasi (conservative / moderate / aggressive).",
    )
    @click.option(
        "-p", "--proxy",
        type=str,
        default=None,
        help="URL proxy HTTP/HTTPS/SOCKS5 (misal: http://127.0.0.1:7890).",
    )
    @click.option(
        "-o", "--output-dir",
        type=click.Path(),
        default="./output",
        help="Direktori tujuan penyimpanan berkas prompt .md (default: ./output).",
    )
    @click.option(
        "--stdout",
        is_flag=True,
        default=False,
        help="Cetak seluruh isi teks prompt langsung ke terminal (ideal untuk Google Colab/headless).",
    )
    @click.option(
        "--no-clipboard",
        is_flag=True,
        default=False,
        help="Jangan menyalin prompt ke clipboard sistem secara otomatis (gunakan di Colab/headless).",
    )
    @click.option(
        "-t", "--timing",
        type=str,
        default=None,
        help="Cek jadwal timing siklus AQCW multi-koin (misal: BTC,ETH,SOL,SUI).",
    )
    @click.option(
        "--radar",
        is_flag=True,
        default=False,
        help="Shortcut memindai jadwal timing watchlist SPOT_PROMPT_WATCHLIST di .env (default: BTC,ETH,SOL).",
    )
    def main(
        symbol: Optional[str],
        budget: Optional[str],
        currency: str,
        fx_rate: Optional[float],
        mode: str,
        proxy: Optional[str],
        output_dir: str,
        stdout: bool,
        no_clipboard: bool,
        timing: Optional[str],
        radar: bool,
    ) -> None:
        """Spot DCA Prompt Generator (Zero-Auth single-paste) untuk LLM hilir.

        Mengambil data pasar publik gratis (Binance Spot, MEXC Spot, Binance Futures,
        Gate.io Spot, Alternative.me, serta kurs USDT/IDR Indodax/CoinGecko) tanpa
        API Key bursa maupun ketergantungan SDK/API Key LLM apa pun. Hasilnya berupa
        prompt siap tempel (single-paste) ke ChatGPT, Claude, Gemini, atau DeepSeek.

        Mendukung denominasi USDT dan Rupiah (IDR) via Hybrid IDR Valuation.
        Untuk lingkungan Google Colab/headless, jalankan dengan --no-clipboard --stdout.
        """
        _execute_cli(
            symbol=symbol,
            budget=budget,
            currency=currency,
            fx_rate=fx_rate,
            mode=mode,
            proxy=proxy,
            output_dir=output_dir,
            stdout=stdout,
            no_clipboard=no_clipboard,
            timing=timing,
            radar=radar,
        )


if __name__ == "__main__":
    main()
