"""Unit test untuk Click CLI (spot_prompt/cli.py)."""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock, patch
import pytest
from click.testing import CliRunner

from spot_prompt.cli import main
from spot_prompt.data_client import ProviderConnectionError
from spot_prompt.pipeline import PipelineOptions, PromptResult
from tests.helpers import make_blocked_binance_session


def test_cli_help():
    """CLI menampilkan pesan bantuan dengan opsi --proxy / -p."""
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "--proxy" in result.output
    assert "-p" in result.output


def test_cli_help_explains_zero_auth_single_paste_and_headless():
    """Pesan bantuan CLI menegaskan arsitektur Zero-Auth single-paste tanpa SDK/API Key LLM."""
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    lower_out = result.output.lower()
    assert "zero-auth" in lower_out
    assert "single-paste" in lower_out
    assert "api key" in lower_out
    assert "sdk" in lower_out
    assert "--no-clipboard" in result.output
    assert "--stdout" in result.output
    assert "colab" in lower_out or "headless" in lower_out


def test_cli_proxy_option_passed_to_pipeline():
    """CLI menerima opsi -p / --proxy dan meneruskannya ke PromptPipeline."""
    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.return_value = PromptResult(
            symbol="SOLUSDT",
            rendered_prompt="PROMPT CONTENT",
            saved_filepath="output/test.md",
            copied_to_clipboard=True,
            source_exchange="Binance Spot",
        )

        result = runner.invoke(main, ["-s", "SOL", "--proxy", "http://127.0.0.1:8888", "--no-clipboard"])
        assert result.exit_code == 0
        mock_instance.execute.assert_called_once()
        _, kwargs = mock_instance.execute.call_args
        options: PipelineOptions = kwargs["options"]
        assert options.proxy == "http://127.0.0.1:8888"
        assert options.copy_clipboard is False


def test_cli_short_proxy_option_passed():
    """CLI menerima opsi -p sebagai alias singkat dari --proxy."""
    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.return_value = PromptResult(
            symbol="SOLUSDT",
            rendered_prompt="PROMPT CONTENT",
            saved_filepath="output/test.md",
            copied_to_clipboard=True,
            source_exchange="Binance Spot",
        )

        result = runner.invoke(main, ["-s", "SOL", "-p", "socks5://127.0.0.1:1080", "--no-clipboard"])
        assert result.exit_code == 0
        mock_instance.execute.assert_called_once()
        _, kwargs = mock_instance.execute.call_args
        options: PipelineOptions = kwargs["options"]
        assert options.proxy == "socks5://127.0.0.1:1080"


def test_cli_terminal_log_blocked_warning_on_connection_error():
    """Terminal menampilkan peringatan akses diblokir/gagal koneksi jika fallback bursa
    disebabkan oleh ProviderConnectionError atau reason='blocked'."""
    runner = CliRunner()

    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance

        def fake_execute(config, options=None):
            if options and options.on_fallback:
                options.on_fallback("Binance Spot", "MEXC Spot", "blocked")
            return PromptResult(
                symbol=config.symbol,
                rendered_prompt="PROMPT CONTENT",
                saved_filepath="output/test.md",
                copied_to_clipboard=True,
                source_exchange="MEXC Spot",
            )

        mock_instance.execute.side_effect = fake_execute

        result = runner.invoke(main, ["-s", "SOL", "--no-clipboard"])
        assert result.exit_code == 0
        assert "diblokir" in result.output.lower() or "gagal koneksi" in result.output.lower()
        assert "Binance Spot" in result.output
        assert "MEXC Spot" in result.output


def test_cli_terminal_log_short_circuit():
    """Terminal mencatat bahwa domain dilewati (short-circuit) ketika fallback callback
    menerima reason='short_circuit'."""
    runner = CliRunner()

    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance

        def fake_execute(config, options=None):
            if options and options.on_fallback:
                options.on_fallback("Binance Futures", "Gate.io Spot", "short_circuit")
            return PromptResult(
                symbol=config.symbol,
                rendered_prompt="PROMPT CONTENT",
                saved_filepath="output/test.md",
                copied_to_clipboard=True,
                source_exchange="Gate.io Spot",
            )

        mock_instance.execute.side_effect = fake_execute

        result = runner.invoke(main, ["-s", "SOL", "--no-clipboard"])
        assert result.exit_code == 0
        assert "short-circuit" in result.output.lower() or "dilewati" in result.output.lower()
        assert "Domain Binance Futures" not in result.output
        assert "Penyedia Binance Futures" in result.output
        assert "Gate.io Spot" in result.output


def test_cli_terminal_log_not_found():
    """Terminal mencatat simbol tidak ditemukan ketika reason='not_found'."""
    runner = CliRunner()

    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance

        def fake_execute(config, options=None):
            if options and options.on_fallback:
                options.on_fallback("Binance Spot", "MEXC Spot", "not_found")
            return PromptResult(
                symbol=config.symbol,
                rendered_prompt="PROMPT CONTENT",
                saved_filepath="output/test.md",
                copied_to_clipboard=True,
                source_exchange="MEXC Spot",
            )

        mock_instance.execute.side_effect = fake_execute

        result = runner.invoke(main, ["-s", "FARTCOIN", "--no-clipboard"])
        assert result.exit_code == 0
        assert "tidak ditemukan" in result.output.lower()
        assert "Binance Spot" in result.output
        assert "MEXC Spot" in result.output


def test_cli_error_diagnosis_on_network_failure():
    """Terminal menampilkan diagnosis kegagalan jaringan saat DataFetchError."""
    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.side_effect = ProviderConnectionError(
            "Gagal terhubung ke seluruh bursa akibat kendala jaringan. Gunakan flag --proxy."
        )

        result = runner.invoke(main, ["-s", "SOL", "--no-clipboard"])
        assert result.exit_code == 1
        assert "Kesalahan Pengambilan Data:" in result.output
        assert "--proxy" in result.output


def test_cli_interactive_mode():
    """CLI dapat dijalankan secara interaktif dengan prompt wizard."""
    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.return_value = PromptResult(
            symbol="BTCUSDT",
            rendered_prompt="PROMPT BTC",
            saved_filepath="output/btc.md",
            copied_to_clipboard=True,
            source_exchange="Binance Spot",
        )

        # Input: Symbol, Currency (default Enter), Budget, Mode
        result = runner.invoke(main, input="BTC\nUSDT\n500\nmoderate\n")
        assert result.exit_code == 0
        assert "Memproses analisis Spot DCA untuk: BTC" in result.output


def test_cli_idr_options():
    """CLI mendukung simbol IDR, sanitasi budget ribuan, dan override fx-rate."""
    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.return_value = PromptResult(
            symbol="BTC/IDR",
            rendered_prompt="PROMPT BTC IDR",
            saved_filepath="output/btcidr.md",
            copied_to_clipboard=True,
            source_exchange="Binance Spot",
        )

        result = runner.invoke(main, ["-s", "BTCIDR", "-b", "1.500.000", "-r", "18050.0"])
        assert result.exit_code == 0
        assert "Memproses analisis Spot DCA untuk: BTCIDR" in result.output

        call_args = mock_instance.execute.call_args[0]
        config = call_args[0]
        assert config.symbol == "BTCIDR"
        assert config.budget == 1500000.0
        assert config.fx_rate == 18050.0


def test_cli_interactive_mode_idr():
    """Mode interaktif memungkinkan pemilihan mata uang IDR untuk koin reguler."""
    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.return_value = PromptResult(
            symbol="SOL/IDR",
            rendered_prompt="PROMPT SOL IDR",
            saved_filepath="output/solidr.md",
            copied_to_clipboard=True,
            source_exchange="Binance Spot",
        )

        # User memasukkan 'SOL', lalu memilih mata uang 'IDR'
        result = runner.invoke(main, input="SOL\nIDR\n2.000.000\naggressive\n")
        assert result.exit_code == 0
        assert "Memproses analisis Spot DCA untuk: SOL" in result.output

        call_args = mock_instance.execute.call_args[0]
        config = call_args[0]
        assert config.symbol == "SOL"
        assert config.currency == "IDR"
        assert config.budget == 2000000.0
        assert config.mode == "aggressive"


def test_cli_full_session_blocked_binance_clean_fallback_logs(tmp_path):
    """Sesi CLI penuh saat binance.com diblokir menampilkan satu peringatan blokir akurat
    tanpa log short-circuit berulang atau pesan not_found palsu saat menarik performa BTC."""
    mock_sess = make_blocked_binance_session(use_weekly_fixture=True)

    runner = CliRunner()
    with patch("spot_prompt.data_client.create_default_session", return_value=mock_sess):
        result = runner.invoke(
            main,
            ["-s", "HYPE", "-m", "aggressive", "-o", str(tmp_path), "--no-clipboard"],
        )

    assert result.exit_code == 0, result.output
    assert result.output.count("Akses ke Binance Spot diblokir atau gagal koneksi.") == 1
    assert "short-circuit" not in result.output.lower()
    assert "Domain Binance Spot" not in result.output
    assert "tidak ditemukan di MEXC Spot" not in result.output
    assert "Data klines diperoleh dari MEXC Spot." in result.output


@pytest.mark.parametrize(
    "entrypoint_target",
    [
        "spot_prompt",
        "spot_prompt.cli",
        "spot_prompt.cli:main",
    ],
)
@pytest.mark.parametrize(
    "missing_dep",
    ["click", "requests", "pandas", "numpy", "jinja2", "pyperclip"],
)
@pytest.mark.parametrize(
    "cli_args",
    [
        ["-s", "SOL", "--no-clipboard"],
        [],
    ],
)
def test_cli_entrypoint_handles_missing_dependency_at_startup_without_traceback(
    entrypoint_target, missing_dep, cli_args
):
    """Menjalankan titik masuk CLI saat startup tanpa dependensi mencetak pesan ramah tanpa traceback."""
    repo_root = str(Path(__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": repo_root}
    if entrypoint_target == "spot_prompt.cli:main":
        exec_stmt = "from spot_prompt.cli import main; main()"
    else:
        exec_stmt = f"runpy.run_module({entrypoint_target!r}, run_name='__main__')"

    script = (
        "import runpy, sys; "
        f"sys.modules[{missing_dep!r}] = None; "
        f"sys.argv = {['spot-prompt', *cli_args]!r}; "
        f"{exec_stmt}"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 1
    assert "Traceback" not in combined
    assert "ModuleNotFoundError" not in combined
    assert missing_dep in combined
    assert "pip install -e ." in combined
    assert "pip install -r requirements.txt" in combined
    assert "python -m spot_prompt" in combined
    assert "Python >= 3.10" in combined


def test_cli_timing_and_radar_flags(monkeypatch, tmp_path):
    """CLI mendukung flag -t/--timing dan --radar dengan watchlist .env tanpa memanggil pipeline."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPOT_PROMPT_WATCHLIST", "BTC,SOL")

    from spot_prompt.cycle_advisor import CycleTimingAssessment, RadarRow

    sample_rows = [
        RadarRow(
            symbol="BTC",
            source_exchange="Binance Spot",
            assessment=CycleTimingAssessment(
                symbol="BTC",
                level="IDEAL",
                is_double_confluence=True,
                using_btc_proxy=False,
                headline="BTC: Double Confluence DCL + WCL",
                detail="Detail BTC",
                next_ideal_hint="Sisa 5 hari",
                days_to_window=0,
                dcl_phase="IN-WINDOW",
                wcl_phase="IN-WINDOW",
                dcl_window_str="2026-12-01 s/d 2026-12-20",
                wcl_window_str="2026-11-30 s/d 2027-01-11",
            ),
        )
    ]

    runner = CliRunner()
    with patch("spot_prompt.cli.scan_timing_radar", return_value=sample_rows) as mock_scan:
        res_t = runner.invoke(main, ["-t", "BTC,ETH"])
        assert res_t.exit_code == 0
        mock_scan.assert_called_once_with(["BTC", "ETH"], proxy=None)
        assert "IDEAL (2x)" in res_t.output

    with patch("spot_prompt.cli.scan_timing_radar", return_value=sample_rows) as mock_scan_radar:
        res_r = runner.invoke(main, ["--radar"])
        assert res_r.exit_code == 0
        mock_scan_radar.assert_called_once_with(["BTC", "SOL"], proxy=None)
        assert "BTC" in res_r.output

    with patch("spot_prompt.cli.scan_timing_radar", return_value=sample_rows) as mock_scan_wiz:
        res_w = runner.invoke(main, input="radar\nBTC,SOL\n")
        assert res_w.exit_code == 0
        mock_scan_wiz.assert_called_once_with(["BTC", "SOL"], proxy=None)
        assert "IDEAL (2x)" in res_w.output


def test_cli_stdout_directs_advisor_to_stderr():
    """Saat --stdout aktif, kotak advisor dicetak ke stderr agar stdout tetap bersih berisi prompt."""
    from spot_prompt.models import CycleTimingFacts, CycleWindowFacts, IndicatorFacts, PriceRange30D

    runner = CliRunner()
    dcl = CycleWindowFacts(
        timeframe="DCL",
        unit="hari",
        available=True,
        completed_cycles=10,
        lookback_cycles_used=10,
        current_age=20,
        primary_start_date="2026-12-25",
        primary_end_date="2027-01-10",
        phase="PRE-WINDOW",
        days_to_primary_start=20,
        days_to_primary_end=36,
    )
    wcl = CycleWindowFacts(timeframe="WCL", unit="minggu", available=False, unavailable_reason="Baru 4 dari minimal 8 siklus selesai")
    facts = IndicatorFacts(
        symbol="SOLUSDT",
        current_price=150.0,
        price_range_30d=PriceRange30D(low=120.0, high=180.0, percentile=50.0),
        cycle_timing=CycleTimingFacts(dcl=dcl, wcl=wcl),
    )

    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.execute.return_value = PromptResult(
            symbol="SOLUSDT",
            rendered_prompt="MARKDOWN PROMPT BERSIH",
            saved_filepath=None,
            copied_to_clipboard=False,
            source_exchange="Binance Spot",
            facts=facts,
        )

        res = runner.invoke(main, ["-s", "SOL", "--no-clipboard", "--stdout"])
        assert res.exit_code == 0
        assert "MARKDOWN PROMPT BERSIH" in res.stdout
        assert "[SOFT WARNING AQCW]" not in res.stdout
        assert "[SOFT WARNING AQCW]" in res.stderr


def test_cli_wizard_shows_advisor_before_budget_and_reuses_context():
    """Wizard menampilkan advisor setelah input Simbol dan meneruskan preloaded_context ke execute()."""
    import pandas as pd
    from spot_prompt.data_client import MarketContext

    from spot_prompt.models import CycleTimingFacts, CycleWindowFacts, IndicatorFacts, PriceRange30D

    dates_d = pd.date_range("2023-01-01", periods=600, freq="1D", tz="UTC")
    df_d = pd.DataFrame(
        {
            "timestamp": (dates_d.astype("int64") // 10**6),
            "open": 100.0,
            "high": 105.0,
            "low": 95.0,
            "close": 100.0,
            "volume": 1000.0,
        }
    )
    dates_w = pd.date_range("2023-01-02", periods=90, freq="7D", tz="UTC")
    df_w = pd.DataFrame(
        {
            "timestamp": (dates_w.astype("int64") // 10**6),
            "open": 100.0,
            "high": 105.0,
            "low": 95.0,
            "close": 100.0,
            "volume": 5000.0,
        }
    )
    ctx = MarketContext(
        symbol="BTCUSDT",
        df_daily=df_d,
        df_weekly=df_w,
        source_exchange="Binance Spot",
        fear_greed_score=50,
        fear_greed_text="Neutral",
    )
    facts_with_cycle = IndicatorFacts(
        symbol="BTCUSDT",
        current_price=100.0,
        price_range_30d=PriceRange30D(low=95.0, high=105.0, percentile=50.0),
        cycle_timing=CycleTimingFacts(
            dcl=CycleWindowFacts(timeframe="DCL", unit="hari", available=False, unavailable_reason="Baru 0 dari minimal 8 siklus selesai"),
            wcl=CycleWindowFacts(timeframe="WCL", unit="minggu", available=False, unavailable_reason="Baru 0 dari minimal 8 siklus selesai"),
        ),
    )

    runner = CliRunner()
    with patch("spot_prompt.cli.PromptPipeline") as mock_pipeline_cls:
        mock_instance = MagicMock()
        mock_pipeline_cls.return_value = mock_instance
        mock_instance.prefetch_context.return_value = ctx
        mock_instance.execute.return_value = PromptResult(
            symbol="BTCUSDT",
            rendered_prompt="PROMPT BTC",
            saved_filepath="output/btc.md",
            copied_to_clipboard=False,
            source_exchange="Binance Spot",
            facts=facts_with_cycle,
        )

        res = runner.invoke(main, input="BTC\nUSDT\n500\nmoderate\n")
        assert res.exit_code == 0
        mock_instance.prefetch_context.assert_called_once()
        _, exec_kwargs = mock_instance.execute.call_args
        assert exec_kwargs["options"].preloaded_context is ctx
        # Pastikan kotak advisor tampil tepat 1 kali dan muncul sebelum prompt budget
        assert res.output.count("AQCW]") == 1
        advisor_pos = res.output.find("[INFO AQCW]")
        budget_pos = res.output.find("Pilih mata uang budget")
        assert advisor_pos != -1 and budget_pos != -1 and advisor_pos < budget_pos


def test_pipeline_ignores_mismatched_preloaded_context():
    """PromptPipeline.execute mengabaikan preloaded_context yang simbolnya tidak cocok dengan target."""
    import pandas as pd
    from spot_prompt.data_client import MarketContext, MarketDataClient
    from spot_prompt.models import ExecutionConfig
    from spot_prompt.pipeline import PromptPipeline

    dates_d = pd.date_range("2024-01-01", periods=60, freq="1D", tz="UTC")
    df_d = pd.DataFrame(
        {"timestamp": (dates_d.astype("int64") // 10**6), "open": 100.0, "high": 105.0, "low": 95.0, "close": 100.0, "volume": 1000.0}
    )
    dates_w = pd.date_range("2024-01-01", periods=10, freq="7D", tz="UTC")
    df_w = pd.DataFrame(
        {"timestamp": (dates_w.astype("int64") // 10**6), "open": 100.0, "high": 105.0, "low": 95.0, "close": 100.0, "volume": 5000.0}
    )
    wrong_ctx = MarketContext(
        symbol="ETHUSDT",
        df_daily=df_d,
        df_weekly=df_w,
        source_exchange="Binance Spot",
        fear_greed_score=50,
        fear_greed_text="Neutral",
    )
    right_ctx = MarketContext(
        symbol="SOLUSDT",
        df_daily=df_d,
        df_weekly=df_w,
        source_exchange="MEXC Spot",
        fear_greed_score=50,
        fear_greed_text="Neutral",
    )

    mock_client = MagicMock(spec=MarketDataClient)
    mock_client.fetch_context.return_value = right_ctx
    pipeline = PromptPipeline(data_client=mock_client)
    res = pipeline.execute(
        ExecutionConfig(symbol="SOLUSDT", mode="moderate"),
        options=PipelineOptions(save_to_disk=False, copy_clipboard=False, preloaded_context=wrong_ctx),
    )
    mock_client.fetch_context.assert_called_once_with("SOLUSDT")
    assert res.source_exchange == "MEXC Spot"



