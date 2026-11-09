# -*- coding: utf-8 -*-
"""核心引擎：区间并集 / 时空索引 / 就近配对 / 特征档位 / 分级判定。"""
import unittest

from src.tracing import (DEFAULTS, RADIUS_BINS, DeviceFeatures, _union_blocks,
                         blocks_minutes, build_index, classify, trace,
                         trace_features)


def feats_from(samples, params=None):
    p = dict(DEFAULTS)
    p.update(params or {})
    return DeviceFeatures(samples, p)


class TestUnionBlocks(unittest.TestCase):
    def test_chain(self):
        # 连续样本 15 分钟间隔 → 并成一块，时长=跨度
        bl = _union_blocks([100, 115, 130], 15.0)
        self.assertEqual(len(bl), 1)
        self.assertAlmostEqual(bl[0][1] - bl[0][0], 45.0)   # 130-100 + 15

    def test_gap_split(self):
        # 间隔超过一个周期 → 断开
        bl = _union_blocks([100, 200], 15.0)
        self.assertEqual(len(bl), 2)

    def test_isolated_half(self):
        # 单样本孤立块按半个周期计（v2 收紧，v1 为全周期）
        bl = _union_blocks([100], 15.0)
        self.assertAlmostEqual(bl[0][1] - bl[0][0], 7.5)

    def test_sorted_input_not_required(self):
        self.assertEqual(_union_blocks([130, 100, 115], 15.0),
                         _union_blocks([100, 115, 130], 15.0))


class TestFeatures(unittest.TestCase):
    def _samples(self, dists_times):
        return [(t, d, "case0000000001", 0.0, 0.0, d, 0.0)
                for d, t in dists_times]

    def test_bins_monotone(self):
        f = feats_from(self._samples([(50, 100), (150, 115), (900, 130), (1400, 145)]))
        durs = [f.durs[r] for r in RADIUS_BINS]
        self.assertEqual(durs, sorted(durs), "档位时长应随半径单调不减")

    def test_dist_stats(self):
        f = feats_from(self._samples([(100, 100), (300, 115), (500, 130)]))
        self.assertEqual(f.min_dist, 100)
        self.assertEqual(f.median_dist, 300)
        self.assertAlmostEqual(f.avg_dist, 300.0, places=6)
        self.assertAlmostEqual(f.frac_near, 1 / 3, places=6)

    def test_duration_at_offbin(self):
        f = feats_from(self._samples([(250, 100), (250, 115), (250, 130)]))
        self.assertEqual(f.duration_at(300.0, 15.0), f.durs[300.0])
        self.assertGreaterEqual(f.duration_at(260.0, 15.0), 0)

    def test_per_case(self):
        f = feats_from(self._samples([(50, 100), (150, 115)]))
        self.assertIn("case0000000001", f.per_case)
        self.assertEqual(f.per_case["case0000000001"]["n"], 2)


class TestTraceEngine(unittest.TestCase):
    def test_pairing_nearest_and_unique(self):
        # 病例静止在原点；设备 200m 处每 15 分钟上报 → 每个病例点恰好配对一次
        case = "c" * 16
        dev = "d" * 16
        trajs = {case: [(t, 0.0, 0.0) for t in range(0, 96, 15)],
                 dev: [(t, 200.0, 0.0) for t in range(0, 96, 15)]}
        features = trace_features(trajs, {case: (0, 95)})
        self.assertIn(dev, features)
        self.assertEqual(len(features[dev].samples), 7)   # range(0,96,15) → 0..90 共 7 点
        self.assertEqual(features[dev].min_dist, 200.0)

    def test_window_filter(self):
        case, dev = "c" * 16, "d" * 16
        trajs = {case: [(t, 0.0, 0.0) for t in range(0, 96, 15)],
                 dev: [(t, 100.0, 0.0) for t in range(0, 96, 15)]}
        features = trace_features(trajs, {case: (20, 50)})   # 传染期只覆盖 30/45
        self.assertEqual(len(features[dev].samples), 2)

    def test_case_excluded_from_index(self):
        case, dev = "c" * 16, "d" * 16
        trajs = {case: [(0, 0.0, 0.0)], dev: [(0, 50.0, 0.0)]}
        idx = build_index(trajs, {case})
        self.assertFalse(any(d == case for slot in idx.values()
                             for lst in slot.values() for d, *_ in lst))

    def test_classify_levels(self):
        # 构造三个设备：近而久 / 中距 / 远距
        case = "c" * 16
        mk = lambda d, ts: [(t, d, case, 0.0, 0.0, d, 0.0) for t in ts]
        near = feats_from(mk(100, range(0, 120, 15)))       # 2h @100m
        mid = feats_from(mk(500, range(0, 120, 15)))        # 2h @500m
        far = feats_from(mk(1400, [60]))                    # 单点 @1400m
        rows, _ = classify({"n" * 16: near, "m" * 16: mid, "f" * 16: far})
        lv = {r["device_hash"]: r["level"] for r in rows}
        self.assertEqual(lv["n" * 16], "密切接触者")
        self.assertEqual(lv["m" * 16], "时空伴随者")
        self.assertEqual(lv["f" * 16], "一般接触者")

    def test_trace_compat(self):
        case, dev = "c" * 16, "d" * 16
        trajs = {case: [(t, 0.0, 0.0) for t in range(0, 60, 15)],
                 dev: [(t, 150.0, 0.0) for t in range(0, 60, 15)]}
        rows, contacts = trace(trajs, {case: (0, 59)})
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(contacts[dev][0]), 7)          # 7 元组(含双方坐标)


if __name__ == "__main__":
    unittest.main()
