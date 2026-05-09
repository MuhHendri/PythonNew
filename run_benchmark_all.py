# -*- coding: utf-8 -*-
"""
run_benchmark_all.py — Runner for 20 Datasets (V3 - Fix Categorical & Redirect)
"""

import os, sys, time, logging, csv, json, datetime, argparse, glob
import numpy as np
import pandas as pd
from sklearn.datasets import load_iris, load_wine, load_breast_cancer, load_digits, fetch_openml
from sklearn.preprocessing import LabelEncoder, OrdinalEncoder
from sklearn.impute import SimpleImputer
import joblib

# Monkey-patch sklearn OpenML API URL to fix the HTTP 301 infinite redirect loop bug
try:
    import sklearn.datasets._openml
    sklearn.datasets._openml._SEARCH_NAME = "https://www.openml.org/api/v1/json/data/list/data_name/{}/limit/2"
    sklearn.datasets._openml._DATA_INFO = "https://www.openml.org/api/v1/json/data/{}"
    sklearn.datasets._openml._DATA_FEATURES = "https://www.openml.org/api/v1/json/data/features/{}"
    sklearn.datasets._openml._DATA_QUALITIES = "https://www.openml.org/api/v1/json/data/qualities/{}"
except Exception as e:
    print(f"Failed to patch OpenML API URLs: {e}")

# Import workflow dari fase3_auditOk (versi paling stabil)
import fase3_auditOk as fase3_audit

# ─── Konfigurasi ─────────────────────────────────────────────────────────────
RUN_TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
LOG_DIR = os.path.join(os.getcwd(), "logs")
os.makedirs(LOG_DIR, exist_ok=True)

LOG_FILE  = os.path.join(LOG_DIR, f"benchmark_all_{RUN_TS}.log")
JSON_FILE = os.path.join(LOG_DIR, f"benchmark_all_audit_{RUN_TS}.json")
CSV_FILE  = os.path.join(LOG_DIR, f"benchmark_all_summary_{RUN_TS}.csv")

# ─── Logger ──────────────────────────────────────────────────────────────────
logger = logging.getLogger("FEDSEL_Benchmark_All")
logger.setLevel(logging.DEBUG)
fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
fh.setFormatter(fmt)
ch = logging.StreamHandler(sys.stdout)
ch.setFormatter(fmt)
logger.addHandler(fh)
logger.addHandler(ch)

# ─── Car Evaluation: ordinal mapping semantik (urutan benar, sensitif!) ──────
CAR_ORDINAL_MAPPING = {
    "buying":   {"low": 0, "med": 1, "high": 2, "vhigh": 3},
    "maint":    {"low": 0, "med": 1, "high": 2, "vhigh": 3},
    "doors":    {"2": 0, "3": 1, "4": 2, "5more": 3},
    "persons":  {"2": 0, "4": 1, "more": 2},
    "lug_boot": {"small": 0, "med": 1, "big": 2},
    "safety":   {"low": 0, "med": 1, "high": 2},
}

# ─── Daftar 20 Dataset ───────────────────────────────────────────────────────
DATASETS = [
    ("iris",           "sklearn", None, "UCI Iris"),
    ("wine",           "sklearn", None, "UCI Wine"),
    ("breast_cancer",  "sklearn", None, "UCI Breast Cancer (Diagnostic)"),
    ("digits",         "sklearn", None, "UCI Optical Recognition of Handwritten Digits"),
    ("sonar",          "openml",  40,   "Connectionist Bench (Sonar)"),
    ("heart-statlog",  "openml",  53,   "Heart Statlog"),
    ("glass",          "openml",  41,   "Glass Identification"),
    ("balance-scale",  "openml",  11,   "Balance Scale"),
    ("car",            "openml",  21,   "Car Evaluation"),          
    ("ionosphere",     "openml",  59,   "Johns Hopkins University Ionosphere"),
    ("banknote",       "openml",  1462, "Banknote Authentication"),  
    ("vehicle",        "openml",  54,   "Statlog Vehicle Silhouettes"),
    ("breast-w",       "openml",  15,   "Breast Cancer Wisconsin (Original)"),
    ("ecoli",          "openml",  39,   "Protein Localization Sites (Ecoli)"),
    ("seeds",          "openml",  1493, "Seeds"),                   
    ("segment",        "openml",  36,   "Image Segmentation"),
    ("spambase",       "openml",  44,   "Spambase Spam Email"),
    ("tic-tac-toe",    "openml",  50,   "Tic-Tac-Toe Endgame"),
    ("mushroom",       "openml",  24,   "Mushroom"),                
    ("pendigits",      "openml",  32,   "Pen-Based Digits")         
]

def load_dataset(name, source, data_id):
    os.makedirs('data', exist_ok=True)
    cache_file = os.path.join('data', f"{name}_{source}_{data_id if data_id else 'none'}.joblib")
    
    if os.path.exists(cache_file):
        try:
            return joblib.load(cache_file)
        except Exception as e:
            logger.warning(f"Failed to load cache for {name}: {e}. Redownloading...")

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
            
            # Handle categorical features
            if name == "car":
                for col, mapping in CAR_ORDINAL_MAPPING.items():
                    if col in X_df.columns:
                        X_df[col] = X_df[col].astype(str).map(mapping)
                logger.info(f"  [car] Ordinal encoding manual diterapkan (urutan semantik)")
            else:
                cat_cols = X_df.select_dtypes(include=['object', 'category']).columns
                if len(cat_cols) > 0:
                    X_df[cat_cols] = OrdinalEncoder().fit_transform(X_df[cat_cols].astype(str))
            
            X = X_df.values.astype(float)
            y = LabelEncoder().fit_transform(y_df.values.ravel())
            
        # SimpleImputer removed to avoid leakage; handled in Pipeline
            
        cache_data = (X, y, feat_names)
        joblib.dump(cache_data, cache_file)
        return cache_data
    except Exception as e:
        return None, None, str(e)


def save_checkpoint(all_results, all_audits, json_file, csv_file):
    with open(json_file, "w", encoding="utf-8") as f:
        json.dump({"run_timestamp": RUN_TS, "results": all_results, "audit": all_audits}, f, indent=2)
    if all_results:
        keys = list(all_results[0].keys())
        with open(csv_file, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(all_results)


def find_latest_files():
    """Temukan pasang file JSON+CSV+LOG terbaru dari run sebelumnya."""
    jsons = sorted(glob.glob(os.path.join(LOG_DIR, "benchmark_all_audit_*.json")))
    if not jsons:
        return None, None, None
    latest_json = jsons[-1]
    ts = latest_json.replace(os.path.join(LOG_DIR, "benchmark_all_audit_"), "").replace(".json", "")
    latest_csv = os.path.join(LOG_DIR, f"benchmark_all_summary_{ts}.csv")
    latest_log = os.path.join(LOG_DIR, f"benchmark_all_{ts}.log")
    return latest_json, latest_csv if os.path.exists(latest_csv) else None, latest_log if os.path.exists(latest_log) else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", type=str, default=None,
                        help="Jalankan dataset tertentu saja, pisah koma. Contoh: --only balance-scale,glass")
    parser.add_argument("--patch", action="store_true",
                        help="Merge hasil baru ke file log/json/csv run terakhir (tidak buat file baru)")
    args = parser.parse_args()

    only_set = {s.strip() for s in args.only.split(",")} if args.only else None

    # ── Mode patch: load hasil lama, timpa dataset yang di-rerun ─────────────
    json_file, csv_file, log_file_old = find_latest_files()
    if args.patch and json_file:
        logger.info(f"[PATCH] Memuat hasil lama dari: {json_file}")
        with open(json_file, encoding="utf-8") as f:
            old_data = json.load(f)
        all_results = old_data.get("results", [])
        all_audits  = old_data.get("audit", {})
        out_json = json_file
        out_csv  = csv_file or json_file.replace("audit_", "summary_").replace(".json", ".csv")
        logger.info(f"[PATCH] Hasil lama dimuat: {len(all_results)} dataset")
    else:
        all_results, all_audits = [], {}
        out_json = JSON_FILE
        out_csv  = CSV_FILE

    logger.info("=" * 80)
    logger.info(f"FEDSEL BENCHMARK — {'PATCH: ' + args.only if args.patch and args.only else '20 DATASETS'} | {RUN_TS}")
    logger.info("=" * 80)

    for i, (name, src, d_id, desc) in enumerate(DATASETS, 1):
        if only_set and name not in only_set:
            continue

        t0 = time.time()
        logger.info(f"[{i}/20] Processing: {name}...")
        X, y, feats = load_dataset(name, src, d_id)

        if X is None:
            logger.error(f"   FAILED load {name}: {feats}")
            continue

        try:
            p1, p2, p3, p4, audit_data = fase3_audit.run_sse_workflow(X, y, feats, name)
            dt = time.time() - t0
            res = {
                "No": i, "Dataset": name, "N": X.shape[0], "F": X.shape[1], "C": len(np.unique(y)),
                "P1": f"{p1*100:.2f}%", "P2": f"{p2*100:.2f}%", "P3": f"{p3*100:.2f}%", "P4": f"{p4*100:.2f}%",
                "Delta": f"{(p4-p1)*100:+.2f}%",
                "Salah_P3": audit_data.get("phase_3_n_wrong", "-"),
                "Salah_P4": audit_data.get("phase_4_n_wrong", "-"),
                "T_P1": f"{audit_data.get('time_p1', 0):.1f}s",
                "T_P2": f"{audit_data.get('time_p2', 0):.1f}s",
                "T_P3": f"{audit_data.get('time_p3', 0):.1f}s",
                "T_P4": f"{audit_data.get('time_p4', 0):.1f}s",
                "Time_s": f"{audit_data.get('time_total', dt):.1f}s"
            }
            # Timpa entry lama jika ada (mode patch), atau append
            all_results = [r for r in all_results if r["Dataset"] != name]
            all_results.append(res)
            all_results.sort(key=lambda r: r["No"])
            all_audits[name] = audit_data

            logger.info(f"   DONE ({dt:.1f}s) | P1={p1*100:.2f}% | P4={p4*100:.2f}% | Delta={(p4-p1)*100:+.2f}%")
            save_checkpoint(all_results, all_audits, out_json, out_csv)
        except Exception as e:
            logger.error(f"   ERROR '{name}': {str(e)}")

    logger.info("\n" + "=" * 80 + "\nSUMMARY REPORT\n" + "=" * 80)
    if all_results:
        for r in all_results:
            logger.info(f"{r['No']:>2} {r['Dataset']:<18} {r['P1']:>8} {r['P4']:>8} {r['Delta']:>8}")

if __name__ == "__main__":
    main()
