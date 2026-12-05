"""Modul orkestrasi perakitan prompt Spot DCA (Deep Prompt Pipeline)."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from typing import Any, Callable, Optional
import jinja2
import pyperclip

from spot_prompt.analyzer import RawFactsAnalyzer, resolve_execution_guardrails
from spot_prompt.data_client import MarketContext, MarketDataClient
from spot_prompt.models import (
    ExecutionConfig,
    IndicatorFacts,
    format_adaptive_price,
    format_currency_amount,
    format_dual_currency_price,
    format_idr_amount,
    format_price_with_unit,
)
from spot_prompt.normalizer import format_display_symbol, resolve_pair_and_currency

TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
DEFAULT_TEMPLATE_NAME = "spot_dca_prompt.j2"


WIB_TIMEZONE = timezone(timedelta(hours=7))


def _resolve_snapshot_utc(snapshot_time: Optional[datetime] = None) -> datetime:
    """Menormalisasi objek datetime menjadi timezone-aware UTC untuk stempel waktu snapshot."""
    if snapshot_time is None:
        return datetime.now(timezone.utc)
    if snapshot_time.tzinfo is None:
        return snapshot_time.replace(tzinfo=timezone.utc)
    return snapshot_time.astimezone(timezone.utc)


@dataclass(frozen=True)
class PipelineOptions:
    """Opsi eksekusi teknis untuk PromptPipeline."""
    proxy: Optional[str] = None
    output_dir: str = "./output"
    save_to_disk: bool = True
    copy_clipboard: bool = True
    on_fallback: Optional[Callable[[str, str, Optional[Any]], None]] = None
    snapshot_time: Optional[datetime] = None
    preloaded_context: Optional[MarketContext] = None


@dataclass(frozen=True)
class PromptResult:
    """Hasil keluaran eksekusi pipeline prompt."""
    symbol: str
    rendered_prompt: str
    saved_filepath: Optional[str] = None
    copied_to_clipboard: bool = False
    source_exchange: str = "Binance Spot"
    facts: Optional[IndicatorFacts] = None


class PromptPipeline:
    """Modul mendalam yang mengorkestrasikan data, analisis indikator, perenderan, dan penyimpanan prompt."""

    def __init__(
        self,
        data_client: Optional[MarketDataClient] = None,
        template_dir: str = TEMPLATE_DIR,
        template_name: str = DEFAULT_TEMPLATE_NAME,
    ) -> None:
        self.data_client = data_client
        self.template_dir = template_dir
        self.template_name = template_name
        self._jinja_env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(self.template_dir),
            autoescape=jinja2.select_autoescape(disabled_extensions=("j2",)),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self._jinja_env.filters["dual_price"] = format_dual_currency_price
        self._jinja_env.filters["price_with_unit"] = format_price_with_unit
        self._jinja_env.filters["adaptive_price"] = format_adaptive_price
        self._jinja_env.filters["idr_amount"] = format_idr_amount
        self._jinja_env.filters["currency_amount"] = format_currency_amount

    def _render(self, facts: IndicatorFacts, config: ExecutionConfig) -> str:
        guardrails = facts.guardrails if facts.guardrails is not None else resolve_execution_guardrails(facts)
        template = self._jinja_env.get_template(self.template_name)
        return template.render(facts=facts, config=config, guardrails=guardrails)

    def _save_to_file(
        self,
        content: str,
        symbol: str,
        output_dir: str,
        snapshot_time: Optional[datetime] = None,
    ) -> str:
        os.makedirs(output_dir, exist_ok=True)
        now_utc = _resolve_snapshot_utc(snapshot_time)
        ts_str = now_utc.strftime("%Y-%m-%d-%H-%M-%S-UTC")
        safe_sym = symbol.upper().replace("/", "_").replace("-", "_")
        filename = f"{safe_sym}-SPOT-DCA-{ts_str}.md"
        filepath = os.path.join(output_dir, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        return os.path.abspath(filepath)

    def _copy_clipboard(self, content: str) -> bool:
        try:
            pyperclip.copy(content)
            return True
        except Exception:
            return False

    def prefetch_context(
        self,
        raw_symbol: str,
        options: Optional[PipelineOptions] = None,
    ) -> MarketContext:
        """Menarik MarketContext lebih awal (misal untuk Wizard Timing Advisor) tanpa memicu fetch ganda."""
        opts = options or PipelineOptions()
        client = self.data_client or MarketDataClient(
            proxy=opts.proxy,
            on_fallback=opts.on_fallback,
        )
        global_symbol, _, _ = resolve_pair_and_currency(raw_symbol)
        return client.fetch_context(global_symbol)

    def execute(
        self,
        config: ExecutionConfig,
        options: Optional[PipelineOptions] = None,
    ) -> PromptResult:
        """Mengeksekusi siklus perakitan prompt penuh dari penarikan data hingga persistensi."""
        opts = options or PipelineOptions()
        client = self.data_client or MarketDataClient(
            proxy=opts.proxy,
            on_fallback=opts.on_fallback,
        )

        # 1. Resolusi pasangan aset & mata uang eksekusi
        global_symbol, base, resolved_currency = resolve_pair_and_currency(
            config.symbol, explicit_currency=config.currency
        )
        display_symbol = config.display_symbol or format_display_symbol(base, resolved_currency)

        # 2. Penarikan kurs USDT/IDR jika mata uang yang dipilih adalah IDR
        resolved_fx: Optional[float] = None
        if resolved_currency == "IDR":
            if config.fx_rate and config.fx_rate > 0:
                resolved_fx = float(config.fx_rate)
            else:
                resolved_fx = client.fetch_usdt_idr_rate()

        # 3. Ambil data pasar klines murni dari bursa (gunakan preloaded_context jika simbol cocok)
        if (
            isinstance(opts.preloaded_context, MarketContext)
            and opts.preloaded_context.symbol.upper() == global_symbol.upper()
        ):
            context = opts.preloaded_context
        else:
            context = client.fetch_context(global_symbol)

        # 4. Analisis indikator fakta dan sematkan stempel waktu snapshot (UTC & WIB)
        snapshot_utc = _resolve_snapshot_utc(opts.snapshot_time)
        snapshot_wib = snapshot_utc.astimezone(WIB_TIMEZONE)

        facts = RawFactsAnalyzer.analyze_context(
            context,
            currency=resolved_currency,
            fx_rate=resolved_fx,
            display_symbol=display_symbol,
        )
        facts.snapshot_timestamp_utc = snapshot_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
        facts.snapshot_timestamp_wib = snapshot_wib.strftime("%Y-%m-%d %H:%M:%S WIB (UTC+7)")

        # 5. Render template Jinja2
        rendered = self._render(facts, config)

        # 6. Simpan ke berkas jika diminta
        saved_path = None
        if opts.save_to_disk:
            saved_path = self._save_to_file(
                rendered,
                display_symbol,
                opts.output_dir,
                snapshot_time=snapshot_utc,
            )

        # 7. Salin ke clipboard jika diminta
        copied = False
        if opts.copy_clipboard:
            copied = self._copy_clipboard(rendered)

        return PromptResult(
            symbol=display_symbol,
            rendered_prompt=rendered,
            saved_filepath=saved_path,
            copied_to_clipboard=copied,
            source_exchange=context.source_exchange,
            facts=facts,
        )
