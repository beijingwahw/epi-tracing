# -*- coding: utf-8 -*-
"""接触网络：聚集簇 / 二代接触 / 边表输出。"""
import csv
import os
import tempfile
import unittest

from src import network
from src.tracing import DEFAULTS, classify, trace_features


def build(case_trajs, dev_trajs, plans, params=None):
    p = dict(DEFAULTS)
    p.update(params or {})
    trajs_m = dict(case_trajs)
    trajs_m.update(dev_trajs)
    features = trace_features(trajs_m, plans, p)
    rows, _ = classify(features, p)
    # 简化：直接以 classify 行充当已 enrich 的 rows（补 score 键）
    for r in rows:
        r["score"] = 100 if r["level"] == "密切接触者" else 50
    net = network.build_network(trajs_m, plans, features, rows, p)
    return features, rows, net


class TestNetwork(unittest.TestCase):
    def test_cluster_found(self):
        case = "c" * 16
        plans = {case: (500, 700)}
        dev_trajs = {}
        for i, d in enumerate(("a" * 16, "b" * 16, "e" * 16, "f" * 16)):
            dev_trajs[d] = [(t, 40.0 + i * 30, 0.0) for t in range(500, 701, 15)]
        case_trajs = {case: [(t, 0.0, 0.0) for t in range(500, 701, 15)]}
        features, rows, net = build(case_trajs, dev_trajs, plans)
        self.assertEqual(len(rows), 4)
        clusters = net["clusters"]
        self.assertTrue(clusters, "4 人与病例同格共处 3h 应形成聚集簇")
        self.assertGreaterEqual(clusters[0]["size"], 3)
        self.assertEqual(clusters[0]["day"], 0)

    def test_secondary_contact(self):
        # F 白天在病例旁（密接），晚间回家；E 是 F 的晚间邻居但从未接近病例
        case, f, e = "c" * 16, "f" * 16, "e" * 16
        plans = {case: (500, 700)}
        case_trajs = {case: [(t, 0.0, 0.0) for t in range(500, 701, 15)]}
        f_pts = [(t, 200.0, 0.0) for t in range(500, 701, 15)] + \
                [(t, 4000.0, 0.0) for t in range(1200, 1401, 15)]
        e_pts = [(t, 4100.0, 0.0) for t in range(1200, 1401, 15)]
        _, rows, net = build(case_trajs, {f: f_pts, e: e_pts}, plans)
        lv = {r["device_hash"]: r["level"] for r in rows}
        self.assertEqual(lv[f], "密切接触者")
        self.assertNotIn(e, lv, "E 未接近病例，不应被直接排查命中")
        sec = {s["dev"] for s in net["secondary"]}
        self.assertIn(e, sec, "E 应作为二代接触线索（经由 F）出现")
        via = next(s for s in net["secondary"] if s["dev"] == e)
        self.assertEqual(via["via"], f)

    def test_write_edges(self):
        case = "c" * 16
        plans = {case: (500, 700)}
        dev_trajs = {("a" * 16): [(t, 50.0, 0.0) for t in range(500, 701, 15)],
                     ("b" * 16): [(t, 80.0, 0.0) for t in range(500, 701, 15)],
                     ("d" * 16): [(t, 100.0, 0.0) for t in range(500, 701, 15)]}
        _, _, net = build({case: [(t, 0.0, 0.0) for t in range(500, 701, 15)]},
                          dev_trajs, plans)
        with tempfile.TemporaryDirectory() as td:
            path = network.write_edges(td, net, None)
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8-sig") as fh:
                rd = list(csv.DictReader(fh))
            self.assertTrue(rd)
            types = {r["类型"] for r in rd}
            self.assertIn("病例接触", types)
            self.assertIn("同处关联", types)


if __name__ == "__main__":
    unittest.main()
