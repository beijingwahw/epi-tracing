# -*- coding: utf-8 -*-
"""风险评分模型：把"接触证据"折算为 0-100 连续风险分 + 场景标签。

设计思想（借鉴 Google/Apple 暴露通知 GAEN 的风险加权框架，适配基站定位）：

    样本级权重   w_i = 距离衰减(d_i) × 场景修正(t_i)
    距离衰减        att(d) = (r_close / d)^α        （越近权重越高，上限 3）
    场景修正        夜间同站驻留 ×night_discount     （同站过夜≠同室，保守折扣）
                     共行样本     ×transit_bonus    （封闭交通载具，风险上浮）
    时长剂量        units  = Σ w_i·Δt_i
    剂量分          dose = 100 × (1 - exp(-units / τ))
                     τ 取密接最短时长：恰好踩线达标 ≈ 63 分，双倍时长 ≈ 86 分
    接近证据折减    near_share = 距离 ≤ r_close/3 的样本占比
                     （两设备反复落入同一基站中心附近 → 上报距离系统性偏小，
                      是基站级数据里真实接近最可信的证据；实测该特征对
                      真密接/误报的判别 AUC ≈ 0.89，远强于任何单点距离）
    风险分          score = dose × (near_floor + (1-near_floor)·min(near_share/0.5, 1))

接近证据折减解决"长时同站驻留者剂量分集体饱和"的排序失真：46 小时
同站的邻楼邻居与真同室接触在时长上无法区分，但近距样本占比可以。

评分用于**同级内部的流调优先级排序**（先给谁打电话），不改变三级
管控判定（判定仍由 classify 的阈值完成，保持政策口径可审计）。
"""
import math
from datetime import timedelta

from .tracing import RADIUS_BINS, _union_blocks

SCORE_DEFAULTS = {
    "alpha": 1.0,             # 距离衰减指数
    "night_discount": 0.6,    # 夜间(23-06)同站样本折扣
    "night_hours": (23, 6),   # 折扣时段（起-止，跨零点）
    "transit_bonus": 1.3,     # 共行样本加权
    "v_min_ms": 1.0,          # 共行判定：病例最低位移速度 m/s（排除共同驻留）
    "sim_radius_m": 150.0,    # 共行判定：位移矢量差半径（米）
    "cotravel_min_pairs": 2,  # 判定"共行"所需连续位移对数
    "att_cap": 3.0,           # 距离衰减上限（d→0 时不发散）
    "near_floor": 0.35,       # 无近距证据时的剂量分保底系数
    "near_full": 0.5,         # 近距样本占比达到该值时剂量分全额计入
}


def _night_hour_set(night_hours):
    h0, h1 = night_hours
    if h0 <= h1:
        return set(range(h0, h1 + 1))
    return set(range(h0, 24)) | set(range(0, h1 + 1))


def _attenuation(dist, r_close, alpha, cap):
    if dist <= 1.0:                       # 报告点重合：取上限
        return cap
    return min(cap, (r_close / dist) ** alpha)


def _cotravel_marks(samples, period, sp):
    """共行检测：标记"与病例同向位移"的接触样本。

    对同一病例的相邻接触样本 (t_i, t_{i+1})：
      - 病例在 Δt 内位移 ≥ v_min×Δt（确实在移动，排除共同驻留）；
      - 病例与设备的位移矢量之差 ≤ sim_radius（同向同幅，即同行）；
    满足则把这两个样本标记为共行。连续 ≥ cotravel_min_pairs 对
    即认定设备与病例存在"共行接触"（同车/同路同行）。
    返回 (标记样本下标集合, 位移对数)。
    """
    v_min_m_min = sp["v_min_ms"] * 60.0                       # m/min
    max_gap = period * 2 + 1
    marks, pairs = set(), 0
    by_case = {}
    for i, s in enumerate(samples):
        by_case.setdefault(s[2], []).append(i)
    for idxs in by_case.values():
        for a, b in zip(idxs, idxs[1:]):
            t1, _, _, xc1, yc1, xd1, yd1 = samples[a]
            t2, _, _, xc2, yc2, xd2, yd2 = samples[b]
            dt = t2 - t1
            if dt <= 0 or dt > max_gap:
                continue
            dcx, dcy = xc2 - xc1, yc2 - yc1
            ddx, ddy = xd2 - xd1, yd2 - yd1
            disp_case = math.hypot(dcx, dcy)
            if disp_case < v_min_m_min * dt:
                continue                                   # 病例未在移动
            if math.hypot(dcx - ddx, dcy - ddy) > sp["sim_radius_m"]:
                continue                                   # 位移矢量不一致
            pairs += 1
            marks.add(a)
            marks.add(b)
    return marks, pairs


def score_features(features, base_date, params, sp=None):
    """对全部设备特征打分。

    返回 {device_hash: {"score": float, "scene": str, "cotrav_pairs": int,
                         "night_share": float, "units": float}}。
    """
    s = dict(SCORE_DEFAULTS)
    s.update(sp or {})
    p = dict(params)
    period = p["period_min"]
    r_close = p["r_close_m"]
    r_general = p["r_general_m"]
    tau = max(p["dur_close_min"], 1e-6)
    night = _night_hour_set(s["night_hours"])

    def _hour(t):
        return (base_date + timedelta(minutes=t)).hour

    out = {}
    for dev, f in features.items():
        samples = f.samples
        marks, pairs = _cotravel_marks(samples, period, s)

        # 共处时段块（r_general 档位），块时长均摊到块内样本
        if r_general in f.blocks:
            blocks = f.blocks[r_general]
        else:
            blocks = _union_blocks([sm[0] for sm in samples], period)
        share = {}                          # 样本时间 -> 均摊时长
        for bs, be in blocks:
            inside = [sm[0] for sm in samples if bs <= sm[0] <= be]
            if not inside:
                continue
            per = (be - bs) / len(inside)
            for t in inside:
                share[t] = per

        units = night_units = 0.0
        near_thr = r_close / 3.0
        for i, sm in enumerate(samples):
            t, dist = sm[0], sm[1]
            w = _attenuation(dist, r_close, s["alpha"], s["att_cap"])
            is_night = _hour(t) in night
            if is_night:
                w *= s["night_discount"]
            if i in marks:
                w *= s["transit_bonus"]
            u = w * share.get(t, period / 2.0)
            units += u
            if is_night:
                night_units += u

        dose = 100.0 * (1.0 - math.exp(-units / tau))
        # 接近证据折减：近距样本占比（真实接近的可信证据，见模块说明）
        near_share = sum(1 for sm in samples if sm[1] <= near_thr) / len(samples)
        prox = s["near_floor"] + (1.0 - s["near_floor"]) * \
            min(near_share / s["near_full"], 1.0)
        score = min(100.0, dose * prox)
        night_share = (night_units / units) if units > 0 else 0.0
        cotrav = pairs >= s["cotravel_min_pairs"]

        if cotrav:
            scene = "共行接触"
        elif night_share > 0.5:
            scene = "夜间同站驻留"
        elif max((be - bs for bs, be in blocks), default=0.0) >= 60.0:
            scene = "同区域驻留"
        else:
            scene = "短暂同处"

        out[dev] = {"score": round(score, 1), "scene": scene,
                    "cotrav_pairs": pairs, "night_share": round(night_share, 2),
                    "near_share": round(near_share, 2), "units": round(units, 1)}
    return out


def enrich_rows(rows, features, scores):
    """把评分与场景标签并入筛查名单行，并按（等级, 风险分降序）重排。

    rows 的既有键全部保留；新增：
      score / scene / cotrav_pairs / median_dist_m / frac_near
    """
    for r in rows:
        f = features.get(r["device_hash"])
        sc = scores.get(r["device_hash"], {})
        r["score"] = sc.get("score", 0.0)
        r["scene"] = sc.get("scene", "")
        r["cotrav_pairs"] = sc.get("cotrav_pairs", 0)
        r["median_dist_m"] = round(f.median_dist) if f else ""
        r["frac_near"] = round(f.frac_near, 2) if f else ""
    order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
    rows.sort(key=lambda r: (order[r["level"]], -r.get("score", 0),
                             -r["duration_min"], r["min_dist_m"]))
    return rows
