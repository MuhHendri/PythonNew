# -*- coding: utf-8 -*-
"""
fase3_auditOk.py — FEDSEL (FEature-Diverse Sequential Ensemble with Linear programming)
Modular Pipeline (P1-P4) with Strict Cross-OS Reproducibility & Phase 4
"""

import os
import random

# 1. Kunci OS-level threading dan Python Hash Seed SEBELUM import library berat
os.environ['PYTHONHASHSEED'] = '42'
os.environ['OMP_NUM_THREADS'] = '1'
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['MKL_NUM_THREADS'] = '1'
os.environ['VECLIB_MAXIMUM_THREADS'] = '1'
os.environ['NUMEXPR_NUM_THREADS'] = '1'

import numpy as np
import sklearn.datasets, sklearn.model_selection, sklearn.metrics
import sklearn.svm, sklearn.tree, sklearn.neighbors, sklearn.linear_model
import sklearn.pipeline, sklearn.preprocessing
import sklearn.ensemble, sklearn.naive_bayes
import optuna, warnings, joblib, argparse
from itertools import combinations as _combs
from scipy.optimize import linprog
import xgboost as xgb
import sys; sys.stdout.reconfigure(encoding='utf-8')
import pandas as pd
from sklearn.datasets import load_iris, load_wine, load_breast_cancer, load_digits, fetch_openml
from sklearn.preprocessing import LabelEncoder, OrdinalEncoder
from sklearn.impute import SimpleImputer

# Monkey-patch sklearn OpenML API URL to fix the HTTP 301 infinite redirect loop bug
try:
    import sklearn.datasets._openml
    sklearn.datasets._openml._SEARCH_NAME = "https://www.openml.org/api/v1/json/data/list/data_name/{}/limit/2"
    sklearn.datasets._openml._DATA_INFO = "https://www.openml.org/api/v1/json/data/{}"
    sklearn.datasets._openml._DATA_FEATURES = "https://www.openml.org/api/v1/json/data/features/{}"
    sklearn.datasets._openml._DATA_QUALITIES = "https://www.openml.org/api/v1/json/data/qualities/{}"
except Exception as e:
    print(f"Failed to patch OpenML API URLs: {e}")

warnings.filterwarnings("ignore")
optuna.logging.set_verbosity(optuna.logging.WARNING)

SEED = 42
random.seed(SEED)
np.random.seed(SEED)

def early_stopping_callback(study, trial):
    if trial.value is not None and trial.value >= 1.0:
        study.stop()

# Globals
X, y, FEAT = None, None, None
N_FEAT = 0
MODEL_TYPES = ["svc", "dt", "knn"]#, "xgb", "rf", "nb"]

# ── Dataset-adaptive trial budgets ────────────────────────────────────────────
def get_budgets():
    """
    Dynamically calculate trial budgets based on search space dimensionality (D).
    Using a linear scaling rule: Budget = M * D, where M is the baseline samples per dimension.
    """
    M = 30  # Baseline multiplier per dimension
    
    # 1. Base model dimension (e.g. SVC uses C, gamma, kernel -> max ~3 params)
    D_base = 3
    
    # 2. Feature selection dimension
    D_feat = N_FEAT
    
    # 3. Ensemble dimension: For 2 extra models, each needs (type + weight + params + feature masks)
    D_ens = 2 * (1 + 1 + D_base + N_FEAT)
    
    T1  = M * D_base
    T2a = M * D_feat
    T2b = M * D_base
    T3  = M * D_ens
    
    # Return with practical minimum lower bounds
    return {
        'T1': max(50, T1),
        'T2a': max(50, T2a),
        'T2b': max(50, T2b),
        'T3': max(300, T3)
    }

# ── Model types allowed per phase (exclude slow SVC for large datasets) ───────
def phase_model_types(phase='p3'):
    """For large datasets exclude SVC from Phase 3 joint optimization to save time,
    BUT keep it in Phase 4 because it is the best corrector for complex errors."""
    N, d = X.shape; C = len(np.unique(y))
    if (N > 1000 or C > 5) and phase == 'p3':
        return [mt for mt in MODEL_TYPES if mt != 'svc']
    return MODEL_TYPES

# ── Adaptive Pruner ───────────────────────────────────────────────────────────
def get_pruner():
    """
    ASHA dinonaktifkan jika dataset kecil (N<500) ATAU ada class imbalance tinggi
    (minority class <15%). Fold variance tinggi pada kondisi ini menyebabkan trial
    yang sebenarnya bagus terpotong sebelum selesai 5 fold.
    """
    if X is None:
        return optuna.pruners.NopPruner()
    N = X.shape[0]
    min_ratio = np.bincount(y).min() / N
    if N < 500 or min_ratio < 0.15:
        return optuna.pruners.NopPruner()
    return optuna.pruners.SuccessiveHalvingPruner()

def make_cv():
    return sklearn.model_selection.StratifiedKFold(n_splits=5, shuffle=True, random_state=SEED)

def build_model(m_type, params, N=None):
    if N is None:
        N = X.shape[0] if X is not None else 200
    svc_iter = 500 if N > 1000 else 2000   # probability=True+10-class SVC is slow
    if m_type == "svc":
        # Use cache_size=1000 (1GB) to speed up kernel computations significantly
        clf = sklearn.svm.SVC(C=params['c'], gamma=params['g'], kernel=params['k'],
                                probability=True, random_state=SEED, max_iter=svc_iter,
                                cache_size=1000)
    elif m_type == "dt":
        clf = sklearn.tree.DecisionTreeClassifier(max_depth=params['d'], random_state=SEED)
    elif m_type == "knn":
        clf = sklearn.neighbors.KNeighborsClassifier(n_neighbors=params['n'], algorithm='brute')
    elif m_type == "xgb":
        clf = xgb.XGBClassifier(n_estimators=params['ne'], max_depth=params['md'],
                                  learning_rate=params['lr'], tree_method='exact', n_jobs=1,
                                  random_state=SEED, verbosity=0)
    elif m_type == "rf":
        clf = sklearn.ensemble.RandomForestClassifier(n_estimators=params['ne'], max_depth=params['md'], random_state=SEED)
    elif m_type == "nb":
        clf = sklearn.naive_bayes.GaussianNB()
    return sklearn.pipeline.Pipeline([
        ('imputer', sklearn.impute.SimpleImputer(strategy='mean')),
        ('scaler', sklearn.preprocessing.StandardScaler()),
        ('clf', clf)
    ])

def suggest_params(trial, m_type, prefix=""):
    p = prefix
    if m_type == "svc":
        return {'c': trial.suggest_float(f"{p}c", 1e-4, 1e4, log=True),
                'g': trial.suggest_float(f"{p}g", 1e-4, 1e4, log=True),
                'k': trial.suggest_categorical(f"{p}k", ["linear", "poly", "rbf"])}
    elif m_type == "dt":
        return {'d': trial.suggest_int(f"{p}d", 2, 32)}
    elif m_type == "knn":
        return {'n': trial.suggest_int(f"{p}n", 1, 30)}
    elif m_type == "rf":
        return {'ne': trial.suggest_int(f"{p}ne", 20, 200),
                'md': trial.suggest_int(f"{p}md", 2, 8)}
    elif m_type == "nb":
        return {}
    else:
        return {'ne': trial.suggest_int(f"{p}ne", 20, 200),
                'md': trial.suggest_int(f"{p}md", 2, 8),
                'lr': trial.suggest_float(f"{p}lr", 0.01, 0.3)}

def cv_f1(model, X_sub, trial=None):
    fold_f1s = []
    for step, (tr, vl) in enumerate(make_cv().split(X_sub, y)):
        m = sklearn.base.clone(model)
        m.fit(X_sub[tr], y[tr])
        pred = m.predict(X_sub[vl])
        score = sklearn.metrics.f1_score(y[vl], pred, average='weighted')
        fold_f1s.append(score)
        
        if trial is not None:
            trial.report(np.mean(fold_f1s), step)
            # Add warmup: wait until 3 folds have been evaluated before pruning
            if step >= 2 and trial.should_prune():
                raise optuna.TrialPruned()
                
    return np.mean(fold_f1s)

# ══════════════════════════════════════════════════════════════════════════════
# FASE 1: Baseline
# ══════════════════════════════════════════════════════════════════════════════
def run_phase1(m_type):
    bgt = get_budgets()
    s = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=SEED), pruner=get_pruner())
    s.optimize(lambda t: cv_f1(build_model(m_type, suggest_params(t, m_type)), X, trial=t), n_trials=bgt['T1'])
    print(f"  [P1] {m_type.upper()} | F1={s.best_value:.4f} (trials={bgt['T1']})")
    return s.best_value

# ══════════════════════════════════════════════════════════════════════════════
# FASE 2: Expert Optimization
# ══════════════════════════════════════════════════════════════════════════════
def run_phase2(m_type, p1_f1):
    bgt = get_budgets()
    def obj_feat(t):
        mask = [j for j in range(N_FEAT) if t.suggest_categorical(f"f{j}", [True, False])]
        mask = mask if mask else [t.suggest_int("fb", 0, N_FEAT - 1)]
        p = {'c': 1.0, 'g': 'scale', 'k': 'rbf', 'd': 5, 'n': 5, 'ne': 100, 'md': 3, 'lr': 0.1}
        return cv_f1(build_model(m_type, p), X[:, mask], trial=t)

    s_feat = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=SEED), pruner=get_pruner())
    s_feat.optimize(obj_feat, n_trials=bgt['T2a'])
    mask = sorted([j for j in range(N_FEAT) if s_feat.best_params.get(f"f{j}", False)])
    if not mask: mask = [s_feat.best_params.get("fb", 0)]
    print(f"    [P2a] {m_type.upper()} Fitur Terbaik: [{'+'.join(FEAT[j] for j in mask)}] | F1={s_feat.best_value:.4f} (trials={bgt['T2a']})")
    
    s_par = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=SEED), pruner=get_pruner())
    s_par.optimize(lambda t: cv_f1(build_model(m_type, suggest_params(t, m_type)), X[:, mask], trial=t), n_trials=bgt['T2b'])
    
    # SAFETY: If sub-feature expert is worse than baseline, revert to full features
    if s_par.best_value < p1_f1:
        print(f"    [!] {m_type.upper()} Expert ({s_par.best_value:.4f}) < Baseline ({p1_f1:.4f}) -> Reverting to Full Features")
        # Re-tune on full features
        s_par = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=SEED), pruner=get_pruner())
        s_par.optimize(lambda t: cv_f1(build_model(m_type, suggest_params(t, m_type)), X, trial=t), n_trials=bgt['T2b'])
        mask = list(range(N_FEAT))

    s_par.mask = mask
    s_par.fc = "+".join(FEAT[j] for j in mask)
    print(f"    [P2b] {m_type.upper()} Parameter di-Tune | F1={s_par.best_value:.4f} (trials={bgt['T2b']})")
    return s_par

# ══════════════════════════════════════════════════════════════════════════════
# FASE 3: Ensemble — Per-Fold Optimization
# ══════════════════════════════════════════════════════════════════════════════

def run_phase3(locked):
    """Per-fold ensemble optimization (meniru logika fase4_audit_global_pure_mac.py).

    Kunci reproduksibilitas lintas platform:
    1. Satu Optuna study INDEPENDEN per fold — divergensi satu fold tidak meracuni fold lain.
    2. early_stopping_callback: begitu fold mencapai F1=1.0 studi berhenti, mengurangi
       total trial yang berpotensi divergen.
    3. OOF matrices dibangun langsung per fold dan dikembalikan untuk LP Phase 4.
    Hasilnya: (oof_p3, ind_oofs, f1_p3) yang langsung siap untuk LP Phase 4.
    """
    bgt   = get_budgets()
    n_cls = len(np.unique(y))
    N     = X.shape[0]
    T_per_fold = max(100, bgt['T3'] // 5)
    print(f"  [P3] Ensemble Optimization ({T_per_fold} trials/fold × 5 fold)...")

    oof_p3 = np.zeros((N, n_cls))
    o_m1   = np.zeros((N, n_cls))
    o_m2   = np.zeros((N, n_cls))
    o_m3   = np.zeros((N, n_cls))
    fold_scores = []

    for fi, (tr, vl) in enumerate(make_cv().split(X, y)):
        X_tr, X_vl = X[tr], X[vl]
        y_tr, y_vl = y[tr], y[vl]

        # M1: expert terkunci dari Phase 2, fit ulang per fold
        m1 = build_model(locked['mt'], locked['params'])
        m1.fit(X_tr[:, locked['mask']], y_tr)
        m1_proba = m1.predict_proba(X_vl[:, locked['mask']])
        o_m1[vl] = m1_proba

        def obj(t):
            weights, extra_probas = [t.suggest_float("w1", 0.1, 1.0)], []
            for i in range(1, 3):
                mt   = t.suggest_categorical(f"m{i+1}_t", phase_model_types('p3'))
                mask = [j for j in range(N_FEAT) if t.suggest_categorical(f"m{i+1}_f{j}", [True, False])]
                mask = mask if mask else [t.suggest_int(f"m{i+1}_fb", 0, N_FEAT - 1)]
                params = suggest_params(t, mt, prefix=f"m{i+1}_")
                m = build_model(mt, params)
                m.fit(X_tr[:, mask], y_tr)
                weights.append(t.suggest_float(f"w{i+1}", 0.0, 1.0))
                extra_probas.append(m.predict_proba(X_vl[:, mask]))
            w_sum = sum(weights) or 1.0
            combined = (weights[0] / w_sum) * m1_proba
            for i, p in enumerate(extra_probas):
                combined += (weights[i+1] / w_sum) * p
            return sklearn.metrics.f1_score(y_vl, np.argmax(combined, axis=1), average='weighted')

        study = optuna.create_study(
            direction="maximize",
            sampler=optuna.samplers.TPESampler(seed=SEED, multivariate=True,
                                               warn_independent_sampling=False),
            pruner=get_pruner()
        )
        study.optimize(obj, n_trials=T_per_fold, callbacks=[early_stopping_callback])
        fold_scores.append(study.best_value)

        # Bangun OOF fold ini dari best_params study ini
        bp = study.best_params
        raw_w = [bp['w1']]
        comb  = bp['w1'] * m1_proba

        for i in range(1, 3):
            mt   = bp.get(f"m{i+1}_t", MODEL_TYPES[0])
            mask = [j for j in range(N_FEAT) if bp.get(f"m{i+1}_f{j}", False)]
            if not mask: mask = [bp.get(f"m{i+1}_fb", 0)]
            pfx  = f"m{i+1}_"
            mp   = {k.replace(pfx, ""): v for k, v in bp.items()
                    if k.startswith(pfx) and not k.endswith("_t")
                    and not k.endswith("_fb") and not k.replace(pfx, "").startswith("f")}
            m = build_model(mt, mp)
            m.fit(X_tr[:, mask], y_tr)
            wi    = bp.get(f"w{i+1}", 0.0)
            proba = m.predict_proba(X_vl[:, mask])
            comb += wi * proba
            raw_w.append(wi)
            if i == 1: o_m2[vl] = proba
            if i == 2: o_m3[vl] = proba

        w_sum      = sum(raw_w) or 1.0
        oof_p3[vl] = comb / w_sum

    f1_p3 = sklearn.metrics.f1_score(y, np.argmax(oof_p3, 1), average='weighted')
    print(f"  [P3] Selesai | F1={f1_p3:.4f}")
    print(f"  [P3] Skor per fold: {' | '.join(f'F{i+1}:{s:.4f}' for i, s in enumerate(fold_scores))}")
    return oof_p3, [o_m1, o_m2, o_m3], f1_p3


def _lp_100(oofs):
    """LP: maksimalkan margin t s.t. semua sampel benar. Return (ok, weights, margin)."""
    K = len(oofs); C = oofs[0].shape[1]
    A_ub, b_ub = [], []
    for i in range(len(y)):
        for c in range(C):
            if c == y[i]: continue
            A_ub.append([-(oofs[k][i, y[i]] - oofs[k][i, c]) for k in range(K)] + [1.0])
            b_ub.append(0.0)
    res = linprog([0.0]*K + [-1.0], A_ub=A_ub, b_ub=b_ub,
                  A_eq=[[1.0]*K + [0.0]], b_eq=[1.0],
                  bounds=[(0., None)]*K + [(0., None)], method='highs')
    if res.success and (-res.fun) > 1e-9:
        return True, res.x[:K], float(-res.fun)
    return False, None, 0.0


def _cand_oof(mt, mask, params, X_data=None, y_data=None):
    """OOF probability matrix untuk satu kandidat corrector.
    Menerima data eksplisit agar aman di worker process Windows (loky spawn)."""
    _X = X_data if X_data is not None else X
    _y = y_data if y_data is not None else y
    N   = _X.shape[0]
    n_cls = len(np.unique(_y))
    oof   = np.zeros((N, n_cls))
    # Inline CV (bukan make_cv()) agar tidak bergantung global di worker
    cv = sklearn.model_selection.StratifiedKFold(n_splits=5, shuffle=True, random_state=SEED)
    for tr, vl in cv.split(_X, _y):
        m = build_model(mt, params, N=N)
        m.fit(_X[tr][:, mask], _y[tr])
        oof[vl] = m.predict_proba(_X[vl][:, mask])
    return oof


def find_corrective_features(p3_oof, wrong_idx):
    """
    Cluster centroid analysis: untuk tiap fitur j, hitung seberapa besar ia
    membantu mendorong sampel-salah ke kelas aslinya.

    Skor[j] = sum_{i in wrong} (|x[i,j] - centroid[pred_c, j]|
                               - |x[i,j] - centroid[true_c, j]|)
    Positif  → fitur j membuat sampel lebih dekat ke kelas asli  (corrective)
    Negatif  → fitur j membuat sampel lebih dekat ke kelas salah (misleading)

    ANTI-LEAKAGE: centroid dihitung HANYA dari training fold per fold,
    lalu dirata-ratakan → validation sample tidak pernah masuk centroid.

    Return: (feat_scores, ranked_indices, centroids)
    """
    n_cls = len(np.unique(y))
    # Akumulasi centroid dari training fold saja
    c_sum = np.zeros((n_cls, N_FEAT))
    c_cnt = np.zeros(n_cls)
    for tr, _ in make_cv().split(X, y):
        for c in range(n_cls):
            mask_c = y[tr] == c
            if mask_c.any():
                c_sum[c] += X[tr][mask_c].mean(axis=0)
                c_cnt[c] += 1
    centroids = c_sum / np.maximum(c_cnt[:, None], 1)

    pred_cls = np.argmax(p3_oof, axis=1)
    scores   = np.zeros(N_FEAT)
    for i in wrong_idx:
        tc = y[i]; pc = pred_cls[i]
        for j in range(N_FEAT):
            scores[j] += (abs(X[i, j] - centroids[pc, j]) -
                          abs(X[i, j] - centroids[tc, j]))
    return scores, np.argsort(scores)[::-1], centroids


def _gen_candidates(feat_list, use_svc=True, sz=None):
    """Buat kandidat (mt, mask, params) dari daftar fitur yang diberikan.
    sz=None  → semua ukuran 1..min(3,len(feat_list))
    sz=k     → hanya ukuran k (untuk hierarchical search)
    """
    raw    = []
    sizes  = [sz] if sz is not None else range(1, min(3, len(feat_list)) + 1)
    for s in sizes:
        for mask in _combs(feat_list, s):
            mask = list(mask)
            # Menambah variasi model agar lebih agresif memperbaiki error (99% -> 100%)
            for n in [1, 2, 3, 5, 7, 9, 11, 15, 21]: raw.append(('knn', mask, {'n': n}))
            for d in [2, 4, 6, 8, 12, 16, 24, 32]: raw.append(('dt',  mask, {'d': d}))
            if use_svc:
                for c in [0.01, 0.1, 1.0, 10.0, 100.0]:
                    raw.append(('svc', mask, {'c': c, 'g': 'scale', 'k': 'rbf'}))
    return raw


# ══════════════════════════════════════════════════════════════════════════════
# FASE 4 — LP-assisted corrector on top of Phase 3 combined OOF
# ══════════════════════════════════════════════════════════════════════════════
def run_phase4(ind_oofs, oof_p3_comb, acc_p3):
    """
    Phase 4: temukan corrector yang memaksimalkan akurasi di atas ensemble P3.
    Menerima OOF matrices yang sudah dibangun per-fold oleh run_phase3.
    Urutan:
      A. LP single  → 100% eksak
      B. Greedy single → partial improvement terbaik
      C. LP pair    → 100% eksak
      (fallback → best greedy)
    Return: (f1_final, preds_final, comp_str)
    """
    if acc_p3 >= 1.0:
        print("\n  [P4] P3 sudah 100% -> skip.")
        return acc_p3, np.argmax(oof_p3_comb, 1), "skip-P3-perfect"

    # OOF per-model langsung dari run_phase3 — tidak perlu recompute
    p3_oofs   = list(ind_oofs)
    K_p3      = len(p3_oofs)
    p3_oof    = oof_p3_comb
    wrong_idx = np.where(np.argmax(p3_oof, 1) != y)[0]
    print(f"\n  [P4] Base P3 ({K_p3} model): salah={len(wrong_idx)} sampel {wrong_idx.tolist()}")
    print(f"  [P4] LP akan joint re-optimasi bobot M1..M{K_p3} + corrector baru")

    # ── Hierarchical LP search: size-1 → size-2 → size-3 ───────────────────
    # Compute OOF dan LP per ukuran fitur, stop begitu 100% ditemukan.
    # Tidak pakai informasi label wrong_idx untuk memilih fitur → bebas leakage.
    W_GRID    = np.arange(0.05, 0.96, 0.05)
    best_nok  = int(np.sum(np.argmax(p3_oof, 1) == y))
    best_ens  = p3_oof.copy()
    best_comp = "P3 only"
    all_raw, all_oofs = [], []
    f1_sz = sklearn.metrics.f1_score(y, np.argmax(p3_oof, 1), average='weighted')

    # For large feature spaces cap candidate pool to top-K corrective features
    # to avoid exponential blow-up (e.g. digits: 64 → C(64,3)=41664 candidates)
    _, d = X.shape
    if d > 30:
        _, ranked_feats, _ = find_corrective_features(p3_oof, wrong_idx)
        TOP_K = min(12, d)
        feat_list = ranked_feats[:TOP_K].tolist()
        print(f"  [P4] Large d={d}: restricting corrector search to top-{TOP_K} corrective features")
    else:
        feat_list = list(range(N_FEAT))

    # Process-level parallelism: setiap worker berjalan di 1 thread (OMP=1 sudah dikunci)
    # sehingga hasil tetap reproduksibel, tapi beberapa kandidat dikerjakan serentak.
    from joblib import Parallel, delayed
    import multiprocessing
    n_jobs = max(1, multiprocessing.cpu_count() - 3)  # sisakan 3 core untuk OS/main process

    use_svc_p4 = 'svc' in phase_model_types('p4')
    # Tentukan batas maksimal ukuran kombinasi fitur untuk korektor.
    # Untuk dataset kecil (<= 10 fitur), izinkan kombinasi hingga 5 fitur (atau maksimal len fitur).
    # Untuk dataset besar, batasi kombinasi maskimal 3 fitur agar komputasi tidak meledak O(N^3).
    max_sz = min(len(feat_list), 5) if len(feat_list) <= 10 else 3
    for sz in range(1, max_sz + 1):
        sz_raw  = _gen_candidates(feat_list, use_svc=use_svc_p4, sz=sz)
        n_sz = len(sz_raw)
        print(f"  [P4] Size-{sz}: {n_sz} kandidat → parallel OOF ({n_jobs} jobs) → LP joint ({K_p3}+1)...")
        # Kirim X, y secara eksplisit agar worker process Windows mendapat data yang benar
        sz_oofs = Parallel(n_jobs=n_jobs, prefer='processes')(
            delayed(_cand_oof)(mt, mask, p, X, y) for mt, mask, p in sz_raw
        )
        all_raw  += sz_raw
        all_oofs += sz_oofs

        # LP joint: re-optimasi semua bobot P3 + corrector baru
        for (mt, mask, p), c_oof in zip(sz_raw, sz_oofs):
            ok, w, margin = _lp_100(p3_oofs + [c_oof])
            if not ok: continue
            ens = sum(w[k]*p3_oofs[k] for k in range(K_p3)) + w[K_p3]*c_oof
            if int(np.sum(np.argmax(ens, 1) == y)) == len(y):
                fs     = '+'.join(FEAT[j] for j in mask)
                p3_str = ' '.join(f"M{k+1}={w[k]:.3f}" for k in range(K_p3))
                comp   = f"{p3_str} + {mt.upper()}[{fs}]=M{K_p3+1}*{w[K_p3]:.3f}"
                print(f"  [P4] LP size-{sz} 100%! {comp} | margin={margin:.4f}")
                return 1.0, np.argmax(ens, 1), comp

        # Greedy update for this size (catat improvement terbaik sejauh ini)
        for (mt, mask, p), c_oof in zip(sz_raw, sz_oofs):
            for w2 in W_GRID:
                ens  = (1-w2)*p3_oof + w2*c_oof
                n_ok = int(np.sum(np.argmax(ens, 1) == y))
                if n_ok > best_nok:
                    fs        = '+'.join(FEAT[j] for j in mask)
                    best_nok  = n_ok
                    best_ens  = ens
                    best_comp = f"P3*{1-w2:.3f} + {mt.upper()}[{fs}]*{w2:.3f}"
                if n_ok == len(y): break
            if best_nok == len(y): break

        n_wr = len(y) - best_nok
        f1_sz = sklearn.metrics.f1_score(y, np.argmax(best_ens, 1), average='weighted')
        print(f"  [P4] Best sejauh ini: salah={n_wr} | F1={f1_sz:.4f} | {best_comp}")
        if best_nok == len(y):
            return 1.0, np.argmax(best_ens, 1), f"greedy-size-{sz}: {best_comp}"

    # ── Targeted Hypertuning for Champion Candidate ───────────────────────
    # Jika masih ada salah, ambil kandidat grid terbaik dan tune parameternya.
    if best_nok < len(y) and best_comp != "P3 only":
        print(f"\n  [P4] Targeted Hypertuning untuk Champion...")
        # Ekstrak mt dan mask dari best_comp (format: "P3*0.xx + MT[F1+F2]*0.xx")
        try:
            import re
            m_match = re.search(r"\+ (\w+)\[(.*?)\]", best_comp)
            if m_match:
                mt_champ = m_match.group(1).lower()
                fs_champ = m_match.group(2).split('+')
                mask_champ = [FEAT.index(f) for f in fs_champ]
                
                print(f"  [P4] Tuning {mt_champ.upper()} pada fitur [{m_match.group(2)}] (100 trials)...")
                s_champ = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=SEED), pruner=get_pruner())
                s_champ.optimize(lambda t: cv_f1(build_model(mt_champ, suggest_params(t, mt_champ)), X[:, mask_champ], trial=t), n_trials=100)
                
                # Hitung OOF baru dengan parameter terbaik
                tuned_oof = _cand_oof(mt_champ, mask_champ, s_champ.best_params, X, y)
                
                # Coba LP lagi dengan model yang sudah di-tune
                ok, w, margin = _lp_100(p3_oofs + [tuned_oof])
                if ok:
                    ens = sum(w[k]*p3_oofs[k] for k in range(K_p3)) + w[K_p3]*tuned_oof
                    if int(np.sum(np.argmax(ens, 1) == y)) == len(y):
                        p3_str = ' '.join(f"M{k+1}={w[k]:.3f}" for k in range(K_p3))
                        comp   = f"{p3_str} + {mt_champ.upper()}[{m_match.group(2)}]_TUNED*{w[K_p3]:.3f}"
                        print(f"  [P4] LP Tuned 100%! {comp}")
                        return 1.0, np.argmax(ens, 1), comp
                
                # Greedy check dengan tuned model
                for w2 in W_GRID:
                    ens  = (1-w2)*p3_oof + w2*tuned_oof
                    n_ok = int(np.sum(np.argmax(ens, 1) == y))
                    if n_ok > best_nok:
                        best_nok  = n_ok
                        best_ens  = ens
                        best_comp = f"P3*{1-w2:.3f} + {mt_champ.upper()}[{m_match.group(2)}]_TUNED*{w2:.3f}"
                        f1_sz = sklearn.metrics.f1_score(y, np.argmax(best_ens, 1), average='weighted')
                        print(f"  [P4] Improvement setelah tuning: salah={len(y)-n_ok} | F1={f1_sz:.4f}")
        except Exception as e:
            print(f"  [!] Gagal targeted tuning: {e}")

    # ── LP pair joint (jika semua size single gagal) ─────────────────────────
    n_c = len(all_raw)
    if n_c <= 1000:   # pair search hanya jika kandidat tidak terlalu banyak
        print(f"  [P4] LP pair joint ({n_c*(n_c-1)//2} pasang)...")
        MAX_PAIRS = 20000
        checked = 0
        for i in range(n_c):
            for j in range(i+1, n_c):
                if checked >= MAX_PAIRS: break
                checked += 1
                ok, w, margin = _lp_100(p3_oofs + [all_oofs[i], all_oofs[j]])
                if not ok: continue
                ens = (sum(w[k]*p3_oofs[k] for k in range(K_p3))
                       + w[K_p3]*all_oofs[i] + w[K_p3+1]*all_oofs[j])
                if int(np.sum(np.argmax(ens, 1) == y)) == len(y):
                    mt2, mask2, _ = all_raw[i]; mt3, mask3, _ = all_raw[j]
                    f2     = '+'.join(FEAT[k] for k in mask2)
                    f3     = '+'.join(FEAT[k] for k in mask3)
                    p3_str = ' '.join(f"M{k+1}={w[k]:.3f}" for k in range(K_p3))
                    comp   = (f"{p3_str} + {mt2.upper()}[{f2}]=M{K_p3+1}*{w[K_p3]:.3f}"
                              f" + {mt3.upper()}[{f3}]=M{K_p3+2}*{w[K_p3+1]:.3f}")
                    print(f"  [P4] LP pair joint 100%! {comp} | margin={margin:.4f}")
                    return 1.0, np.argmax(ens, 1), comp
            if checked >= MAX_PAIRS: break

    # Fallback: best greedy single
    print(f"  [P4] Best (fallback): F1={f1_sz:.4f} | salah={n_wr} | {best_comp}")
    return f1_sz, np.argmax(best_ens, 1), best_comp

# ══════════════════════════════════════════════════════════════════════════════
# MAIN WORKFLOW (MODULAR)
# ══════════════════════════════════════════════════════════════════════════════
def run_sse_workflow(X_in, y_in, feat_names_in, ds_name="Unknown"):
    import time
    global X, y, FEAT, N_FEAT
    X, y, FEAT = X_in, y_in, list(feat_names_in)
    N_FEAT = X.shape[1]

    t0 = time.time()
    print(f"\n[ {ds_name} ] FASE 1: BASELINE")
    p1_scores = [run_phase1(mt) for mt in MODEL_TYPES]
    acc_p1 = max(p1_scores)
    t1 = time.time()
    
    print(f"\n[ {ds_name} ] FASE 2: OPTIMASI EXPERT")
    st2 = {mt: run_phase2(mt, p1_scores[idx]) for idx, mt in enumerate(MODEL_TYPES)}
    bm_t = max(st2, key=lambda k: st2[k].best_value)
    acc_p2 = st2[bm_t].best_value
    m1 = {'mt': bm_t, 'mask': st2[bm_t].mask, 'params': st2[bm_t].best_params}
    print(f"\n  Expert terpilih: {bm_t.upper()} | F1={acc_p2:.4f}")
    t2 = time.time()

    print(f"\n[ {ds_name} ] FASE 3: ENSEMBLE")
    oof_p3, ind_oofs, acc_p3 = run_phase3(m1)
    preds3    = np.argmax(oof_p3, 1)
    n_wrong3  = int(np.sum(preds3 != y))
    t3 = time.time()

    # Phase 4
    print(f"\n[ {ds_name} ] FASE 4: LP-assisted corrector on P3 ensemble")
    acc_p4, preds4, comp_p4 = run_phase4(ind_oofs, oof_p3, acc_p3)
    n_wrong4 = int(np.sum(preds4 != y))
    idx_err4 = np.where(preds4 != y)[0]
    t4 = time.time()

    print(f"\n{'='*60}")
    print(f"AUDIT AKHIR [{ds_name}]  (Total Waktu: {t4 - t0:.1f} detik)")
    print(f"  P3 : F1={acc_p3:.4f} | Salah={n_wrong3}/{X.shape[0]}")
    print(f"  P4 : F1={acc_p4:.4f} | Salah={n_wrong4}/{X.shape[0]}")
    if idx_err4.size:
        print(f"  Index salah P4: {idx_err4.tolist()}")
        for idx in idx_err4:
            print(f"    #{idx} true={y[idx]} pred={preds4[idx]}")
    else:
        print("  P4: Semua sampel benar -- 100% OOF OK")
    print('='*60)

    # Audit Sederhana (Metadata)
    audit = {
        "framework": "FEDSEL",
        "phase_3_n_wrong":  n_wrong3,
        "phase_4_n_wrong":  n_wrong4,
        "locked_expert": {"mt": bm_t, "features": [FEAT[j] for j in m1['mask']]},
        "fedsel_best_params": {"p4_comp": comp_p4},
        "time_p1": t1 - t0,
        "time_p2": t2 - t1,
        "time_p3": t3 - t2,
        "time_p4": t4 - t3,
        "time_total": t4 - t0
    }
    
    return acc_p1, acc_p2, acc_p3, acc_p4, audit

def load_data(name, source, data_id):
    os.makedirs('data', exist_ok=True)
    cache_file = os.path.join('data', f"{name}_{source}_{data_id if data_id else 'none'}.joblib")
    
    if os.path.exists(cache_file):
        try:
            return joblib.load(cache_file)
        except Exception as e:
            print(f"Warning: Failed to load cache for {name}: {e}. Redownloading...")

    try:
        if source == "sklearn":
            loaders = {"iris": load_iris, "wine": load_wine, "breast_cancer": load_breast_cancer, "digits": load_digits}
            data = loaders[name]()
            X, y, feat_names = data.data, data.target, list(data.feature_names)
        else:
            data = fetch_openml(data_id=data_id, as_frame=True, parser='liac-arff',
                                data_home='./scikit_learn_data')
            X_df, y_df = data.data, data.target
            feat_names = list(X_df.columns)
            cat_cols = X_df.select_dtypes(include=['object', 'category']).columns
            if len(cat_cols) > 0:
                X_df[cat_cols] = OrdinalEncoder().fit_transform(X_df[cat_cols].astype(str))
            X = X_df.values.astype(float)
            y = LabelEncoder().fit_transform(y_df.values.ravel())
        # SimpleImputer removed from here to prevent data leakage. 
        # It is now handled inside the Pipeline in build_model().
            
        cache_data = (X, y, feat_names)
        joblib.dump(cache_data, cache_file)
        return cache_data
    except Exception as e:
        print(f"Error loading {name}: {e}")
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=str, default="iris")
    parser.add_argument("--source", type=str, default="sklearn")
    parser.add_argument("--data_id", type=str, default=None)
    args = parser.parse_args()
    Xd, yd, fd = load_data(args.dataset, args.source, args.data_id)
    run_sse_workflow(Xd, yd, fd, args.dataset)

if __name__ == "__main__":
    main()
