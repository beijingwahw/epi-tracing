# -*- coding: utf-8 -*-
"""模拟移动信令数据生成器（教学演示用）。

生成内容：
  1. 基站网络：规则网格布局，间距约 250m（城区密度）；
  2. 人群设备的真实轨迹：工作日"家-公司"通勤，周末热点活动，
     并刻意构造两类聚集传播场景（商场聚集、同办公室聚集）；
  3. 周期性信令上报记录：设备真实位置叠加定位噪声后附着到基站，
     上报位置为基站中心附近，含少量"乒乓切换"；
  4. 确诊病例信息 cases.json（传染期窗口）；
  5. 基于真实轨迹的接触标签 truth.csv（仅用于评估排查算法效果）。

合规说明：所有数据均为程序随机模拟生成，不对应任何真实个人；
设备标识为哈希脱敏值，不含任何真实号码信息。
"""
import csv
import gzip
import hashlib
import json
import math
import os
import random
from datetime import datetime, timedelta

# ---------------- 区域与坐标系（局部米制坐标, 原点在左下角） ----------------
AREA_W_M, AREA_H_M = 10000.0, 9600.0        # 模拟城区 10km x 9.6km
LON0, LAT0 = 121.400, 31.200                # 对应的经纬度原点
M_PER_DEG_LAT = 110540.0
M_PER_DEG_LON = 111320.0 * math.cos(math.radians(LAT0 + (AREA_H_M / M_PER_DEG_LAT) / 2))

STATION_SPACING_M = 250.0                   # 基站网格间距
REPORT_PERIOD_MIN = 15                      # 周期性位置上报间隔（分钟）
MEAS_NOISE_M = 25.0                         # 定位测量噪声（米, 高斯）
BASE_DATE = datetime(2026, 10, 9)           # 模拟起始日（周五）

HOTSPOTS = {                                # 热点区域（米制坐标: 中心, 活动半径）
    "A": ((6200.0, 4800.0), 250.0),         # 大型商场
    "B": ((3100.0, 7300.0), 200.0),         # 地铁换乘枢纽
    "C": ((8000.0, 2000.0), 400.0),         # 城郊公园
}


def lon_of(x):
    return LON0 + x / M_PER_DEG_LON


def lat_of(y):
    return LAT0 + y / M_PER_DEG_LAT


def sha16(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def build_stations():
    """规则网格基站：返回 (站点列表, nx, ny)。"""
    nx = int(AREA_W_M // STATION_SPACING_M)
    ny = int(AREA_H_M // STATION_SPACING_M)
    stations = []
    for iy in range(ny):
        for ix in range(nx):
            stations.append((f"BS{iy * nx + ix:04d}", ix * STATION_SPACING_M, iy * STATION_SPACING_M))
    return stations, nx, ny


def true_position(p, m, day_idx):
    """设备 p 在第 day_idx 天第 m 分钟的真实位置（米）。

    纯确定性函数（不含随机数），生成信令与生成真值标签时分别调用，
    结果保持一致。
    """
    home, work = p["home"], p["work"]
    idx = p["idx"]
    weekend = day_idx >= 1

    if not weekend:
        dh, dw, T = p["dep_h"], p["dep_w"], p["commute_min"]
        if m < dh or m >= dw + T:
            base = home
        elif dh <= m < dh + T:                      # 早通勤：家 -> 公司
            f = (m - dh) / T
            return (home[0] + (work[0] - home[0]) * f + 20.0 * math.sin(f * math.pi * 3 + idx),
                    home[1] + (work[1] - home[1]) * f + 20.0 * math.cos(f * math.pi * 2 + idx))
        elif dw <= m < dw + T:                      # 晚通勤：公司 -> 家
            f = (m - dw) / T
            return (work[0] + (home[0] - work[0]) * f + 20.0 * math.sin(f * math.pi * 2 + idx),
                    work[1] + (home[1] - work[1]) * f + 20.0 * math.cos(f * math.pi * 3 + idx))
        else:
            base = work
        if base is work:
            return (work[0] + 15.0 * math.sin(m * 0.05 + idx),
                    work[1] + 15.0 * math.cos(m * 0.04 + idx))
        # 工作日晚间前往常去热点（低概率）
        if p["evening"] and p["hotspot"] and 19 * 60 <= m <= 21 * 60:
            hx, hy = HOTSPOTS[p["hotspot"]][0]
            ox, oy = p["hotspot_off"]
            return (hx + ox + 10.0 * math.sin(m * 0.07 + idx),
                    hy + oy + 10.0 * math.cos(m * 0.06 + idx))
    else:
        # 周末：40% 外出前往常去热点（各自分散驻留于热点区域内，时段各异）
        if p["weekend_go"] and p["hotspot"]:
            ws, we = p["wk_start"], p["wk_start"] + p["wk_dur"]
            if ws <= m <= we:
                hx, hy = HOTSPOTS[p["hotspot"]][0]
                ox, oy = p["hotspot_off"]
                return (hx + ox + 15.0 * math.sin(m * 0.03 + idx),
                        hy + oy + 15.0 * math.cos(m * 0.033 + idx))
    # 居家漂移（确定性微幅游走）
    return (home[0] + 30.0 * math.sin((m + idx * 7) * 0.13),
            home[1] + 30.0 * math.cos((m + idx * 13) * 0.11))


def _pick_event(rnd):
    r = rnd.random()
    if r < 0.88:
        return "PERIODIC"
    if r < 0.94:
        return "HANDOVER"
    if r < 0.97:
        return "CALL"
    return "DATA"


def build_population(n, rnd):
    """构造 n 台设备的画像与作息参数。"""
    persons = []
    # 6 个办公聚集点（共享办公场所的同事群）
    anchors = [(rnd.uniform(1500, AREA_W_M - 1500), rnd.uniform(1500, AREA_H_M - 1500)) for _ in range(6)]
    cluster_base = []
    for c in range(6):
        cluster_base.append((int(rnd.gauss(8 * 60, 12)), int(rnd.gauss(18 * 60, 12))))

    for i in range(n):
        home = (rnd.uniform(200, AREA_W_M - 200), rnd.uniform(200, AREA_H_M - 200))
        if 3 <= i < 63:                                    # 办公聚集人群（含病例B的同事）
            c = (i - 3) // 10
            ax, ay = anchors[c]
            work = (ax + rnd.uniform(-40, 40), ay + rnd.uniform(-40, 40))
            dep_h = int(cluster_base[c][0] + rnd.gauss(0, 8))
            dep_w = int(cluster_base[c][1] + rnd.gauss(0, 8))
        else:
            work = (rnd.uniform(200, AREA_W_M - 200), rnd.uniform(200, AREA_H_M - 200))
            dep_h = int(_clamp(rnd.gauss(8 * 60, 45), 6 * 60, 10 * 60 + 30))
            dep_w = int(_clamp(rnd.gauss(18 * 60, 45), 16 * 60 + 30, 20 * 60))
        dist = math.hypot(work[0] - home[0], work[1] - home[1])
        commute_min = max(15, int(20 + dist / 200 + rnd.uniform(0, 10)))
        r = rnd.random()
        hotspot = None if r < 0.30 else ("A" if r < 0.64 else ("B" if r < 0.86 else "C"))
        # 热点内的固定驻留偏移（圆盘内均匀分布）与周末驻留时段
        rr = math.sqrt(rnd.random()) * HOTSPOTS[hotspot][1] if hotspot else 0.0
        th = rnd.uniform(0, 2 * math.pi)
        persons.append({
            "idx": i,
            "hash": sha16(f"138{i:08d}"),
            "home": home,
            "work": work,
            "dep_h": dep_h,
            "dep_w": dep_w,
            "commute_min": commute_min,
            "hotspot": hotspot,
            "hotspot_off": (rr * math.cos(th), rr * math.sin(th)),
            "wk_start": 10 * 60 + int(rnd.uniform(0, 120)),
            "wk_dur": int(rnd.uniform(150, 390)),
            "evening": rnd.random() < 0.04,
            "weekend_go": rnd.random() < 0.22,
        })

    # ---- 构造 3 名确诊病例 ----
    p0 = persons[0]                                        # 病例A：周六日逛商场（聚集场景）
    p0["hotspot"] = "A"
    p0["weekend_go"] = True
    p0["hotspot_off"] = (rnd.uniform(-60, 60), rnd.uniform(-60, 60))
    p0["wk_start"] = 10 * 60 + 30
    p0["wk_dur"] = 330                                     # 10:30 ~ 16:00 连续两天在商场
    # 商场同逛人群：25 人周末常驻热点 A（小规模设备数时自动跳过）
    for i in range(70, min(95, n)):
        persons[i]["hotspot"] = "A"
        persons[i]["weekend_go"] = True
        rr = math.sqrt(rnd.random()) * HOTSPOTS["A"][1]
        th = rnd.uniform(0, 2 * math.pi)
        persons[i]["hotspot_off"] = (rr * math.cos(th), rr * math.sin(th))
        persons[i]["wk_start"] = 10 * 60 + int(rnd.uniform(0, 150))
        persons[i]["wk_dur"] = int(rnd.uniform(180, 420))
    p1 = persons[1]                                        # 病例B：办公楼聚集点 0 的员工
    ax, ay = anchors[0]
    p1["work"] = (ax + rnd.uniform(-40, 40), ay + rnd.uniform(-40, 40))
    p1["dep_h"] = int(cluster_base[0][0] + rnd.gauss(0, 8))
    p1["dep_w"] = int(cluster_base[0][1] + rnd.gauss(0, 8))
    dist = math.hypot(p1["work"][0] - p1["home"][0], p1["work"][1] - p1["home"][1])
    p1["commute_min"] = max(15, int(20 + dist / 200 + rnd.uniform(0, 10)))
    # 病例C = persons[2]：普通通勤者（自然时空伴随 + 共行传播链，见下）

    # ---- 共行传播链（v2）：persons[95:110] 与病例C 同走廊通勤 ----
    # 15 人沿病例C 的家-公司通勤走廊安家/上班：夜间与病例保持 220~420m
    # （居家不算共行暴露），白天工作地偏移 60~120m（真实接近），
    # 通勤途中与病例同向同行数十分钟——真实的高危共行场景。
    # 前 10 人出发时间与病例相差 ±8 分钟（同行），后 5 人错峰 25~40 分钟
    # （同路线但不同时，检验共行检测的分辨力）。
    p2 = persons[2]
    for k, i in enumerate(range(95, min(110, n))):
        p = persons[i]
        th = rnd.uniform(0, 2 * math.pi)
        lat_home = rnd.uniform(220.0, 420.0)
        p["home"] = (p2["home"][0] + lat_home * math.cos(th),
                     p2["home"][1] + lat_home * math.sin(th))
        th2 = rnd.uniform(0, 2 * math.pi)
        lat_work = rnd.uniform(60.0, 120.0)
        p["work"] = (p2["work"][0] + lat_work * math.cos(th2),
                     p2["work"][1] + lat_work * math.sin(th2))
        stagger = 0.0 if k < 10 else rnd.uniform(25, 40) * rnd.choice((-1, 1))
        p["dep_h"] = int(p2["dep_h"] + rnd.uniform(-8, 8) + stagger)
        p["dep_w"] = int(p2["dep_w"] + rnd.uniform(-10, 10))
        d = math.hypot(p["work"][0] - p["home"][0], p["work"][1] - p["home"][1])
        p["commute_min"] = max(15, int(20 + d / 200 + rnd.uniform(0, 5)))
        p["hotspot"] = None
        p["hotspot_off"] = (0.0, 0.0)
        p["evening"] = False
        p["weekend_go"] = False
    return persons, persons[:3]


def generate(outdir, devices=2000, days=3, seed=42):
    """生成模拟信令与配套元数据，返回 meta dict。"""
    rnd = random.Random(seed)
    rng = random.Random(seed + 1)                          # 测量噪声独立流，保证真实轨迹可复现
    stations, nx, ny = build_stations()
    persons, cases = build_population(devices, rnd)
    os.makedirs(outdir, exist_ok=True)

    sig_path = os.path.join(outdir, "signaling.csv.gz")
    n_rows = 0
    with gzip.open(sig_path, "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "device_hash", "station_id", "lon", "lat", "event"])
        for day in range(days):
            for m in range(0, 1440, REPORT_PERIOD_MIN):
                ts = (BASE_DATE + timedelta(days=day, minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
                for p in persons:
                    x, y = true_position(p, m, day)
                    x += rng.gauss(0, MEAS_NOISE_M)
                    y += rng.gauss(0, MEAS_NOISE_M)
                    ix = _clamp(round(x / STATION_SPACING_M), 0, nx - 1)
                    iy = _clamp(round(y / STATION_SPACING_M), 0, ny - 1)
                    if rng.random() < 0.15:                # 乒乓切换：附着到邻站
                        ix = _clamp(ix + rng.choice((-1, 1)), 0, nx - 1)
                        iy = _clamp(iy + rng.choice((-1, 1)), 0, ny - 1)
                    lon = lon_of(ix * STATION_SPACING_M + rng.uniform(-40, 40))
                    lat = lat_of(iy * STATION_SPACING_M + rng.uniform(-40, 40))
                    w.writerow([ts, p["hash"], f"BS{iy * nx + ix:04d}",
                                f"{lon:.6f}", f"{lat:.6f}", _pick_event(rng)])
                    n_rows += 1

    # ---- 真值标签：基于真实轨迹（无定位噪声）计算与病例的最小距离 ----
    # v2 提速：平方距离比较替代 hypot（仅最终开一次方），病例位置按
    # (天, 分钟) 预取；口径与 v1 完全一致（≤100m 且 ≥2 个采样点）。
    case_true = {c["idx"]: {(d, m): true_position(c, m, d)
                            for d in range(days) for m in range(0, 1440, REPORT_PERIOD_MIN)}
                 for c in cases}
    case_ids = {id(c) for c in cases}
    slots = [(d, m) for d in range(days) for m in range(0, 1440, REPORT_PERIOD_MIN)]
    truth_path = os.path.join(outdir, "truth.csv")
    n_true_close = 0
    with open(truth_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["device_hash", "min_true_dist_m", "close_samples", "true_close"])
        for p in persons:
            if id(p) in case_ids:
                continue
            min_sq, close_cnt = float("inf"), 0
            for d, m in slots:
                tx, ty = true_position(p, m, d)
                for c in cases:
                    cx, cy = case_true[c["idx"]][(d, m)]
                    dx, dy = tx - cx, ty - cy
                    sq = dx * dx + dy * dy
                    if sq < min_sq:
                        min_sq = sq
                    if sq <= 10000.0:                     # 真实距离 100m 内视为真实共处
                        close_cnt += 1
            min_d = math.sqrt(min_sq)
            flag = 1 if (min_d <= 100.0 and close_cnt >= 2) else 0
            n_true_close += flag
            w.writerow([p["hash"], f"{min_d:.0f}", close_cnt, flag])

    infect_from = BASE_DATE
    infect_to = BASE_DATE + timedelta(days=days) - timedelta(minutes=REPORT_PERIOD_MIN)
    cases_meta = {
        "base_date": BASE_DATE.strftime("%Y-%m-%d %H:%M:%S"),
        "confirm_ts": (BASE_DATE + timedelta(days=days + 1, hours=8)).strftime("%Y-%m-%d %H:%M:%S"),
        "infect_from": infect_from.strftime("%Y-%m-%d %H:%M:%S"),
        "infect_to": infect_to.strftime("%Y-%m-%d %H:%M:%S"),
        "cases": [
            {"alias": "病例A", "device_hash": cases[0]["hash"], "scene": "周末商场聚集"},
            {"alias": "病例B", "device_hash": cases[1]["hash"], "scene": "办公楼同事聚集"},
            {"alias": "病例C", "device_hash": cases[2]["hash"], "scene": "通勤共行链(同路线通勤者)"},
        ],
    }
    cases_path = os.path.join(outdir, "cases.json")
    with open(cases_path, "w", encoding="utf-8") as f:
        json.dump(cases_meta, f, ensure_ascii=False, indent=2)

    meta = {
        "seed": seed, "devices": devices, "days": days,
        "rows": n_rows, "stations": len(stations),
        "station_spacing_m": STATION_SPACING_M,
        "report_period_min": REPORT_PERIOD_MIN,
        "lon0": LON0, "lat0": LAT0,
        "area_w_m": AREA_W_M, "area_h_m": AREA_H_M,
        "hotspots": {k: [list(v[0]), v[1]] for k, v in HOTSPOTS.items()},
        "true_close_count": n_true_close,
        "signaling": sig_path, "truth": truth_path, "cases": cases_path,
        "base_date_dt": BASE_DATE,
        "infect_from_dt": infect_from, "infect_to_dt": infect_to,
        "case_persons": cases,
    }
    # 生成元数据落地，供 demo --reuse 复用时恢复规模信息
    with open(os.path.join(outdir, "gen_meta.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in meta.items()
                   if not k.endswith("_dt") and k != "case_persons"},
                  f, ensure_ascii=False, indent=1, default=str)
    return meta
