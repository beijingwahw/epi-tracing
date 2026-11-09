# -*- coding: utf-8 -*-
"""风险评分：单调性 / 有界 / 夜间折扣 / 共行检测 / 行 enrichment。"""
import unittest
from datetime import datetime

from src import scoring
from src.scoring import SCORE_DEFAULTS, enrich_rows, score_features
from src.tracing import DEFAULTS, DeviceFeatures


def mk_features(samples_by_dev, params=None):
    p = dict(DEFAULTS)
    p.update(params or {})
    return {d: DeviceFeatures(s, p) for d, s in samples_by_dev.items()}


def sample(t, dist, case="case" + "0" * 12, xc=0.0, yc=0.0, xd=None, yd=0.0):
    if xd is None:
        xd = dist
    return (t, dist, case, xc, yc, xd, yd)


BASE = datetime(2026, 10, 9)          # 周五 00:00


class TestScore(unittest.TestCase):
    def test_bounds_and_monotone_duration(self):
        short = mk_features({"a": [sample(t, 100) for t in range(600, 660, 15)]})
        long_ = mk_features({"a": [sample(t, 100) for t in range(600, 900, 15)]})
        s1 = score_features(short, BASE, DEFAULTS)["a"]["score"]
        s2 = score_features(long_, BASE, DEFAULTS)["a"]["score"]
        self.assertGreaterEqual(s1, 0.0)
        self.assertLessEqual(s2, 100.0)
        self.assertGreater(s2, s1, "同距离下更长共处应得更高分")

    def test_monotone_proximity(self):
        near = mk_features({"a": [sample(t, 80) for t in range(600, 720, 15)]})
        far = mk_features({"a": [sample(t, 400) for t in range(600, 720, 15)]})
        s1 = score_features(near, BASE, DEFAULTS)["a"]["score"]
        s2 = score_features(far, BASE, DEFAULTS)["a"]["score"]
        self.assertGreater(s1, s2, "同时长下更近应得更高分")

    def test_night_discount(self):
        night = mk_features({"a": [sample(t, 100) for t in range(90, 150, 15)]})   # 01:30-02:30
        day = mk_features({"a": [sample(t, 100) for t in range(840, 900, 15)]})   # 14:00-15:00
        sp = dict(SCORE_DEFAULTS)
        s1 = score_features(night, BASE, DEFAULTS, sp)["a"]["score"]
        s2 = score_features(day, BASE, DEFAULTS, sp)["a"]["score"]
        self.assertGreater(s2, s1, "夜间同站驻留应被折扣")

    def test_near_share_discount(self):
        # 同样剂量，近距样本占比高者分数更高（接近证据）
        rich = mk_features({"a": [sample(t, 60) for t in range(600, 720, 15)]})
        poor = mk_features({"a": [sample(t, 280) for t in range(600, 720, 15)]})
        s1 = score_features(rich, BASE, DEFAULTS)["a"]["score"]
        s2 = score_features(poor, BASE, DEFAULTS)["a"]["score"]
        self.assertGreater(s1, s2)

    def test_cotravel_detected(self):
        # 病例与设备同向同幅位移（100m/min ≈ 1.67m/s > 阈值 1m/s）
        case_pts = [(0, 0.0, 0.0), (15, 1500.0, 0.0), (30, 3000.0, 0.0), (45, 4500.0, 0.0)]
        dev_samples = [sample(t, 50.0, xc=x, xd=x + 50.0)
                       for t, x, _ in case_pts]
        feats = mk_features({"d": dev_samples})
        out = score_features(feats, BASE, DEFAULTS)["d"]
        self.assertGreaterEqual(out["cotrav_pairs"], 2)
        self.assertEqual(out["scene"], "共行接触")

    def test_cotravel_rejects_codwell(self):
        # 双方都静止 → 不判共行
        feats = mk_features({"d": [sample(t, 100.0, xc=0.0, xd=100.0)
                                   for t in range(600, 720, 15)]})
        out = score_features(feats, BASE, DEFAULTS)["d"]
        self.assertEqual(out["cotrav_pairs"], 0)
        self.assertNotEqual(out["scene"], "共行接触")


class TestEnrich(unittest.TestCase):
    def test_enrich_sort_and_fields(self):
        feats = mk_features({
            "a": [sample(t, 100) for t in range(600, 720, 15)],
            "b": [sample(t, 120) for t in range(600, 900, 15)],
            "c": [sample(t, 1400) for t in [600]],
        })
        rows = [
            {"device_hash": "a", "level": "密切接触者", "risk": "高", "duration_min": 60,
             "min_dist_m": 100, "avg_dist_m": 100, "first_t": 600, "last_t": 705,
             "n_samples": 5, "areas": "", "touched_cases": "", "advice": ""},
            {"device_hash": "b", "level": "密切接触者", "risk": "高", "duration_min": 165,
             "min_dist_m": 120, "avg_dist_m": 120, "first_t": 600, "last_t": 885,
             "n_samples": 12, "areas": "", "touched_cases": "", "advice": ""},
            {"device_hash": "c", "level": "一般接触者", "risk": "低", "duration_min": 8,
             "min_dist_m": 1400, "avg_dist_m": 1400, "first_t": 600, "last_t": 600,
             "n_samples": 1, "areas": "", "touched_cases": "", "advice": ""},
        ]
        scores = score_features(feats, BASE, DEFAULTS)
        enrich_rows(rows, feats, scores)
        for r in rows:
            self.assertIn("score", r)
            self.assertIn("scene", r)
            self.assertIn("median_dist_m", r)
            self.assertIn("frac_near", r)
        # 同级内按分数降序：a(60min@100m, near_share=1) 应排在
        # b(165min@120m, near_share=0) 之前——接近证据权重高于时长剂量
        self.assertEqual(rows[0]["device_hash"], "a")
        self.assertEqual(rows[1]["device_hash"], "b")
        self.assertEqual(rows[-1]["device_hash"], "c")


if __name__ == "__main__":
    unittest.main()
