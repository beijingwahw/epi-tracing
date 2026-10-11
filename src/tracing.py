# -*- coding: utf-8 -*-
"""时空交集（时空伴随）排查核心算法。

原理：将全部设备信令按"时间片 x 空间网格"建立索引；对每名确诊病例
传染期内的每一个信令位置点，检索其时空邻域内的其他设备位置点，
凡满足 |Δt| ≤ 时间窗 且 空间距离 ≤ 排查半径 的记为一次"接触样本"
（每个病例点对每台设备只取时间上最接近的一条上报配对）；
再把接触样本按上报周期折算为共处时段（区间并集），
且各等级只统计本等级判定半径内的样本时长，据此进行风险分级：
    密切接触者（高风险）：最近距离 ≤ r_close 且 累计共处 ≥ dur_close
    时空伴随者（中风险）：最近距离 ≤ r_companion 且 累计共处 ≥ dur_companion
    一般接触者（低风险）：排查半径内出现过接触样本
"""
import csv
import gzip
import math
from collections import defaultdict
from datetime import datetime

DEFAULTS = {
    "t_window_min": 15.0,        # 时空耦合时间窗（分钟，约 1 倍上报周期，就近样本配对）
    "r_general_m": 1500.0,       # 一般接触排查半径（米）
    "r_companion_m": 800.0,      # 时空伴随判定半径（米）
    "r_close_m": 300.0,          # 密接判定半径（米，受基站定位精度约束）
    "dur_close_min": 30.0,       # 密接最短累计共处时长（分钟）
    "dur_companion_min": 10.0,   # 伴随最短累计共处时长（分钟）
    "period_min": 15.0,          # 信令上报周期（把接触样本折算成共处时长）
}

LEVELS = {
    "密切接触者": {"risk": "高", "advice": "立即转运至集中隔离点单间隔离，24小时内完成首次核酸检测"},
    "时空伴随者": {"risk": "中", "advice": "居家健康监测，避免外出，尽快完成核酸检测（三天两检）"},
    "一般接触者": {"risk": "低", "advice": "自我健康监测14天，出现发热等症状及时就医并向社区报备"},
}


def _open(path):
    if path.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", newline="")
    return open(path, "r", encoding="utf-8", newline="")


def load_signaling(path, base_date):
    """读取信令文件 -> {device_hash: [(t分钟, lon, lat), ...]}，按时间升序。"""
    trajs = defaultdict(list)
    with _open(path) as f:
        rd = csv.DictReader(f)
        for row in rd:
            dt = datetime.strptime(row["ts"], "%Y-%m-%d %H:%M:%S")
            t = int((dt - base_date).total_seconds() // 60)
            trajs[row["device_hash"]].append((t, float(row["lon"]), float(row["lat"])))
    for pts in trajs.values():
        pts.sort(key=lambda p: p[0])
    return dict(trajs)


def to_meters(trajs, lon0, lat0):
    """经纬度轨迹转为以 (lon0, lat0) 为原点的局部米制坐标。"""
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110540.0
    return {d: [(t, (lo - lon0) * kx, (la - lat0) * ky) for t, lo, la in pts]
            for d, pts in trajs.items()}


def trace(trajs_m, case_plans, params=None):
    """执行排查。

    trajs_m      : {device_hash: [(t, x米, y米), ...]}（load_signaling + to_meters 的结果）
    case_plans   : {device_hash: (t_from, t_to)} 各病例的传染期窗口（分钟）
    返回 (rows, contacts)：
      rows     - 每个风险设备的汇总记录（已按风险/共处时长排序）
      contacts - {device_hash: [(t, dist, case_hash, x, y), ...]} 接触样本明细
    """
    p = dict(DEFAULTS)
    p.update(params or {})
    R = p["r_general_m"]
    TW = int(p["t_window_min"])
    half = p["period_min"] / 2.0
    cs = R                                   # 网格边长 = 排查半径, 3x3 邻域即覆盖判定范围

    cases = set(case_plans)

    # 1) 时间分桶 x 空间网格 索引（只索引非病例设备）
    index = defaultdict(lambda: defaultdict(list))   # slot -> cell -> [(dev, t, x, y)]
    for d, pts in trajs_m.items():
        if d in cases:
            continue
        for t, x, y in pts:
            index[t // TW][(int(x // cs), int(y // cs))].append((d, t, x, y))

    # 2) 病例轨迹点逐点检索时空邻域
    #    就近样本配对：每个病例点对每台设备只取时间上最接近的一条上报，
    #    避免一个时间窗内多条样本重复配对导致共处时长被夸大。
    contacts = defaultdict(list)                     # dev -> [(t, dist, case, x, y)]
    for case, (t0, t1) in case_plans.items():
        for t, x, y in trajs_m.get(case, ()):
            if not (t0 <= t <= t1):
                continue
            s0 = t // TW
            cx, cy = int(x // cs), int(y // cs)
            best = {}                               # dev -> (|Δt|, t_mid, dist)
            for s in (s0 - 1, s0, s0 + 1):
                slot = index.get(s)
                if not slot:
                    continue
                for gx in (cx - 1, cx, cx + 1):
                    for gy in (cy - 1, cy, cy + 1):
                        for dev, td, xd, yd in slot.get((gx, gy), ()):
                            dt = abs(td - t)
                            if dt <= TW:
                                dist = math.hypot(xd - x, yd - y)
                                if dist <= R:
                                    cur = best.get(dev)
                                    if cur is None or (dt, dist) < (cur[0], cur[1]):
                                        best[dev] = (dt, (t + td) / 2.0, dist)
            for dev, (_, ts, dist) in best.items():
                contacts[dev].append((ts, dist, case, x, y))

    # 3) 汇总与风险分级
    #    各等级的"累计共处时长"只统计该等级判定半径内的接触样本，
    #    避免把 merely 同城邻域（如 1.5km 泛化圈）的样本算进密接时长。
    def _union_dur(ts_list, half):
        total, cur_s, cur_e = 0.0, None, None
        for ts in sorted(ts_list):
            s, e = ts - half, ts + half
            if cur_s is None:
                cur_s, cur_e = s, e
            elif s <= cur_e:
                cur_e = max(cur_e, e)
            else:
                total += cur_e - cur_s
                cur_s, cur_e = s, e
        if cur_e is not None:
            total += cur_e - cur_s
        return round(total)

    rows = []
    for dev, samples in contacts.items():
        dists = [s[1] for s in samples]
        mind = min(dists)
        avgd = sum(dists) / len(dists)
        dur_close = _union_dur([s[0] for s in samples if s[1] <= p["r_close_m"]], half)
        dur_comp = _union_dur([s[0] for s in samples if s[1] <= p["r_companion_m"]], half)
        dur_all = _union_dur([s[0] for s in samples], half)

        # 主要接触区域（800m 栅格）
        area_cnt = defaultdict(int)
        for _, _, _, ax, ay in samples:
            area_cnt[(int(ax // p["r_companion_m"]), int(ay // p["r_companion_m"]))] += 1
        top_areas = sorted(area_cnt.items(), key=lambda kv: -kv[1])[:3]
        area_str = "; ".join(f"栅格({gx},{gy})" for (gx, gy), _ in top_areas)
        touched_cases = sorted({s[2][-4:] for s in samples})

        if mind <= p["r_close_m"] and dur_close >= p["dur_close_min"]:
            level, dur = "密切接触者", dur_close
        elif mind <= p["r_companion_m"] and dur_comp >= p["dur_companion_min"]:
            level, dur = "时空伴随者", dur_comp
        else:
            level, dur = "一般接触者", dur_all

        rows.append({
            "device_hash": dev,
            "level": level,
            "risk": LEVELS[level]["risk"],
            "duration_min": dur,
            "min_dist_m": round(mind),
            "avg_dist_m": round(avgd),
            "first_t": int(min(s[0] for s in samples)),
            "last_t": int(max(s[0] for s in samples)),
            "n_samples": len(samples),
            "areas": area_str,
            "touched_cases": ",".join(touched_cases),
            "advice": LEVELS[level]["advice"],
        })

    order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
    rows.sort(key=lambda r: (order[r["level"]], -r["duration_min"], r["min_dist_m"]))
    return rows, contacts
