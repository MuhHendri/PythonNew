# Metodologi Optimasi Hyperparameter FEDSEL: Implementasi ASHA dan Skala Budget Dinamis

Dokumen ini menjelaskan rancangan metodologi matematis yang digunakan dalam *pipeline* FEDSEL untuk mengoptimalkan jumlah iterasi (*trial*) pada proses *hyperparameter tuning* dan *feature selection* menggunakan Optuna.

## 1. Latar Belakang

Pendekatan optimasi tradisional sering kali menggunakan jumlah *trial* yang statis (konstan) untuk seluruh dataset. Hal ini menimbulkan dua masalah utama:
1. **Pemborosan Komputasi:** Dataset kecil atau ruang pencarian sederhana membuang-buang waktu memproses iterasi yang sudah konvergen.
2. **Eksplorasi Kurang Optimal:** Dataset kompleks (dengan ratusan fitur) tidak mendapatkan iterasi yang cukup untuk mengeksplorasi luasnya ruang pencarian (kombinasi fitur dan parameter ansambel).

Untuk mengatasi hal tersebut, *pipeline* FEDSEL mengadopsi dua strategi utama: **Asynchronous Successive Halving Algorithm (ASHA)** dan **Rumus Skala Matematis Berbasis Dimensi**.

---

## 2. Asynchronous Successive Halving Algorithm (ASHA)

ASHA diterapkan melalui modul `optuna.pruners.SuccessiveHalvingPruner`.

### Konsep Kerja:
Alih-alih melatih setiap kombinasi *hyperparameter* secara penuh (menghabiskan 5 *fold Cross-Validation* secara utuh), algoritma akan mengevaluasi kinerja model **di setiap langkah (fold)**.

Jika pada *fold* ke-1 atau ke-2 skor metrik *F1-Weighted* dari kombinasi tersebut jauh di bawah nilai median dari seluruh percobaan (trial) yang pernah dilakukan sebelumnya, Optuna akan langsung **memotong (prune)** proses pelatihan tersebut (`raise optuna.TrialPruned()`).

### Keuntungan:
Pendekatan ini mengeliminasi kombinasi parameter yang buruk di awal siklus komputasi. Sumber daya komputasi yang dihemat kemudian dialokasikan sepenuhnya untuk mengeksplorasi lebih jauh parameter-parameter unggulan yang lolos uji awal.

### Adaptive Pruning (Penanganan Dataset Kecil dan Tidak Seimbang):

Dalam praktiknya, ASHA terbukti terlalu agresif pada dua kondisi dataset: **dataset berukuran kecil** dan **dataset dengan ketidakseimbangan kelas (*class imbalance*) yang tinggi**. Kedua kondisi ini sama-sama menghasilkan **varians F1 antar fold yang ekstrem**, sehingga *trial* yang sebenarnya menjanjikan bisa terpotong secara prematur hanya karena kebetulan mendapat pembagian data validasi yang tidak representatif di *fold* pertama.

#### Temuan Empiris: Kasus Balance-Scale

Permasalahan ini pertama kali teridentifikasi pada dataset *Balance-Scale* (N=625). Dataset ini memiliki kelas "Balanced" (*B*) yang sangat minoritas, hanya **49 dari 625 sampel (7,8%)**. Akibatnya, setiap *fold* hanya mengandung sekitar **10 sampel kelas B**, sehingga skor F1 di fold-fold awal sangat tidak stabil.

Ketika ASHA aktif, konfigurasi SVC terbaik (C dan gamma yang optimal) mendapatkan skor F1 yang buruk di fold ke-1 dan ke-2 karena noise, lalu **dipotong sebelum fold ke-3**. Optuna tidak pernah mengetahui bahwa konfigurasi tersebut sebenarnya menghasilkan F1 = 0,9955 jika dibiarkan berjalan penuh. Dampak yang teramati:

| Kondisi Pruner | F1 Fase 1 (P1) | Keterangan |
|---|---|---|
| ASHA aktif (N ≥ 200) | 0,9248 | Trial terbaik terpotong prematur |
| NopPruner | **0,9955** | Trial berjalan penuh 5 fold |

#### Kondisi Penentu (Fungsi `get_pruner()`):

Berdasarkan temuan empiris tersebut, fungsi `get_pruner()` diperbarui dengan kondisi ganda yang lebih presisi. ASHA **dinonaktifkan** (`NopPruner`) jika salah satu dari dua kondisi berikut terpenuhi:

1. **Ukuran dataset kecil-menengah (N < 500):** Pembagian *fold* menghasilkan subset validasi yang terlalu sedikit sehingga varians F1 tinggi, terlepas dari distribusi kelasnya.
2. **Rasio kelas minoritas < 15%:** Bahkan pada dataset besar sekalipun, ketidakseimbangan kelas yang ekstrem menyebabkan fold-fold awal tidak representatif terhadap keseluruhan distribusi data.

Sebaliknya, ASHA **tetap diaktifkan** hanya jika **kedua** kondisi berikut terpenuhi secara bersamaan: N ≥ 500 **dan** rasio kelas minoritas ≥ 15%. Pada kondisi ini, setiap fold memiliki cukup sampel dari semua kelas untuk menghasilkan sinyal F1 yang stabil dan dapat dipercaya oleh pruner.

```python
def get_pruner():
    if X is None:
        return optuna.pruners.NopPruner()
    N = X.shape[0]
    min_ratio = np.bincount(y).min() / N   # rasio kelas paling sedikit
    if N < 500 or min_ratio < 0.15:
        return optuna.pruners.NopPruner()   # biarkan semua trial selesai penuh
    return optuna.pruners.SuccessiveHalvingPruner()   # ASHA aktif
```

#### Pemetaan Pruner pada 20 Dataset Benchmark:

| Dataset | N | Rasio Min. | Pruner Lama | Pruner Baru |
|---|---|---|---|---|
| Iris | 150 | 33,3% | NopPruner | NopPruner |
| Wine | 178 | 27,0% | NopPruner | NopPruner |
| Breast Cancer | 569 | 37,3% | ASHA | ASHA |
| Digits | 1797 | 9,7% | ASHA | **NopPruner** |
| Sonar | 208 | 46,6% | ASHA | **NopPruner** |
| Heart Statlog | 270 | 44,4% | ASHA | **NopPruner** |
| Glass | 214 | 4,2% | ASHA | **NopPruner** |
| Balance-Scale | 625 | 7,8% | ASHA | **NopPruner** |
| Car | 1728 | 3,8% | ASHA | **NopPruner** |
| Ionosphere | 351 | 35,9% | ASHA | **NopPruner** |
| Banknote | 1372 | 44,5% | ASHA | ASHA |
| Vehicle | 846 | 23,5% | ASHA | ASHA |
| Breast-W | 699 | 34,5% | ASHA | ASHA |
| Ecoli | 336 | 0,6% | ASHA | **NopPruner** |
| Seeds | 1599 | 0,9% | ASHA | **NopPruner** |
| Segment | 2310 | 14,3% | ASHA | **NopPruner** |
| Spambase | 4601 | 39,4% | ASHA | ASHA |
| Tic-Tac-Toe | 958 | 34,7% | ASHA | ASHA |
| Mushroom | 8124 | 48,2% | ASHA | ASHA |
| Pendigits | 10992 | 9,6% | ASHA | **NopPruner** |

Dari 20 dataset, **10 dataset** beralih dari ASHA ke NopPruner. Dataset yang tetap menggunakan ASHA adalah dataset berukuran besar (N ≥ 500) dengan distribusi kelas yang relatif seimbang (rasio minimum ≥ 15%).

---

## 3. Rumus Skala Matematis (Dynamic Budget Scaling)

Karena ASHA mampu memangkas eksperimen yang buruk, kita dapat mengalokasikan jumlah *budget trial* yang sangat besar tanpa khawatir waktu komputasi akan membengkak sia-sia. Namun, agar tetap ilmiah, alokasi nilai tidak ditebak secara acak, melainkan menggunakan rumus skala linear (*Linear Scaling Law*).

Dalam algoritma optimasi Bayesian seperti TPE (*Tree-structured Parzen Estimator*), jumlah sampel (Budget) yang diperlukan untuk konvergensi sangat bergantung pada jumlah dimensi parameter yang dioptimasi (D).

### 3.1. Formula Dasar
 Budget = M x D

Di mana:
- **M (Multiplier Dasar):** Ditetapkan konstan sebesar **30 iterasi per dimensi**. Ini adalah rasio yang solid untuk memastikan algoritma mendeteksi sinyal tanpa melakukan redundansi yang berlebihan.
- **D (Dimensi Pencarian):** Jumlah total parameter, bobot, atau status fitur independen yang harus diputuskan oleh Optuna.

### 3.2. Implementasi Berdasarkan Fase (Phases)

*Pipeline* dibagi menjadi beberapa fase, dan masing-masing fase memiliki kedalaman dimensi D yang berbeda:

#### A. Fase 1 & 2b: Optimasi Model Tunggal
Di fase ini, Optuna hanya mencari hyperparameter internal untuk satu model dasar. Sebagai contoh, untuk algoritma SVM (SVC), dimensi ruang pencarian dibatasi pada nilai `C`, `gamma`, dan `kernel`.
- **Estimasi Dimensi (D_base):** 3
- **Rumus:** T_1 = 30 x 3
- **Budget Minimal Praktis:** 50 iterasi

#### B. Fase 2a: Seleksi Fitur (Feature Selection)
Di fase ini, Optuna memutuskan apakah sebuah fitur akan digunakan atau tidak (bernilai boolean). Dimensinya secara otomatis sama dengan jumlah total kolom fitur dari dataset tersebut.
- **Estimasi Dimensi (D_feat):** N_FEAT
- **Rumus:** T_{2a} = 30 x N_FEAT

#### C. Fase 3: Joint Ensemble Optimization
Ini adalah ruang pencarian yang paling kompleks. FEDSEL memaksa Optuna untuk menemukan spesifikasi optimal bagi 2 model tambahan secara serentak.
Untuk **setiap** model ekstra, dimensi yang harus ditebak adalah:
1. Jenis algoritma model (1 dimensi)
2. Bobot (*weight*) dalam ansambel (1 dimensi)
3. Parameter model internal (D_base = 3 dimensi)
4. *Masking* kombinasi fitur (N_FEAT dimensi)

- **Total Dimensi Fase 3 (D_ens):** 2 x (1 + 1 + 3 + N_FEAT)
- **Rumus:** T_3 = 30 x D_ens

---

## 4. Contoh Studi Kasus

Dengan logika matematis di atas, perbandingan beban *budget* antar dataset menjadi sangat logis dan otomatis beradaptasi.

### Kasus 1: Dataset Kecil (Iris)
- **Karakteristik:** N_FEAT = 4
- **Fase 1 / 2b:** max(50, 30 x 3) = **90 iterasi**
- **Fase 2a:** max(50, 30 x 4) = **120 iterasi**
- **Fase 3:** 30 x [2 x (5 + 4)] = **540 iterasi**

### Kasus 2: Dataset Kompleks (Digits)
- **Karakteristik:** N_FEAT = 64
- **Fase 1 / 2b:** max(50, 30 x 3) = **90 iterasi**
- **Fase 2a:** 30 x 64 = **1.920 iterasi**
- **Fase 3:** 30 x [2 x (5 + 64)] = **4.140 iterasi**

---

## 5. Dinamisasi Ruang Pencarian Kombinatorial di Fase 4

Fase 4 menggunakan *Linear Programming* untuk menemukan model korektor dari puluhan ribu kombinasi fitur. FEDSEL mengadopsi batasan dinamis pada kombinasi fitur (sz) agar tidak terjadi *combinatorial explosion* (O(N^3)), namun tetap menjamin *mathematical completeness* pada dataset kecil:

- **Dataset Kecil (<= 10 fitur):** Fase 4 diizinkan merakit kandidat korektor menggunakan *seluruh* fitur (Size-4 atau Size-5). Ini mencegah terbuangnya peluang model korektor *full-features* yang seringkali menjadi satu-satunya jawaban matematis untuk mengoreksi *outlier* di area perbatasan antar kelas.
- **Dataset Besar (> 10 fitur):** Jumlah maksimum fitur yang boleh dikombinasikan secara spesifik oleh satu model korektor dibatasi pada angka **3** (Size-3).

---

## 6. Kesimpulan

Dengan memadukan fungsi pemangkasan dini adaptif dan alokasi sampel berbasis skala linear dimensi (Budget = 30 x D), sistem optimasi *hyperparameter* tidak lagi membuang waktu secara membabi-buta, melainkan memastikan cakupan eksplorasi yang adil secara matematis.

Penyempurnaan kunci pada versi ini adalah pembaruan kondisi aktivasi ASHA: dari sekadar mempertimbangkan ukuran dataset (N ≥ 200) menjadi kondisi ganda yang lebih presisi—mempertimbangkan **ukuran dataset (N ≥ 500) sekaligus keseimbangan distribusi kelas (rasio minoritas ≥ 15%)**. Hal ini mencegah pemotongan prematur pada dataset yang secara statistik rentan terhadap varians *fold* yang tinggi, sekaligus mempertahankan efisiensi ASHA pada dataset yang benar-benar kondusif untuk pemangkasan dini.
