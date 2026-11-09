# -*- coding: utf-8 -*-
"""接触网络与聚集性疫情识别。

把"病例点检索"推广为"任意重点设备点检索"，在既有时空索引上构建：

  病例接触边   病例 ↔ 接触设备（来自排查特征 per_case，权重=共处时长）
  同处边       密接者 ↔ 同场人员（网格索引检索共处证据）
  二代接触线索 与密接者共处、但未被病例排查直接命中的人员
               （信号漏采或接触时段错开，需二次排查补全）
  聚集簇       同处边按"共处 ≥ dur_close"过滤后做连通分量，
               识别商场/办公室等聚集性疫情场景
  传播风险节点 度与强度（累计共处时长）双指标排序，提示超级传播风险

规模控制：只对"重点设备"（密接优先 + 高分伴随，默认前 150 台）做
同处检索；点数按步长抽样限制在每设备 ~240 点，保持秒级完成。
"""
import csv
import math
import os
from collections import defaultdict

from .tracing import _union_blocks, blocks_minutes


def _query_copresence(trajs_m, index, params, focus_devs, features, case_set,
                      max_points=240):
    """重点设备轨迹点 → 同场伙伴共处证据。

    返回 {(dev_a, dev_b): [(t_mid, dist, x_mid, y_mid), ...]}，dev_a < dev_b
    去重，伙伴须为非病例设备；|Δt| ≤ 时间窗 且 距离 ≤ 伴随半径才记为同处，
    (x_mid, y_mid) 为共处中点坐标（供聚集簇网格标注）。
    """
    p = params
    R = p["r_general_m"]
    TW = int(p["t_window_min"])
    r_pair = p["r_companion_m"]
    pair_samples = defaultdict(list)
    for dev in focus_devs:
        pts = trajs_m.get(dev, ())
        f = features.get(dev)
        if f is None:
            continue
        # 只检索接触窗口附近的轨迹（±60 分钟），限制点数
        window = [(t, x, y) for t, x, y in pts
                  if f.first_t - 60 <= t <= f.last_t + 60]
        if len(window) > max_points:
            step = len(window) / max_points
            window = [window[int(i * step)] for i in range(max_points)]
        for t, x, y in window:
            s0 = t // TW
            cx, cy = int(x // R), int(y // R)
            for s in (s0 - 1, s0, s0 + 1):
                slot = index.get(s)
                if not slot:
                    continue
                for gx in (cx - 1, cx, cx + 1):
                    for gy in (cy - 1, cy, cy + 1):
                        for od, td, xd, yd in slot.get((gx, gy), ()):
                            if od == dev or od in case_set:
                                continue
                            dt = abs(td - t)
                            if dt > TW:
                                continue
                            dist = math.hypot(xd - x, yd - y)
                            if dist <= r_pair:
                                key = (dev, od) if dev < od else (od, dev)
                                pair_samples[key].append(((t + td) / 2.0, dist,
                                                           (x + xd) / 2.0, (y + yd) / 2.0))
    return pair_samples


def build_network(trajs_m, case_plans, features, rows, params,
                  index=None, max_focus=150, max_edges=4000):
    """构建接触网络。rows 需已含 level/score（enrich_rows 之后调用）。"""
    from .tracing import build_index
    p = dict(params)
    period = p["period_min"]
    case_set = set(case_plans)
    if index is None:
        index = build_index(trajs_m, case_set, p)

    # ---- 重点设备：密接全量（封顶），其次按分补足 ----
    order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
    cand = sorted(rows, key=lambda r: (order.get(r["level"], 3),
                                       -r.get("score", 0), -r["duration_min"]))
    focus = [r["device_hash"] for r in cand[:max_focus]]

    # ---- 病例接触边（来自特征）----
    case_edges = []
    for dev, f in features.items():
        for case, info in f.per_case.items():
            case_edges.append({"case": case, "dev": dev, "dur": info["dur"],
                               "dist": round(info["min_dist"])})
    case_edges.sort(key=lambda e: -e["dur"])

    # ---- 同处边 + 二代线索 ----
    pair_samples = _query_copresence(trajs_m, index, p, focus, features, case_set)
    dev_edges, secondary = [], []
    for (a, b), samples in pair_samples.items():
        dur = blocks_minutes(_union_blocks([s[0] for s in samples], period))
        if dur < 5:
            continue
        dist = round(min(s[1] for s in samples))
        a_known, b_known = a in features, b in features
        if a_known and b_known:
            dev_edges.append({"a": a, "b": b, "dur": dur, "dist": dist})
        else:
            # 一端未被病例排查命中 → 二代接触线索（经由已知的密接/伴随者）
            via, unknown = (a, b) if a_known else (b, a)
            if via in set(focus):
                secondary.append({"dev": unknown, "via": via, "dur": dur, "dist": dist})
    dev_edges.sort(key=lambda e: -e["dur"])
    focus_set = set(focus)
    secondary_agg = {}
    for s in sorted(secondary, key=lambda s: -s["dur"]):
        cur = secondary_agg.get(s["dev"])
        if cur is None or s["dur"] > cur["dur"]:
            secondary_agg[s["dev"]] = s
    secondary = sorted(secondary_agg.values(), key=lambda s: -s["dur"])[:200]
    dev_edges = dev_edges[:max_edges]

    # ---- 聚集簇：病例锚定的共现场景 ----
    # 聚集性疫情的流行病学定义是"病例在场的共现场景"（商场/办公室/车厢）。
    # 以（天, 网格）为场景键，样本按**共处中点**所在格归属（若按病例所在
    # 格归属，1.5km 接触半径会把邻格人群全部吸进病例所在格）；成员为
    # 在该场景与病例共处 ≥ dur_companion 的设备。
    scenes = defaultdict(lambda: defaultdict(list))    # (day, cell) -> dev -> samples
    for dev, f in features.items():
        for t, dist, case, xc, yc, xd, yd in f.samples:
            if dist > p["r_companion_m"]:              # 聚集=同场所近距共处，
                continue                               # 泛化排查圈(1.5km)的远环不算
            mx, my = (xc + xd) / 2.0, (yc + yd) / 2.0
            key = (int(t // 1440), (int(mx // p["r_companion_m"]), int(my // p["r_companion_m"])))
            scenes[key][dev].append((t, dist))
    clusters = []
    for (day, cell), members_map in scenes.items():
        members, durs = [], []
        t_from, t_to = None, None
        for dev, samples in members_map.items():
            dur = blocks_minutes(_union_blocks([s[0] for s in samples], period))
            if dur < p["dur_companion_min"]:
                continue
            members.append(dev)
            durs.append(dur)
            for t, _ in samples:
                t_from = t if t_from is None else min(t_from, t)
                t_to = t if t_to is None else max(t_to, t)
        if len(members) < 3:
            continue
        via_cases = sorted({c[-4:] for d in members for c in features[d].per_case})
        clusters.append({"members": sorted(members), "size": len(members),
                         "via_cases": ",".join(via_cases),
                         "cell": "网格(%d,%d)" % cell,
                         "day": day,
                         "t_from": int(t_from), "t_to": int(t_to),
                         "total_dur": sum(durs),
                         "avg_dur": round(sum(durs) / len(durs))})
    clusters.sort(key=lambda c: (-c["size"], -c["avg_dur"]))

    # ---- 传播风险节点：度与强度 ----
    strength = defaultdict(float)
    degree = defaultdict(int)
    for e in case_edges:
        strength[e["dev"]] += e["dur"]
        degree[e["dev"]] += 1
    for e in dev_edges:
        strength[e["a"]] += e["dur"]
        strength[e["b"]] += e["dur"]
        degree[e["a"]] += 1
        degree[e["b"]] += 1
    top_nodes = sorted(({"dev": d, "strength": round(v), "degree": degree[d]}
                        for d, v in strength.items()),
                       key=lambda n: (-n["strength"], -n["degree"]))[:30]

    return {
        "case_edges": case_edges, "dev_edges": dev_edges, "secondary": secondary,
        "clusters": clusters, "top_nodes": top_nodes, "focus": focus,
        "stats": {"focus": len(focus), "dev_edges": len(dev_edges),
                  "secondary": len(secondary), "clusters": len(clusters)},
    }


def write_edges(outdir, net, base, limit=5000):
    """接触网络边表 -> network_edges.csv。"""
    path = os.path.join(outdir, "network_edges.csv")
    rows = []
    for e in net["case_edges"]:
        rows.append(("病例接触", e["case"], e["dev"], e["case"][-4:],
                     e["dur"], e["dist"]))
    for e in net["dev_edges"]:
        rows.append(("同处关联", e["a"], e["b"], "", e["dur"], e["dist"]))
    for s in net["secondary"]:
        rows.append(("二代接触线索", s["via"], s["dev"], s["via"][-4:],
                     s["dur"], s["dist"]))
    prio = {"病例接触": 0, "同处关联": 1, "二代接触线索": 2}
    rows.sort(key=lambda r: (prio[r[0]], -r[4]))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["类型", "设备A", "设备B", "关联病例/经由(尾号)",
                    "共处时长(分钟)", "最近距离(米)"])
        for r in rows[:limit]:
            w.writerow(r)
    return path
