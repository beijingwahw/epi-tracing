# -*- coding: utf-8 -*-
"""评估指标与判定阈值自动校准。

模拟数据带有真值标签（truth.csv：真实轨迹 100m 内共处 ≥2 个采样点），
本模块把这份真值真正用起来：

  metrics_from_rows  分级混淆矩阵 + 精确率/召回率/F1（密接级 / 高+中级）
  pr_curve           以风险分排序的 PR 曲线与 PR-AUC（流调按分逐人核实的
                     工作曲线：核到第 k 人时已覆盖多少真密接、浪费多少）
  sweep              判定阈值网格扫描——特征已由 trace_features 一次性提取，
                     classify 是毫秒级查表，数千组组合秒级完成
  recommend          在"密接召回 ≥ min_recall"约束下取 F1 最优参数

v1 的阈值是经验手拍的；v2 让数据说话。
"""
import csv
import json
import os
from datetime import datetime

from .tracing import classify

# 默认扫描网格（半径沿 RADIUS_BINS 档位，classify 零重算）
DEFAULT_GRID = {
    "r_close_m": [200.0, 300.0, 500.0],
    "dur_close_min": [15.0, 30.0, 45.0, 60.0],
    "r_companion_m": [500.0, 800.0],
    "dur_companion_min": [5.0, 10.0, 20.0],
}


def load_truth(path):
    """读取真值标签 -> {device_hash: 0/1}。"""
    truth = {}
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            truth[row["device_hash"]] = int(row["true_close"] or 0)
    return truth


def _prf(tp, fp, fn):
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return round(prec, 4), round(rec, 4), round(f1, 4)


def metrics_from_rows(rows, truth):
    """分级指标（真值正例 = truth 中 true_close=1 的设备）。"""
    true_set = {d for d, v in truth.items() if v == 1}
    close_set = {r["device_hash"] for r in rows if r["level"] == "密切接触者"}
    comp_set = {r["device_hash"] for r in rows
                if r["level"] in ("密切接触者", "时空伴随者")}
    out = {}
    for name, flagged in (("close", close_set), ("comp", comp_set)):
        tp = len(true_set & flagged)
        fp = len(flagged) - tp
        fn = len(true_set - flagged)
        prec, rec, f1 = _prf(tp, fp, fn)
        out[name] = {"tp": tp, "fp": fp, "fn": fn, "flagged": len(flagged),
                     "precision": prec, "recall": rec, "f1": f1}
    out["true_close_total"] = len(true_set)
    out["screened_total"] = len(rows)
    out["missed"] = sorted(true_set - {r["device_hash"] for r in rows})
    return out


def pr_curve(rows, truth, max_points=40):
    """按风险分降序的 PR 工作曲线。

    返回 (points, auc)：points = [{"k", "score_min", "precision", "recall"}]
    （k=按分从高到低核实到第 k 人）；auc 为阶梯积分 ∑P·ΔR，越高越好。
    """
    true_set = {d for d, v in truth.items() if v == 1}
    ranked = sorted((r for r in rows if "score" in r),
                    key=lambda r: -r.get("score", 0))
    if not ranked or not true_set:
        return [], 0.0
    total = len(true_set)
    points, hits = [], 0
    step = max(1, len(ranked) // max_points)
    prev_rec = 0.0
    auc = 0.0
    for k, r in enumerate(ranked, 1):
        if r["device_hash"] in true_set:
            hits += 1
        if k % step == 0 or k == len(ranked):
            rec = hits / total
            prec = hits / k
            points.append({"k": k, "score_min": r.get("score", 0),
                           "precision": round(prec, 4), "recall": round(rec, 4)})
            auc += prec * (rec - prev_rec)
            prev_rec = rec
    return points, round(auc, 4)


def sweep(features, truth, base_params, grid=None, min_recall=0.95):
    """阈值网格扫描。返回 (全部结果, 推荐参数与指标)。

    results: [{"params": {...}, "close": {...}, "comp": {...}}...] 按 F1 降序。
    """
    grid = grid or DEFAULT_GRID
    results = []
    for r_close in grid["r_close_m"]:
        for dur_close in grid["dur_close_min"]:
            for r_comp in grid["r_companion_m"]:
                for dur_comp in grid["dur_companion_min"]:
                    p = dict(base_params)
                    p.update(r_close_m=r_close, dur_close_min=dur_close,
                             r_companion_m=r_comp, dur_companion_min=dur_comp)
                    rows, _ = classify(features, p)
                    m = metrics_from_rows(rows, truth)
                    results.append({
                        "params": {"r_close_m": r_close, "dur_close_min": dur_close,
                                   "r_companion_m": r_comp, "dur_companion_min": dur_comp},
                        "close": m["close"], "comp": m["comp"],
                    })
    results.sort(key=lambda x: (-x["close"]["f1"], x["close"]["fp"]))

    ok = [r for r in results if r["close"]["recall"] >= min_recall]
    best = (ok or results)[0]
    return results, best


def build_calibration(features, truth, base_params, rows_scored, grid=None,
                      min_recall=0.95):
    """完整校准：扫描 + 前后对比 + PR 曲线。"""
    base_rows, _ = classify(features, base_params)
    before = metrics_from_rows(base_rows, truth)
    results, best = sweep(features, truth, base_params, grid, min_recall)

    after_params = dict(base_params)
    after_params.update(best["params"])
    after_rows, _ = classify(features, after_params)
    after = metrics_from_rows(after_rows, truth)
    points, auc = pr_curve(rows_scored, truth)

    flags = {"r_close_m": "--r-close", "dur_close_min": "--dur-close",
             "r_companion_m": "--r-companion", "dur_companion_min": "--dur-companion"}
    cmd = "python main.py demo " + " ".join(
        f"{flags[k]} {v:g}" for k, v in best["params"].items())
    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "min_recall": min_recall,
        "n_combos": len(results),
        "base_params": {k: base_params[k] for k in
                        ("r_close_m", "dur_close_min", "r_companion_m",
                         "dur_companion_min", "t_window_min", "period_min")},
        "before": before,
        "recommended": {"params": best["params"], "close": best["close"],
                        "comp": best["comp"]},
        "after": after,
        "command": cmd,
        "top": results[:10],
        "pr": {"auc": auc, "points": points},
    }


def write_calibration(outdir, calib):
    path = os.path.join(outdir, "calibration.json")
    calib = dict(calib)
    calib["before"] = {k: v for k, v in calib["before"].items() if k != "missed"}
    calib["after"] = {k: v for k, v in calib["after"].items() if k != "missed"}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(calib, f, ensure_ascii=False, indent=2)
    return path
