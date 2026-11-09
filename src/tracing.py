# -*- coding: utf-8 -*-
"""时空交集（时空伴随）排查核心算法 v2：特征提取与分级判定解耦。

架构（v2 进化点）：
    build_index()      时空索引构建（时间片 x 空间网格），病例/网络排查共用
    trace_features()   特征提取（昂贵，全网只算一次）：
                       逐病例点检索时空邻域，就近样本配对得到"接触样本"，
                       再对每台设备预聚合多半径档位的共处时长与距离分布；
    classify()         分级判定（廉价，毫秒级）：
                       在特征之上套用阈值判定三级风险，可被校准器秒级反复调用。

原理：将全部设备信令按"时间片 x 空间网格"建立索引；对每名确诊病例
传染期内的每一个信令位置点，检索其时空邻域内的其他设备位置点，
凡满足 |Δt| ≤ 时间窗 且 空间距离 ≤ 排查半径 的记为一次"接触样本"
（每个病例点对每台设备只取时间上最接近的一条上报配对）；
再把接触样本折算为共处时段（区间并集，见 _union_blocks），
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

# 预聚合的半径档位（米）：classify 直接查表，calibrate 沿档位扫参零重算。
# 最后一个档位兜底覆盖任意 r_general，其余档位是判定阈值的常用候选。
RADIUS_BINS = (100.0, 200.0, 300.0, 500.0, 800.0, 1200.0, 1500.0, 2000.0)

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


# ================================================================ 共处时长
def _union_blocks(times, period):
    """把接触样本时刻折算为共处时段块（区间并集）。

    每个样本代表"该时刻两设备共处"，定位精度无法分辨更细粒度，
    故按 ±半周期 扩张成区间；相邻区间衔接（间隔 ≤ 1 个上报周期）则合并；
    跨大缺口的样本不互相搭桥（缺报≠共处）。
    单样本孤立块只按半个周期计——单次擦肩共处的时长被系统性高估
    是 v1 的已知偏差，v2 收紧为保守估计。
    返回 [(start, end), ...]（分钟），供时长汇总与评分分摊共用。
    """
    half = period / 2.0
    blocks = []
    for t in sorted(times):
        s, e = t - half, t + half
        if blocks and s <= blocks[-1][1]:
            if e > blocks[-1][1]:
                blocks[-1][1] = e
        else:
            blocks.append([s, e])
    out = []
    for s, e in blocks:
        span = e - s
        if span <= period + 1e-9:          # 单样本孤立块：保守计半个周期
            span = half
        out.append((s, s + span))
    return out


def blocks_minutes(blocks):
    return round(sum(e - s for s, e in blocks))


def _union_dur(times, half):
    """v1 兼容时长（±half 直接并集，不做孤立块收缩）。仅供回归对照。"""
    total, cur_s, cur_e = 0.0, None, None
    for ts in sorted(times):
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


# ================================================================ 时空索引
def build_index(trajs_m, cases, params=None):
    """时间分桶 × 空间网格索引（只收录非病例设备）。

    网格边长 = 一般排查半径，3×3 邻域即可覆盖任意判定半径的检索范围；
    病例排查（trace_features）与网络排查（network.build_network）共用本索引。
    返回 {slot: {(gx, gy): [(dev, t, x, y), ...]}}。
    """
    p = dict(DEFAULTS)
    p.update(params or {})
    R = p["r_general_m"]
    TW = int(p["t_window_min"])
    cs = R
    index = defaultdict(lambda: defaultdict(list))
    for d, pts in trajs_m.items():
        if d in cases:
            continue
        for t, x, y in pts:
            index[t // TW][(int(x // cs), int(y // cs))].append((d, t, x, y))
    return index


# ================================================================ 特征提取
class DeviceFeatures:
    """一台设备的接触特征汇总（classify / scoring / network 的公共输入）。"""

    __slots__ = ("samples", "durs", "blocks", "min_dist", "avg_dist", "median_dist",
                 "frac_near", "first_t", "last_t", "n_samples", "areas", "touched_cases",
                 "per_case")

    def __init__(self, samples, params):
        """samples: [(t_mid, dist, case, x_case, y_case, x_dev, y_dev), ...]"""
        p = params
        period = p["period_min"]
        self.samples = sorted(samples, key=lambda s: s[0])
        dists = sorted(s[1] for s in self.samples)
        self.n_samples = len(dists)
        self.min_dist = dists[0]
        self.median_dist = dists[len(dists) // 2]
        self.avg_dist = sum(dists) / len(dists)
        # 近距样本占比：真值口径（≤100m）对齐的"高置信接近"信号
        self.frac_near = sum(1 for d in dists if d <= 100.0) / len(dists)
        self.first_t = int(self.samples[0][0])
        self.last_t = int(self.samples[-1][0])

        # 各半径档位的共处时段块与时长（classify 查表，calibrate 零重算）
        self.durs = {}
        self.blocks = {}
        for r in RADIUS_BINS:
            bl = _union_blocks([s[0] for s in self.samples if s[1] <= r], period)
            self.blocks[r] = bl
            self.durs[r] = blocks_minutes(bl)

        # 主要接触区域（800m 栅格，以病例接触点坐标计）与关联病例
        area_cnt = defaultdict(int)
        for _, _, _, ax, ay, _, _ in self.samples:
            area_cnt[(int(ax // p["r_companion_m"]), int(ay // p["r_companion_m"]))] += 1
        top_areas = sorted(area_cnt.items(), key=lambda kv: -kv[1])[:3]
        self.areas = "; ".join(f"栅格({gx},{gy})" for (gx, gy), _ in top_areas)
        self.touched_cases = ",".join(sorted({s[2][-4:] for s in self.samples}))

        # 按病例分解（报告与网络分析用）
        per = defaultdict(list)
        for s in self.samples:
            per[s[2]].append(s)
        self.per_case = {}
        for case, ss in per.items():
            dd = sorted(s[1] for s in ss)
            self.per_case[case] = {
                "min_dist": dd[0], "n": len(ss),
                "dur": blocks_minutes(_union_blocks([s[0] for s in ss], period)),
                "first": int(ss[0][0]), "last": int(ss[-1][0]),
            }

    def duration_at(self, radius, period):
        """任意半径的共处时长：档位内查表，档位外现算（保持精确语义）。"""
        if radius in self.durs:
            return self.durs[radius]
        bl = _union_blocks([s[0] for s in self.samples if s[1] <= radius], period)
        return blocks_minutes(bl)


def trace_features(trajs_m, case_plans, params=None, index=None):
    """特征提取：全网时空交集计算（昂贵步骤，只执行一次）。

    trajs_m    : {device_hash: [(t, x米, y米), ...]}
    case_plans : {device_hash: (t_from, t_to)} 各病例的传染期窗口（分钟）
    index      : 可复用的时空索引（缺省自建）
    返回 {device_hash: DeviceFeatures}。
    """
    p = dict(DEFAULTS)
    p.update(params or {})
    R = p["r_general_m"]
    TW = int(p["t_window_min"])

    cases = set(case_plans)
    if index is None:
        index = build_index(trajs_m, cases, p)

    # 病例轨迹点逐点检索时空邻域；就近样本配对：每个病例点对每台设备
    # 只取时间上最接近的一条上报，避免一个时间窗内多条样本重复配对。
    raw = defaultdict(list)          # dev -> [(t_mid, dist, case, xc, yc, xd, yd)]
    for case, (t0, t1) in case_plans.items():
        for t, x, y in trajs_m.get(case, ()):
            if not (t0 <= t <= t1):
                continue
            s0 = t // TW
            cx, cy = int(x // R), int(y // R)
            best = {}                # dev -> (|Δt|, t_mid, dist, xd, yd)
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
                                        best[dev] = (dt, (t + td) / 2.0, dist, xd, yd)
            for dev, (_, ts, dist, xd, yd) in best.items():
                raw[dev].append((ts, dist, case, x, y, xd, yd))

    return {dev: DeviceFeatures(samples, p) for dev, samples in raw.items()}


# ================================================================ 分级判定
def classify(features, params=None):
    """在特征之上套阈值分级（廉价，可被校准器反复调用）。

    返回 (rows, contacts)：
      rows     - 每个风险设备的汇总记录（按风险/共处时长排序，不含评分）
      contacts - {device_hash: [(t, dist, case, x_case, y_case, x_dev, y_dev), ...]}
    """
    p = dict(DEFAULTS)
    p.update(params or {})
    period = p["period_min"]
    rows = []
    contacts = {}
    for dev, f in features.items():
        dur_close = f.duration_at(p["r_close_m"], period)
        dur_comp = f.duration_at(p["r_companion_m"], period)
        dur_all = f.duration_at(p["r_general_m"], period)

        if f.min_dist <= p["r_close_m"] and dur_close >= p["dur_close_min"]:
            level, dur = "密切接触者", dur_close
        elif f.min_dist <= p["r_companion_m"] and dur_comp >= p["dur_companion_min"]:
            level, dur = "时空伴随者", dur_comp
        else:
            level, dur = "一般接触者", dur_all

        contacts[dev] = f.samples
        rows.append({
            "device_hash": dev,
            "level": level,
            "risk": LEVELS[level]["risk"],
            "duration_min": dur,
            "min_dist_m": round(f.min_dist),
            "avg_dist_m": round(f.avg_dist),
            "first_t": f.first_t,
            "last_t": f.last_t,
            "n_samples": f.n_samples,
            "areas": f.areas,
            "touched_cases": f.touched_cases,
            "advice": LEVELS[level]["advice"],
        })

    order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
    rows.sort(key=lambda r: (order[r["level"]], -r["duration_min"], r["min_dist_m"]))
    return rows, contacts


def trace(trajs_m, case_plans, params=None):
    """v1 兼容入口：特征提取 + 分级判定一次完成。"""
    return classify(trace_features(trajs_m, case_plans, params), params)
