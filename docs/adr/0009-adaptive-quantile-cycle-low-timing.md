# 0009 - Adaptive Quantile-Calibrated Cycle-Low Timing (DCL & WCL)

## Status
Accepted

## Context
`spot-prompt-cli` telah memiliki kerangka valuasi harga dan volatilitas yang kuat (`200W SMA`, `Q-VWAP`, `365D R-VWAP`, `Volume Profile POC`, `ATR-14`, `Bollinger %B`), tetapi belum menyediakan dimensi **waktu siklus pasar (*cycle timing*)** yang objektif dan terkalibrasi di dalam `Raw Facts Layer`.

Riset terhadap jurnal primer Muhammad Faiz & Sonia Vernanda (2026), *"Adaptive Quantile Calibration of Daily and Weekly Cycle-Low Forecasts in Bitcoin, S&P 500 Futures, and Gold"* (*Enigma in Economics*, DOI: `10.61996/economy.v4i1.131`, [tautan jurnal](https://enigma.or.id/index.php/economy/article/view/131)) — yang dibedah lengkap pada `docs/research/daily-cycle-low-adaptive-quantile-calibration.md` — menunjukkan bahwa metode **Adaptive Quantile-Calibrated Cycle Window (AQCW)** dapat mengkalibrasi jendela kemunculan **Daily Cycle Low (DCL)** dan **Weekly Cycle Low (WCL)** secara kausal, deterministik, murni dari OHLC tertutup (`pandas` + `numpy`, patuh ADR-0002 & ADR-0006), tanpa ML maupun dependensi baru.

Namun, penerapan paper ke arsitektur `spot-prompt-cli` memerlukan sejumlah keputusan *trade-off* yang tidak bisa dibiarkan implisit:
1. Paper menggunakan lookback maksimal **20 siklus selesai** (~1.250–1.400 hari untuk DCL BTC), sedangkan `data_client.py` sebelumnya hanya mengambil `daily_limit=500` dan `weekly_limit=300` tanpa pagination.
2. Beberapa detail mikro detektor di paper dijelaskan secara naratif tanpa pseudocode eksplisit.
3. Paper hanya memvalidasi BTC (tidak menguji altcoin), dan mewajibkan candle mingguan berbasis **Senin 00:00 UTC** (*Monday-start weekly bars*).
4. Paper menegaskan bahwa AQCW adalah jendela pemantauan untuk *risk-budget staging* (*"time alone does not create a low"*), bukan pemrediksi tanggal *bottom* presisi atau sinyal beli mandiri.

## Decision
Kami memutuskan mengadopsi **AQCW untuk DCL dan WCL secara penuh** dengan arsitektur dan penguncian spesifikasi berikut:

1. **Cakupan Timeframe & Aset (Hybrid):**
   - Menghitung **DCL dan WCL** sekaligus secara otomatis (default-on, tanpa flag CLI baru) menggunakan `Closed-Candle Baseline` (`df_daily_closed` dan `df_weekly_closed`).
   - Menerapkan pola **Hybrid**: menghitung AQCW untuk **aset target** (degradasi anggun ke `N/A` jika `< 8` siklus selesai), **dan** saat menganalisis altcoin, turut menyajikan **BTC Macro Cycle Benchmark** (DCL & WCL milik `BTCUSDT`). Jika fetch sekunder `BTCUSDT` gagal, konteks makro terdegradasi aman ke `N/A` tanpa menggagalkan prompt utama; bila berhasil, `df_btc_daily` dipakai ulang untuk fallback `perf_vs_btc_30d`.

2. **Strategi Fetch Single-Request (`1000d / 500w`) Tanpa Pagination:**
   - Menaikkan default `fetch_market_klines()` menjadi `daily_limit=1000` (~15–16 siklus DCL BTC, jauh di atas *burn-in* minimum 8 siklus) dan `weekly_limit=500` (~14–16 siklus WCL BTC) dalam **1 panggilan HTTP tunggal** tanpa pagination.
   - **Considered Option (Rejected):** Pagination 2 request (`~1500` hari) untuk mengejar kapasitas penuh 20 siklus DCL paper ditolak karena menambah round-trip HTTP dan kompleksitas perbedaan parameter pagination lintas 4 bursa fallback (Binance/MEXC `endTime` ms vs Gate.io `to` detik).

3. **Penguncian Detail Deterministik Detektor AQCW:**
   - **DCL:** Kandidat = minimum `Low` pada *centered 7-bar neighborhood* (`[t-3, ..., t+3]`, dengan syarat `low[t] < max(window_lows)` untuk menolak plateau datar; dikenali kausal setelah 3 bar kanan tertutup); terkonfirmasi kausal pada bar `t+3..t+10` bila `Close > SMA_10`, **atau** `Close > max(high[t-3:t])` (*short high* 3 bar sisi kiri), **atau** terbentuk 2 *consecutive higher closes*.
   - **WCL:** Kandidat = minimum `Low` pada *centered 3-week neighborhood* (`[w-1, w, w+1]`, menolak plateau datar); terkonfirmasi kausal pada bar `w+1..w+4` bila `Close > SMA_10w`, **atau** `Close > high[w-1]`, **atau** terbentuk 2 *consecutive higher weekly closes*.
   - **Filter *Half-Cycle Noise* (*Minimum Cycle Spacing*):** Siklus baru hanya dihitung apabila jarak dari anchor terkonfirmasi sebelumnya memenuhi ambang minimum **25 hari (DCL)** dan **12 minggu (WCL)** (~40% dari siklus tipikal BTC) agar *half-cycle* / *double-bottom* terlalu dini tidak merusak ledger siklus pada BTC maupun altcoin.
   - **Komputasi Kuantil & Pembulatan:** Menggunakan `np.quantile(..., method="linear")` dari maksimal 20 siklus selesai terakhir (`min_cycles = 8`); batas bawah ($Q_{0.10}(\mathcal{L}_t)$, $Q_{0.05}(\mathcal{L}_t)$) dibulatkan dengan `floor` dan batas atas ($Q_{0.90}(\mathcal{C}_t)$, $Q_{0.95}(\mathcal{C}_t)$) dibulatkan dengan `ceil` agar konversi ke tanggal kalender tetap konservatif.

4. **Guard Alignment Mingguan (`Monday-Start Weekly Bars`):**
   - Sebelum menghitung WCL, sistem memverifikasi apakah deret `df_weekly_closed` berawal di hari Senin UTC (`weekday == 0`). Jika penyedia fallback (misalnya Gate.io `7d`) tidak selaras Senin, WCL otomatis terdegradasi aman ke `N/A (non-Monday weekly alignment)` sementara DCL tetap berjalan normal.

5. **Penyajian Fakta, Band Kuantil, & Guardrail Pacing di Prompt:**
   - Menampilkan **kedua band** secara objektif di Lapisan Fakta: **Primary `10th–90th`** (penentu status `Cycle Monitoring Phase`: `PRE-WINDOW`, `IN-WINDOW`, `OVERDUE`) dan **High-Confidence `5th–95th`** (rentang batas luar pendamping, terutama untuk `Execution Mode: conservative`).
   - Menambahkan **1 aturan panduan *pacing*** di Aturan Logika Kuantitatif agar LLM mempertimbangkan fase siklus saat membagi porsi Market Buy vs Limit Order, dengan guardrail keras ***"time alone does not create a low"*** (wajib tunduk pada bukti valuasi harga; tidak mengubah bobot rubrik `Skor Kelayakan Beli` 40/35/25).
   - Mencantumkan kredit resmi jurnal Faiz & Vernanda (2026) beserta tautannya pada `README.md`.

## Consequences
- `spot-prompt-cli` memperoleh dimensi *calibrated cycle timing* (DCL & WCL) tanpa menambah satu pun dependensi eksternal maupun latensi pagination.
- Seluruh perilaku detektor deterministik dan dapat diuji 100% bebas jaringan (ADR-0003) memakai *synthetic OHLC fixtures*.
- Deviasi sadar dari lookback 20 siklus penuh DCL (menjadi ~15–16 siklus via `daily_limit=1000`) dan aturan mikro *cycle state machine* terdokumentasi eksplisit sehingga mudah ditinjau atau ditingkatkan ke pagination di masa depan jika diperlukan.
- Altcoin muda tetap terlindungi lewat degradasi `N/A` yang transparan sambil tetap mendapatkan konteks *BTC Macro Cycle Benchmark*.
