# -*- coding: utf-8 -*-
"""扩展性基准：模拟生成 / 特征提取 / 分级判定 / 评分 的吞吐随规模变化。

运行：python scripts/bench.py [--devices 500,1000,2000] [--days 2] [--write]
--write 时把结果表格写入 docs/BENCHMARK.md。纯标准库计时（time.perf_counter），
每个规模独立 seed，含一次预热（JIT/缓存友好性对纯 Python 影响小，主要排除磁盘缓存）。
"""
import argparse
import io
import json
import os
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src import calibrate, datagen, scoring, tracing  # noqa: E402


def bench_one(devices, days, seed):
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        t0 = time.perf_counter()
        meta = datagen.generate(td, devices=devices, days=days, seed=seed)
        t_gen = time.perf_counter() - t0

        with open(meta["cases"], encoding="utf-8") as f:
            cj = json.load(f)
        base = datetime.strptime(cj["base_date"], "%Y-%m-%d %H:%M:%S")
        t0 = time.perf_counter()
        trajs = tracing.load_signaling(meta["signaling"], base)
        t_load = time.perf_counter() - t0
        t0 = int((datetime.strptime(cj["infect_from"], "%Y-%m-%d %H:%M:%S") - base).total_seconds() // 60)
        t1 = int((datetime.strptime(cj["infect_to"], "%Y-%m-%d %H:%M:%S") - base).total_seconds() // 60)
        plans = {c["device_hash"]: (t0, t1) for c in cj["cases"]}

        trajs_m = tracing.to_meters(trajs, datagen.LON0, datagen.LAT0)
        t0 = time.perf_counter()
        features = tracing.trace_features(trajs_m, plans, tracing.DEFAULTS)
        t_feat = time.perf_counter() - t0

        t0 = time.perf_counter()
        rows, _ = tracing.classify(features, tracing.DEFAULTS)
        t_cls = time.perf_counter() - t0

        t0 = time.perf_counter()
        scores = scoring.score_features(features, base, tracing.DEFAULTS)
        scoring.enrich_rows(rows, features, scores)
        t_score = time.perf_counter() - t0

        truth = calibrate.load_truth(meta["truth"])
        t0 = time.perf_counter()
        results, best = calibrate.sweep(features, truth, dict(tracing.DEFAULTS))
        t_sweep = time.perf_counter() - t0

        m = calibrate.metrics_from_rows(rows, truth)
        return {
            "devices": devices, "days": days, "rows": meta["rows"],
            "gen_s": t_gen, "load_s": t_load, "feat_s": t_feat,
            "cls_s": t_cls, "score_s": t_score,
            "sweep72_s": t_sweep,
            "screened": len(rows),
            "true_close": m["true_close_total"],
            "precision": m["close"]["precision"], "recall": m["close"]["recall"],
        }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--devices", default="500,1000,2000")
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--write", action="store_true", help="写入 docs/BENCHMARK.md")
    args = ap.parse_args()

    specs = [int(x) for x in args.devices.split(",") if x.strip()]
    print(f"基准: days={args.days} Python {sys.version.split()[0]} "
          f"@ {sys.platform}（先跑一遍预热）")
    bench_one(min(specs), args.days, args.seed + 1000)      # 预热

    results = []
    for n in specs:
        with redirect_stdout(io.StringIO()):                # 静默 datagen 输出
            r = bench_one(n, args.days, args.seed)
        results.append(r)
        print(f"  {n:>5} 设备: 生成 {r['gen_s']:5.1f}s / 读取 {r['load_s']:4.1f}s / "
              f"特征 {r['feat_s']:5.1f}s / 判定 {r['cls_s']:5.2f}s / 评分 {r['score_s']:5.2f}s / "
              f"72组校准 {r['sweep72_s']:5.1f}s  (筛查 {r['screened']} 人)")

    def fmt_table():
        lines = ["| 设备数 | 信令行数 | 生成(s) | 读取(s) | 特征提取(s) | 分级判定(s) | 评分(s) | 72组校准(s) | 筛查人数 | 真密接 | 密接精确率 | 密接召回 |",
                 "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in results:
            lines.append(f"| {r['devices']} | {r['rows']:,} | {r['gen_s']:.1f} | {r['load_s']:.1f} | "
                         f"{r['feat_s']:.1f} | {r['cls_s']:.2f} | {r['score_s']:.2f} | {r['sweep72_s']:.1f} | "
                         f"{r['screened']} | {r['true_close']} | {r['precision']*100:.0f}% | {r['recall']*100:.0f}% |")
        return "\n".join(lines)

    table = fmt_table()
    print("\n" + table)
    if args.write:
        doc_dir = os.path.join(ROOT, "docs")
        os.makedirs(doc_dir, exist_ok=True)
        path = os.path.join(doc_dir, "BENCHMARK.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# 扩展性基准（自动生成 by scripts/bench.py）\n\n"
                    f"- 环境：Python {sys.version.split()[0]} / {sys.platform} / {datetime.now():%Y-%m-%d}\n"
                    f"- 参数：days={args.days}, seed={args.seed}，纯标准库、单线程\n"
                    f"- 管线：生成 → 读取 → 特征提取 → 分级判定 → 评分 → 72 组阈值扫描\n\n"
                    + table + "\n")
        print(f"已写入 {path}")


if __name__ == "__main__":
    main()
