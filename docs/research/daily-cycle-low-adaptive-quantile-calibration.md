# Riset: Adaptive Quantile Calibration of Daily & Weekly Cycle-Low Forecasts dan Kelayakannya untuk `spot-prompt-cli`

> **Status:** Research Complete  
> **Sumber Primer 1:** Muhammad Faiz & Sonia Vernanda (2026), *"Adaptive Quantile Calibration of Daily and Weekly Cycle-Low Forecasts in Bitcoin, S&P 500 Futures, and Gold"*, *Enigma in Economics*, e-ISSN: 3026-6696, DOI: `10.61996/economy.v4i1.131`, hlm. 149–161 (PDF hlm. 1–13).  
> **Sumber Primer 2:** Codebase `spot-prompt-cli` (`/home/arthex1204/Koding/spot-prompt-cli`).

---

## 1. Ringkasan Eksekutif

Paper Faiz & Vernanda (2026) merumuskan metode **Adaptive Quantile-Calibrated Cycle Window (AQCW)** untuk mengkalibrasi jendela waktu kemunculan **Daily Cycle Low (DCL)** dan **Weekly Cycle Low (WCL)** secara kausal dan sadar-konfirmasi (*confirmation-aware*). Alih-alih memakai *fixed cycle clock* (seperti aturan praktis 60 hari / 30 minggu pada Bitcoin) atau *online learning rate* ala *Adaptive Conformal Inference* (ACI), AQCW menggunakan **kuantil empiris bergulir (*rolling empirical quantiles*)** dari **20 siklus selesai terakhir** (minimum *burn-in* 8 siklus), dengan batas bawah dari persentil ke-10 durasi *low-to-low* ($L_i$) dan batas atas dari persentil ke-90 durasi *prior-low-to-next-confirmation* ($C_i$) (PDF hlm. 1, 4–5).

Pada evaluasi kronologis 2021–2026 untuk **Bitcoin (`BTC-USD`)**, AQCW 10th–90th mencapai presisi sadar-konfirmasi **90.6% (29/32 hits; 95% CI 75.8%–96.8%)** untuk DCL dengan rata-rata lebar jendela **28.2 hari kalender**, serta **100.0% (8/8 hits; 95% CI 67.6%–100.0%)** untuk WCL dengan rata-rata lebar jendela **11.2 minggu** (Tabel 4, PDF hlm. 6).

**Kesimpulan Kelayakan terhadap `spot-prompt-cli`:**
- **Sangat layak secara komputasional & arsitektural:** 100% deterministik, murni berbasis OHLC harian/mingguan tanpa fitur ML atau data eksternal, dapat diimplementasikan penuh di `pandas` + `numpy` (patuh ADR-0002), serta selaras penuh dengan `Closed-Candle Baseline` (ADR-0006) dan `Raw Facts Layer` (`GLOSSARY.md`).
- **Terdapat 3 kesenjangan utama yang harus diputuskan sebelum implementasi:**
  1. **Gap Panjang Data Historis:** `data_client.py` saat ini mengambil `daily_limit=500` dan `weekly_limit=300` tanpa pagination. Untuk BTC DCL (~60 hari/siklus), 500 hari hanya tepat di tepi batas *burn-in* (~8 siklus) dan jauh dari jendela penuh 20 siklus (~1.200–1.500 hari).
  2. **Ambiguitas Spesifikasi Detektor:** Paper menjelaskan aturan detektor DCL/WCL secara naratif, tetapi beberapa detail mikro (*"short high preceding the low"*, *tie-breaking*, dan *state machine* seleksi kandidat saat ada banyak *local lows*) tidak ditulis sebagai pseudocode eksplisit di PDF.
  3. **Cakupan Aset (BTC vs Altcoin Muda):** Paper hanya memvalidasi BTC, S&P 500 futures, dan Gold. Altcoin muda tidak memiliki riwayat 8 siklus DCL (~480 hari) apalagi WCL (~240 minggu), sehingga perlu keputusan apakah AQCW dijalankan sebagai **BTC Macro Cycle Benchmark**, **per-aset dengan degradasi `N/A`**, atau **kombinasi keduanya**.

---

## 2. Bedah Mendalam Jurnal Primer (Faiz & Vernanda, 2026)

### 2.1 Identitas, Tujuan, dan Ruang Lingkup Studi
- **Penulis & Afiliasi:** Muhammad Faiz (Department of Administrative Law, Seine Legal Institute, Manado, Indonesia) dan Sonia Vernanda (Department of Mathematics Education, Emerald Education Center, Samarinda, Indonesia) (PDF hlm. 1 / hlm. jurnal 149).
- **Publikasi:** *Enigma in Economics*, Received: 2 Mei 2026, Accepted: 1 Juni 2026, Published: 29 Juni 2026 (PDF hlm. 1).
- **Tujuan:** Menguji apakah jendela interval adaptif yang sadar-konfirmasi (*confirmation-aware*) dapat melampaui target presisi kronologis $\ge 80\%$ untuk DCL dan WCL secara lintas-aset tanpa *asset-specific retuning* (Bagian 1 & 2.2, PDF hlm. 2–3).
- **Dataset & Periode** (Bagian 2.3 & Tabel 1, PDF hlm. 3):
  | Aset | Seri Data | Awal Sampel | Freeze Date | Baris Harian | Fixed DCL Clock (Width) | Fixed WCL Clock (Width) | Total Weekly Origins |
  | :--- | :--- | :--- | :--- | ---: | :--- | :--- | ---: |
  | **Bitcoin** | `BTC-USD` | 17 Sep 2014 | 14 Jul 2026 | 4.318 | 60 hari (14 hari) | 30 minggu (4 minggu) | 17 |
  | **S&P 500 futures** | `ES=F` | 18 Sep 2000 | 14 Jul 2026 | 6.517 | 40 hari (16 hari) | 24 minggu (4 minggu) | 50 |
  | **Gold** | `GC=F` | 30 Agu 2000 | 14 Jul 2026 | 6.489 | 35 hari (14 hari) | 26 minggu (4 minggu) | 46 |
- **Pembagian Evaluasi** (Bagian 2.5, PDF hlm. 4):
  - *Training-validation segment*: 2017–31 Des 2020 (DCL) dan 2018–31 Des 2020 (WCL).
  - *Chronological pseudo-out-of-sample segment*: origin mulai **1 Jan 2021 s/d 14 Jul 2026** (protokol retrospektif *externally preregistered*).

### 2.2 Definisi Formal DCL, WCL, dan Detektor Kausal
Paper memisahkan secara ketat tanggal kejadian *low* ($\tau_i^{\text{low}}$) dari tanggal konfirmasi ($\tau_i^{\text{conf}}$) untuk menghilangkan bias *hindsight* (Bagian 2.1 & 2.3, PDF hlm. 3–4):

1. **Hirarki Siklus** (Bagian 2.1, PDF hlm. 3):
   - **DCL:** *Low* signifikan pada chart harian yang diikuti bukti pemulihan (*recovery evidence*).
   - **WCL:** *Low* orde lebih tinggi pada bar mingguan berlabel Senin (*Monday-start weekly bars*: first Open, max High, min Low, last Close) yang diagregasi murni dari bar harian tertutup.
   - *Half-cycle* menengah tidak dianggap sebagai pengganti DCL berikutnya.
2. **Detektor Kandidat & Konfirmasi Harian (DCL)** (Bagian 2.3, PDF hlm. 3):
   - **Kandidat Low:** Bar $t$ menjadi kandidat jika OHLC `Low` adalah nilai minimum dalam *centered 7-bar neighborhood* ($[t-3, \dots, t+3]$).
   - **Causal Recognition Delay:** Kandidat baru diketahui setelah 3 bar di sisi kanan (*right-hand neighborhood*) selesai tertutup.
   - **Aturan Konfirmasi:** Kandidat terkonfirmasi dalam **10 bar berikutnya** jika **salah satu** dari tiga syarat terpenuhi:
     1. `Close` kembali berada di atas *10-period moving average* (`Close > SMA_10`), **atau**
     2. `Close` ditutup di atas *short high* yang mendahului *low* tersebut, **atau**
     3. Terbentuk **2 *consecutive higher closes*** (dua penutupan berturut-turut yang lebih tinggi).
3. **Detektor Kandidat & Konfirmasi Mingguan (WCL)** (Bagian 2.3, PDF hlm. 3):
   - **Kandidat Low:** Minimum `Low` dalam *centered 3-week neighborhood* ($[w-1, w, w+1]$).
   - **Horizon Konfirmasi:** Maksimal **4 minggu** (*four-week confirmation horizon*).
4. **Progresi Siklus & Reset Anchor** (Bagian 2.3, PDF hlm. 3):
   - Setelah *confirmed seed*, siklus melaju secara sekuensial.
   - Jika tidak ada *eligible low* yang terkonfirmasi sampai akhir jendela *fixed-clock*, outcome dicatat sebagai **miss** dan *confirmed low* pertama yang muncul sesudahnya dijadikan **transparent reset anchor** (mencegah *backfilling* setelah kejadian).
   - *Anchor path* yang sama (*common target ledger*) digunakan untuk membandingkan *fixed clock*, *static quantile*, dan AQCW secara adil (Bagian 2.3 & 2.4, PDF hlm. 3–4).

### 2.3 Metodologi Adaptive Quantile Calibration (AQCW)
> **Klarifikasi Penting:** Berbeda dari *Adaptive Conformal Inference* (ACI) yang memperbarui level $\alpha_t$ melalui *online gradient step* dengan *learning rate* $\gamma/\eta$, AQCW di paper ini **tidak menggunakan learning rate ataupun update ACI**. Metodenya adalah **kalibrasi kuantil empiris bergulir (*rolling empirical quantile calibration*)** non-parametrik tanpa fitur ML (Bagian 2.5–2.6, PDF hlm. 4–5).

#### Rumus Matematis Eksak (Bagian 2.4–2.5, PDF hlm. 4)
Untuk setiap siklus selesai $i$, dua durasi diukur secara terpisah (satuan hari kalender untuk DCL; minggu mulai Senin untuk WCL):
$$L_i = \tau_i^{\text{low}} - \tau_{i-1}^{\text{low}}, \qquad C_i = \tau_i^{\text{conf}} - \tau_{i-1}^{\text{low}}$$

Dengan *current confirmed anchor* $a_t$ (tanggal *low* terakhir yang telah terkonfirmasi) dan himpunan riwayat bergulir $\mathcal{L}_t, \mathcal{C}_t$ yang berisi maksimal **20 siklus selesai terakhir**:
- **Spesifikasi Primer (10th–90th percentile / central 80% band):**
  $$W_t(0.10) = \left[\, S_t,\; E_t \,\right] = \left[\, a_t + Q_{0.10}(\mathcal{L}_t),\; a_t + Q_{0.90}(\mathcal{C}_t) \,\right]$$
- **Spesifikasi High-Confidence / Robustness (5th–95th percentile / central 90% band):**
  $$W_t(0.05) = \left[\, a_t + Q_{0.05}(\mathcal{L}_t),\; a_t + Q_{0.95}(\mathcal{C}_t) \,\right]$$

Desain interval ini **sengaja asimetris**: batas bawah ($S_t$) memodelkan kapan *low* berikutnya mulai masuk akal terjadi ($L$), sedangkan batas atas ($E_t$) menyerap langsung jeda pengenalan/konfirmasi ($C$) (Bagian 1 & 2.5, PDF hlm. 2, 4).

#### Indikator Skor Kausal (*Confirmation-Aware Precision*) (Bagian 2.4, PDF hlm. 4)
$$H_t = \mathbf{1}\left\{\tau_t^{\text{low}} \ge S_t \;\wedge\; \tau_t^{\text{conf}} \le E_t\right\}$$
Suatu forecast dihitung **hit** hanya jika tanggal *low* aktual tidak mendahului $S_t$ **dan** tanggal konfirmasinya tidak melampaui $E_t$.

#### Algoritma Langkah demi Langkah & Hyperparameter (Tabel 2, PDF hlm. 5)
1. **Input Data:** Murni deret OHLC harian tertutup (dan agregasi mingguan Monday-start). Tanpa volume, tanpa fitur ML, tanpa data on-chain (Bagian 2.3 & 2.6, PDF hlm. 3, 5).
2. **Bangun Ledger Siklus Selesai:** Deteksi *confirmed lows* secara kausal dan catat pasangan durasi $(L_i, C_i)$ secara kronologis.
3. **Cek Syarat Burn-in:** Wajib memiliki minimal **8 siklus selesai** (*minimum eight completed cycles*) sebelum mengeluarkan jendela forecast pertama.
4. **Potong Riwayat Bergulir:** Ambil maksimal **20 siklus selesai terakhir** (`lookback = 20`) agar rezim lama otomatis tergeser keluar.
5. **Hitung Jendela Monitoring:** Tambahkan $Q_{0.10}(\mathcal{L}_t)$ dan $Q_{0.90}(\mathcal{C}_t)$ ke tanggal anchor $a_t$ (opsional juga laporkan band 5th–95th).
6. **Update Sekuensial:** Hanya setelah siklus baru benar-benar terkonfirmasi, $(L_{\text{new}}, C_{\text{new}})$ masuk ke riwayat bergulir dan jendela berikutnya dihitung ulang.

### 2.4 Kebutuhan Panjang Data Historis Minimum
Mengacu pada *fixed clock* BTC (Tabel 1, PDF hlm. 3) dan aturan `min_cycles = 8`, `lookback = 20` (Tabel 2, PDF hlm. 5):
- **DCL Bitcoin (~60 hari/siklus):**
  - Minimum *burn-in* (8 siklus selesai + buffer konfirmasi & seed): **$\approx 495\text{–}550$ hari** (~1,4–1,5 tahun).
  - Jendela penuh 20 siklus selesai: **$\approx 1.200\text{–}1.350$ hari** (~3,3–3,7 tahun).
- **WCL Bitcoin (~30 minggu/siklus):**
  - Minimum *burn-in* (8 siklus selesai + buffer): **$\approx 245\text{–}260$ minggu** (~4,7–5,0 tahun).
  - Jendela penuh 20 siklus selesai: **$\approx 600$ minggu** (~11,5 tahun). Di paper sendiri, seluruh data BTC 2014–2026 (4.318 hari / ~617 minggu) hanya menghasilkan **17 *weekly origins*** total (Tabel 1, PDF hlm. 3).

### 2.5 Hasil Empiris Utama (Pooled & Khusus Bitcoin, 2021–2026)

#### A. Perbandingan Pooled Lintas-Aset (Tabel 3 & Tabel 5, PDF hlm. 6–7)
| Metode | Siklus | Hits | Precision (Coverage) | Wilson 95% CI | Mean Window Width |
| :--- | :--- | :---: | :---: | :---: | :---: |
| Fixed clock | DCL | 90/127 | 70.9% | 62.4%–78.1% | 14.7 hari |
| Static pre-2021 quantiles | DCL | — | 69.3% | 60.8%–76.6% | 28.5 hari |
| **Rolling AQCW 10th–90th (Primary)** | **DCL** | **109/127** | **85.8%** | **78.7%–90.8%** | **32.8 hari** (2.22×) |
| Rolling AQCW 5th–95th (High-conf.) | DCL | 119/127 | 93.7% | 88.1%–96.8% | 43.7 hari |
| Fixed clock | WCL | 15/27 | 55.6% | 37.3%–72.4% | 4.0 minggu |
| Static pre-2021 quantiles | WCL | — | 88.9% | 71.9%–96.1% | 11.0 minggu |
| **Rolling AQCW 10th–90th (Primary)** | **WCL** | **27/27** | **100.0%** | **87.5%–100.0%** | **11.7 minggu** (2.92×) |
| Rolling AQCW 5th–95th (High-conf.) | WCL | 27/27 | 100.0% | 87.5%–100.0% | 12.9 minggu |

> **Temuan Kunci Static vs Rolling:** Pada DCL, *static pre-2021 quantiles* hanya mencapai **69.3%** meski lebar jendelanya sudah 28.5 hari — membuktikan bahwa **pembaruan bergulir (*rolling updating*)** adalah kunci adaptasi rezim, bukan sekadar melebarkan band (Bagian 3.3, PDF hlm. 7).

#### B. Hasil Khusus Bitcoin (Tabel 4, PDF hlm. 6)
- **BTC DCL (Rolling 10th–90th):** **29/32 hits = 90.6%** (95% CI **75.8%–96.8%**), mean width **28.2 hari kalender**. Ini adalah performa terbaik sekaligus jendela tersempit dibanding S&P 500 futures (84.8%, 38.3 hari) dan Gold (83.7%, 30.5 hari).
- **BTC WCL (Rolling 10th–90th):** **8/8 hits = 100.0%** (95% CI **67.6%–100.0%**), mean width **11.2 minggu** (S&P 500: 10/10, 13.1 minggu; Gold: 9/9, 10.4 minggu).

### 2.6 Keterbatasan & Failure Modes yang Diakui Penulis (Bagian 4.1–4.4, PDF hlm. 8–10)
1. **Trade-off Kalibrasi vs Ketajaman (*Sharpness*):** Jendela DCL BTC melebar menjadi 28.2 hari (~47% dari siklus 60 hari) dan WCL menjadi 11.2 minggu (~37% dari siklus 30 minggu). Penulis menegaskan ini adalah **jendela pemantauan & *risk-budget staging***, bukan prediksi tanggal bottom presisi (Bagian 4.2–4.3, PDF hlm. 9).
2. **Delayed Adaptation pada Structural Break:** Karena kuantil baru diperbarui setelah siklus selesai terkonfirmasi, pergeseran rezim mendadak tetap menghasilkan *early misses* (terlihat dari jalur kumulatif DCL awal yang sempat turun di bawah 80% pada Gambar 4, PDF hlm. 8–9).
3. **Sampel WCL Sangat Kecil:** Hanya 8 observasi untuk BTC (27 pooled); 100% hit rate tidak membuktikan kepastian absolut (lower bound Wilson BTC hanya 67.6%) (Bagian 4.4, PDF hlm. 9).
4. **Target Berbasis Rule-Based Ledger:** Ledger target dibangun oleh *frozen Cycle Theory state machine* sendiri, bukan *ground truth* teranotasi independen (Bagian 4.4, PDF hlm. 9).
5. **Retrospektif, Belum Prospektif Live:** Meski *externally preregistered* dan kausal, performa live tetap belum teruji (Bagian 4.4, PDF hlm. 9).
6. **Tidak Mengatur Harga Entri, Sizing, atau Invalidasi:** Penulis menyatakan secara eksplisit: *"during the window, candidate status should still require price evidence; time alone does not create a low"* dan *"It does not by itself specify position size, entry price, invalidation, or exit"* (Bagian 4.3, PDF hlm. 9).

---

## 3. Audit Codebase `spot-prompt-cli`

| Aspek | Kondisi Eksisting di Codebase | Referensi File & Baris |
| :--- | :--- | :--- |
| **Dependensi** | `requests`, `pandas>=2.0.0`, `numpy>=1.24.0`, `pyperclip`, `click`, `jinja2`, `python-dotenv` (tanpa pustaka TA/ML pihak ketiga). | `pyproject.toml:12-20`, `docs/adr/0002-pure-pandas-indicator-calculations.md:10` |
| **Limit Fetch Data** | `fetch_market_klines()` default `daily_limit=500`, `weekly_limit=300`. Tidak ada pagination (`endTime`/`to`). | `spot_prompt/data_client.py:177-227`, `spot_prompt/data_client.py:239-245` |
| **Multi-Exchange Fallback** | Urutan: Binance Spot (`binance.com`) → MEXC Spot (`mexc.com`) → Binance Futures (`binance.com`, domain short-circuit) → Gate.io Spot (`gate.io`). | `spot_prompt/data_client.py:247-280` |
| **Konteks BTC pada Altcoin** | `fetch_context()` memanggil `fetch_btc_performance(daily_limit=95)` untuk BTC, dan `fetch_relative_performance_vs_btc(daily_limit=35)` untuk altcoin. | `spot_prompt/data_client.py:379-455`, `spot_prompt/data_client.py:491-515` |
| **Closed-Candle Baseline** | `RawFactsAnalyzer.extract_facts()` mengisolasi `df_daily_closed = df_daily.iloc[:-1]` dan `df_weekly_closed = df_weekly.iloc[:-1]`. | `spot_prompt/analyzer.py:423-424`, `docs/adr/0006-closed-candle-baseline-and-quant-guardrails.md:17` |
| **Model Fakta** | `IndicatorFacts` memuat sub-dataclass terstruktur (`PriceRange30D`, `VolumePOC`, `VWAPFacts`, `BollingerBands`, `ExecutionGuardrails`). | `spot_prompt/models.py:111-233` |
| **Integrasi Prompt** | Jinja2 merender 5 Lapisan Fakta + 7 Aturan Logika Kuantitatif + Rubrik Skor (40 Makro/Siklus, 35 Momentum/Volatilitas, 25 Sentimen/Price Action) + Order Invalidation Protocol + Self-Check. | `spot_prompt/pipeline.py:85-89`, `spot_prompt/templates/spot_dca_prompt.j2:35-228` |

---

## 4. Analisis Kelayakan & Kesenjangan (Feasibility & Gaps)

### 4.1 Kompatibilitas dengan ADR-0002 (Pure Pandas & NumPy)
- **Status:** **100% Kompatibel.**
- Seluruh detektor kausal (centered 7-bar minimum dengan pemotongan 3 bar terakhir agar bebas *lookahead*, `rolling(10).mean()`, 2 *consecutive higher closes*, dan *short high*) serta komputasi kuantil empiris (`np.quantile` / `np.percentile`) dapat ditulis deterministik murni di `pandas` + `numpy` dalam <150 baris kode, tanpa menambah satu pun dependensi baru.

### 4.2 Keselarasan dengan ADR-0006 (`Closed-Candle Baseline`) & `GLOSSARY.md` (`Raw Facts Layer`)
- **Status:** **Sangat Selaras dan Saling Melengkapi.**
- **Anti-Repainting:** Paper secara eksplisit melarang *incomplete terminal candle* karena dapat menggeser *low* dan *confirmation lag* (Bagian 2.3, PDF hlm. 4). Ini identik dengan `Closed-Candle Baseline` di `spot_prompt/analyzer.py:423-424`.
- **Peran Raw Facts Layer:** Python cukup menghitung fakta kalibrasi waktu secara objektif (anchor terakhir, umur siklus saat ini, tanggal jendela `[Start, End]`, status fase `PRE-WINDOW` / `IN-WINDOW` / `OVERDUE`, lebar jendela, dan jumlah siklus dalam sampel). Penalaran tentang bagaimana memadukan *timing window* ini dengan diskon harga (`Q-VWAP`, `POC`, `200W SMA`), *Execution Mode*, dan *Cycle Expiry* tetap berada di LLM — tepat seperti filosofi paper (*"suitable for risk-budget staging... time alone does not create a low"*, Bagian 4.3, PDF hlm. 9).

### 4.3 Kesenjangan Data Historis & Batas API Bursa (Gap Kritis)
| Kebutuhan AQCW (BTC) | Kebutuhan Bar | Limit Saat Ini (`data_client.py`) | Batas Single-Request Bursa (Binance/MEXC/Gate.io) | Solusi Teknis |
| :--- | :---: | :---: | :---: | :--- |
| DCL Minimum Burn-in (8 siklus) | ~500–550 hari | `500` (499 closed — **terlalu mepet!**) | 1.000 (Binance Spot, MEXC, Gate.io); 1.500 (Binance Futures) | Naikkan `daily_limit` ke `1000` (cukup untuk ~15–16 siklus dalam 1 request) |
| DCL Penuh Paper (20 siklus) | ~1.250–1.400 hari | `500` (**kurang ~800–900 hari**) | 1.000 per request | Butuh **pagination 2 request** (`endTime` / `to`) untuk mengambil ~1.500 hari |
| WCL Minimum Burn-in (8 siklus) | ~245–260 minggu | `300` (299 closed — **cukup untuk ~9–10 siklus**) | 1.000 per request | Naikkan `weekly_limit` ke `500` (mencakup ~9,6 tahun / seluruh riwayat BTC Binance Spot sejak 2017 dalam **1 request tunggal**) |

> **Catatan Alignment Mingguan:** Binance Spot/Futures (`1w`) menggunakan candle mingguan mulai **Senin 00:00 UTC** (cocok dengan *Monday-start weekly bars* di paper). Namun, untuk konsistensi lintas-fallback (terutama Gate.io `7d`), perlu dipastikan timestamp mingguan terverifikasi Monday-start atau diberi catatan degradasi bila penyedia berbeda.

### 4.4 Generalisasi ke Altcoin & Koin Berriwayat Pendek
- Paper **tidak pernah menguji altcoin**; *fixed clock* 60 hari / 30 minggu adalah prior spesifik Bitcoin (Tabel 1, PDF hlm. 3).
- Banyak altcoin di pasar spot berusia < 1,5 tahun (< 500 hari), sehingga tidak mungkin memenuhi batas *burn-in* 8 siklus DCL maupun WCL.
- **Pola Degradasi:** Codebase sudah memiliki pola `N/A` yang bersih dan teruji pada `200W SMA` (`spot_prompt/analyzer.py:436-445`) dan `365D R-VWAP` (`spot_prompt/analyzer.py:300-312`). Jika AQCW diterapkan per-aset, aset dengan `< 8` siklus selesai wajib terdegradasi aman ke `N/A` dengan penjelasan jumlah siklus yang tersedia.
- **Keunggulan BTC sebagai Benchmark Siklus Makro:** Karena pasar kripto sangat berkorelasi dengan siklus likuiditas Bitcoin, menampilkan **BTC Macro Cycle Window (AQCW)** sebagai konteks makro di Lapisan Fakta 4 saat menganalisis altcoin memberi nilai tambah tinggi tanpa memaksakan asumsi siklus 60 hari ke altcoin muda (namun membutuhkan 1 fetch tambahan `BTCUSDT` dengan limit historis lebih panjang bila menganalisis altcoin).

### 4.5 Celah Spesifikasi Algoritma yang Harus Dikunci di Desain
Karena kode audit paper tidak disertakan di PDF, 4 detail implementasi berikut harus ditetapkan secara eksplisit sebelum koding agar 100% deterministik dan dapat diuji (ADR-0003):
1. **Definisi eksak *"short high preceding the low"*** pada aturan konfirmasi DCL (misal: `max(high)` pada 3 bar sisi kiri `[t-3, t-1]` dari centered 7-bar neighborhood).
2. **Aturan konfirmasi WCL** dalam horizon 4 minggu (apakah identik dengan 3 aturan DCL — `Close > SMA_10w`, break short high 1-bar sebelumnya, atau 2 consecutive higher weekly closes — atau cukup break high minggu sebelumnya / 2 higher closes).
3. **Aturan seleksi siklus (*cycle state machine*)**: kapan sebuah *confirmed low* berhak memulai siklus baru vs diabaikan sebagai *noise* / *half-cycle low* terlalu dini (misal menggunakan batas minimum durasi / *fixed clock window* sebagaimana paper menggunakan *fixed-clock anchor path* pada Bagian 2.3).
4. **Metode interpolasi kuantil `numpy`**: apakah memakai default `method="linear"` (`np.quantile`) dan pembulatan hari (integer `floor`/`round`/`ceil` saat dikonversi ke tanggal kalender).

---

## 5. Kandidat Pohon Keputusan Desain (Design Tree untuk `/grill-with-docs`)

Berikut daftar keputusan arsitektur dan produk yang perlu disepakati bersama pengguna sebelum menyusun spesifikasi implementasi:

1. **Cakupan Timeframe Siklus:**
   - Apakah implementasi awal mencakup **DCL + WCL sekaligus**, atau **DCL saja** terlebih dahulu (mengingat sampel evaluasi WCL BTC di paper hanya 8 siklus dengan CI lebar)?
2. **Cakupan Aset (BTC-Only vs Per-Asset vs Hybrid):**
   - **Opsi A (BTC Macro Benchmark):** AQCW hanya dihitung pada `BTCUSDT` dan ditampilkan sebagai konteks siklus makro baik saat menganalisis BTC maupun altcoin.
   - **Opsi B (Per-Asset + Graceful `N/A`):** AQCW dihitung pada koin target sendiri (dengan `N/A` jika `< 8` siklus selesai), tanpa asumsi *fixed clock* 60 hari untuk non-BTC atau memakai *cycle detector* bebas-clock.
   - **Opsi C (Hybrid):** Per-aset untuk BTC & altcoin mapan (`>= 8` siklus), plus BTC Macro Cycle Window sebagai referensi makro bagi altcoin.
3. **Strategi Fetch Data Historis (`data_client.py`):**
   - **Opsi A (Single-request upgrade, tanpa pagination):** Naikkan `daily_limit` dari `500` → `1000` (~15–16 siklus DCL BTC) dan `weekly_limit` dari `300` → `500` (~14–16 siklus WCL BTC). Nol tambahan HTTP round-trip, latensi tetap cepat, kompatibel penuh dengan seluruh 4 bursa fallback.
   - **Opsi B (Pagination 2 request untuk daily):** Ambil `~1.500` hari agar mencapai kapasitas penuh `20` siklus DCL sesuai paper, dengan konsekuensi menambah 1 request HTTP per bursa dan kompleksitas pagination lintas format API (Binance/MEXC `endTime` ms vs Gate.io `to` detik).
4. **Band Kuantil yang Ditampilkan ke Prompt:**
   - Hanya band primer **10th–90th (80%)**, atau tampilkan keduanya: **Primary 10th–90th** + **High-Confidence 5th–95th** (misal relevan untuk `Execution Mode: conservative`)?
5. **Integrasi ke Rubrik & Aturan Prompt (`spot_dca_prompt.j2`):**
   - Apakah AQCW hanya menjadi **konteks informasi pasif** di Lapisan Fakta (untuk membantu LLM menimbang *risk-budget staging* dan *Cycle Expiry*), atau juga dimasukkan secara eksplisit ke dalam **Aturan Logika Kuantitatif** (misal: jika status `PRE-WINDOW` / siklus masih sangat muda, lebih disiplin menahan porsi *Market Buy*; jika `IN-WINDOW` + valuasi diskon, lebih siap akumulasi — tetap dengan guardrail keras *"time alone does not create a low"*)?
6. **Penguncian Detail State Machine Detektor:**
   - Menetapkan aturan eksak *minimum cycle spacing* / *reset rule*, definisi *short high* (3-bar left neighborhood), dan aturan konfirmasi WCL agar 100% deterministik dan teruji melalui unit test sintetis (ADR-0003).
