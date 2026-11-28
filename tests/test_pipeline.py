# -*- coding: utf-8 -*-
"""端到端迷你管线：模拟生成 → 排查 → 评分 → 网络 → 全套产物。"""
import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# run_pipeline 会向 stdout 打印中文；Windows 传统代码页(cp1252 等)管道下
# 会抛 UnicodeEncodeError（与 main._utf8_stdout 同一处理），测试直接调库
# 时在此兜底（CI 的 windows-latest 运行器即该场景）。
for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream and _stream.encoding and _stream.encoding.lower() not in ("utf-8", "utf8"):
            _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

from main import run_pipeline
from src import calibrate, datagen, network, report, scoring, tracing


class TestMiniPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data_dir = os.path.join(cls.tmp.name, "data")
        out_dir = os.path.join(cls.tmp.name, "out")
        meta = datagen.generate(data_dir, devices=60, days=2, seed=7)
        with open(meta["cases"], encoding="utf-8") as f:
            cj = json.load(f)
        base = datetime.strptime(cj["base_date"], "%Y-%m-%d %H:%M:%S")
        t0 = int((datetime.strptime(cj["infect_from"], "%Y-%m-%d %H:%M:%S") - base).total_seconds() // 60)
        t1 = int((datetime.strptime(cj["infect_to"], "%Y-%m-%d %H:%M:%S") - base).total_seconds() // 60)
        plans = {c["device_hash"]: (t0, t1) for c in cj["cases"]}
        meta.update(cases_info=cj["cases"], infect_from=cj["infect_from"],
                    infect_to=cj["infect_to"], confirm_ts=cj["confirm_ts"])
        trajs = tracing.load_signaling(meta["signaling"], base)
        rows = run_pipeline(out_dir, trajs, base, plans, meta, dict(tracing.DEFAULTS),
                            truth_path=meta["truth"])
        cls.out_dir, cls.rows, cls.meta = out_dir, rows, meta

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_outputs_exist(self):
        for name in ("screening_result.csv", "contact_events.csv", "report.md",
                     "tracing_map.svg", "network_edges.csv", "calibration.json",
                     "dashboard.html"):
            self.assertTrue(os.path.exists(os.path.join(self.out_dir, name)),
                            f"缺少产物 {name}")

    def test_screening_new_columns(self):
        with open(os.path.join(self.out_dir, "screening_result.csv"),
                  encoding="utf-8-sig") as f:
            header = next(csv.reader(f))
        for col in ("风险分(0-100)", "场景标签", "中位距离(米)", "近距样本占比"):
            self.assertIn(col, header)
        # 既有列序保持不变（前 13 列与 v1 一致）
        self.assertEqual(header[:4], ["序号", "设备标识(哈希)", "风险等级", "风险度"])

    def test_rows_scored_and_sorted(self):
        self.assertTrue(self.rows)
        order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
        keys = [(order[r["level"]], -r.get("score", 0)) for r in self.rows]
        self.assertEqual(keys, sorted(keys), "同级内应按风险分降序")
        for r in self.rows:
            self.assertGreaterEqual(r.get("score", 0), 0)
            self.assertLessEqual(r.get("score", 0), 100)

    def test_report_contains_sections(self):
        with open(os.path.join(self.out_dir, "report.md"), encoding="utf-8") as f:
            text = f.read()
        for sec in ("算法效果评估", "聚集性与传播网络", "分级核实工作曲线",
                    "接触时间分布", "风险评分"):
            self.assertIn(sec, text)

    def test_svg_map_wellformed(self):
        with open(os.path.join(self.out_dir, "tracing_map.svg"), encoding="utf-8") as f:
            svg = f.read()
        self.assertTrue(svg.startswith("<svg"))
        self.assertTrue(svg.rstrip().endswith("</svg>"))
        self.assertIn("病例传染期轨迹", svg)

    def test_dashboard_selfcontained(self):
        with open(os.path.join(self.out_dir, "dashboard.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("染疫接触排查指挥舱", html)
        self.assertNotIn("src=\"http", html, "自包含：不得引用外部资源")
        self.assertNotIn("__DATA__", html, "数据必须已注入")

    def test_calibration_recommendation_reproducible(self):
        with open(os.path.join(self.out_dir, "calibration.json"), encoding="utf-8") as f:
            calib = json.load(f)
        self.assertEqual(calib["n_combos"], 72)
        self.assertIn("after", calib)
        # 推荐参数重跑应能复现 after 指标
        base = datetime.strptime(
            json.load(open(self.meta["cases"], encoding="utf-8"))["base_date"],
            "%Y-%m-%d %H:%M:%S")
        trajs = tracing.load_signaling(self.meta["signaling"], base)
        trajs_m = tracing.to_meters(trajs, datagen.LON0, datagen.LAT0)
        cj = json.load(open(self.meta["cases"], encoding="utf-8"))
        t0 = int((datetime.strptime(cj["infect_from"], "%Y-%m-%d %H:%M:%S") - base).total_seconds() // 60)
        t1 = int((datetime.strptime(cj["infect_to"], "%Y-%m-%d %H:%M:%S") - base).total_seconds() // 60)
        plans = {c["device_hash"]: (t0, t1) for c in cj["cases"]}
        feats = tracing.trace_features(trajs_m, plans, dict(tracing.DEFAULTS))
        p = dict(tracing.DEFAULTS)
        p.update(calib["recommended"]["params"])
        rows, _ = tracing.classify(feats, p)
        truth = calibrate.load_truth(self.meta["truth"])
        m = calibrate.metrics_from_rows(rows, truth)
        self.assertAlmostEqual(m["close"]["f1"], calib["after"]["close"]["f1"], places=3)

    def test_truth_consistency(self):
        # 真值口径：模拟场景刻意构造的接触场景应有真密接
        with open(self.meta["truth"], encoding="utf-8-sig") as f:
            truth = list(csv.DictReader(f))
        n_true = sum(int(r["true_close"]) for r in truth)
        self.assertGreater(n_true, 0, "模拟场景应产生真密接标签")


if __name__ == "__main__":
    unittest.main()
