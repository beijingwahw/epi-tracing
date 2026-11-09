# -*- coding: utf-8 -*-
"""评估指标 / PR 曲线 / 阈值扫描与推荐。"""
import json
import os
import tempfile
import unittest

from src.calibrate import (build_calibration, load_truth, metrics_from_rows,
                           pr_curve, sweep, write_calibration)
from src.tracing import DEFAULTS, classify, trace_features


def row(dev, level, score=0.0):
    return {"device_hash": dev, "level": level, "score": score}


class TestMetrics(unittest.TestCase):
    def test_perfect(self):
        rows = [row("a", "密切接触者"), row("b", "时空伴随者")]
        m = metrics_from_rows(rows, {"a": 1, "b": 1, "z": 1})
        self.assertEqual(m["close"]["tp"], 1)
        self.assertEqual(m["close"]["fn"], 2)
        self.assertEqual(m["comp"]["tp"], 2)
        self.assertAlmostEqual(m["comp"]["recall"], 2 / 3, places=3)   # z 未被筛查命中
        self.assertIn("z", m["missed"])

    def test_counts(self):
        rows = [row("a", "密切接触者"), row("b", "密切接触者"), row("c", "一般接触者")]
        m = metrics_from_rows(rows, {"a": 1})
        self.assertEqual(m["close"]["fp"], 1)
        self.assertAlmostEqual(m["close"]["precision"], 0.5)
        self.assertAlmostEqual(m["close"]["recall"], 1.0)


class TestPRCurve(unittest.TestCase):
    def test_ideal_ranking(self):
        rows = [row("a", "密切接触者", 99), row("b", "密切接触者", 90),
                row("c", "时空伴随者", 50)]
        pts, auc = pr_curve(rows, {"a": 1, "b": 1})
        self.assertGreater(auc, 0.99)
        self.assertTrue(pts)

    def test_bounds(self):
        rows = [row("a", "密切接触者", 10), row("b", "时空伴随者", 5)]
        pts, auc = pr_curve(rows, {"a": 1})
        self.assertEqual(len(pts), 2)
        self.assertLessEqual(auc, 1.0)


class TestSweep(unittest.TestCase):
    def _scenario(self):
        # case 静止；dev1 于 100m 共处 3h（真密接）；dev2 于 1300m 共处（远环）
        case = "c" * 16
        trajs = {
            case: [(t, 0.0, 0.0) for t in range(500, 701, 15)],
            ("1" * 16): [(t, 100.0, 0.0) for t in range(500, 701, 15)],
            ("2" * 16): [(t, 1300.0, 0.0) for t in range(500, 701, 15)],
        }
        plans = {case: (500, 700)}
        features = trace_features(trajs, plans, DEFAULTS)
        return features, {("1" * 16): 1, ("2" * 16): 0}

    def test_sweep_finds_planted_best(self):
        features, truth = self._scenario()
        results, best = sweep(features, truth, dict(DEFAULTS))
        self.assertEqual(len(results), 72)
        # 推荐参数应把 dev1 判密接、dev2 不判密接
        p = dict(DEFAULTS)
        p.update(best["params"])
        rows, _ = classify(features, p)
        lv = {r["device_hash"]: r["level"] for r in rows}
        self.assertEqual(lv["1" * 16], "密切接触者")
        self.assertEqual(best["close"]["precision"], 1.0)
        self.assertEqual(best["close"]["recall"], 1.0)

    def test_build_calibration_roundtrip(self):
        features, truth = self._scenario()
        rows, _ = classify(features, DEFAULTS)
        for r in rows:
            r["score"] = 100.0 if r["level"] == "密切接触者" else 10.0
        calib = build_calibration(features, truth, dict(DEFAULTS), rows)
        self.assertEqual(calib["n_combos"], 72)
        self.assertIn("--r-close", calib["command"])
        with tempfile.TemporaryDirectory() as td:
            path = write_calibration(td, calib)
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertIn("recommended", loaded)
            self.assertIn("pr", loaded)


class TestLoadTruth(unittest.TestCase):
    def test_load(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         encoding="utf-8-sig", newline="") as f:
            f.write("device_hash,min_true_dist_m,close_samples,true_close\r\n")
            f.write("a,50,5,1\r\nb,900,0,0\r\n")
            path = f.name
        try:
            self.assertEqual(load_truth(path), {"a": 1, "b": 0})
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
