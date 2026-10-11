# -*- coding: utf-8 -*-
"""生成"运营商风格"样例数据，用于验证真实数据接入接口。

产出（全部为虚构数据）：
  samples/operator_export.csv.gz  运营商离线导出风格信令（MSISDN/IMSI/时间/基站号/事件，无坐标）
  samples/station_table.csv       基站资源表（LAC_CI -> 经纬度）
  samples/cases_operator.json     病例推送文件（含原始手机号，接入时由安全层统一假名化）
  samples/demo.sqlite             同一份数据的数仓库表形态（验证 DB 适配器）
  profiles/operator_csv_demo.json     CSV 接入演示配置
  profiles/operator_sqlite_demo.json  数仓 SQL 接入演示配置
  profiles/operator_mysql.json        生产 MySQL 接入配置模板（占位参数）
  profiles/operator_kafka.json        Kafka 实时流接入配置模板（占位参数）
"""
import csv
import gzip
import json
import math
import os
import random
import sqlite3
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

BASE_DATE = datetime(2026, 10, 16)          # 周五
DAYS = 2
AREA_M = 6000.0
SPACING = 400.0                             # 基站间距（郊区密度）
LON0, LAT0 = 121.300, 31.100
M_LAT = 110540.0
M_LON = 111320.0 * math.cos(math.radians(LAT0 + (AREA_M / 2) / M_LAT))
PERIOD = 15
N_DEV = 300

MALL = (4200.0, 3800.0)
MALL_R = 230.0


def lon_of(x):
    return LON0 + x / M_LON


def lat_of(y):
    return LAT0 + y / M_LAT


def build_stations():
    stations = {}
    n = int(AREA_M // SPACING)
    for gy in range(n):
        for gx in range(n):
            stations[f"{22840 + gy:05d}_{11007 + gx * 3:05d}"] = (gx * SPACING, gy * SPACING)
    return stations, n


def build_devices(rnd):
    devs = []
    office_anchor = (rnd.uniform(1500, 4500), rnd.uniform(1500, 4500))
    for i in range(N_DEV):
        p = {"idx": i, "msisdn": f"139{i:08d}", "imsi": f"4600{i:011d}",
             "home": (rnd.uniform(200, AREA_M - 200), rnd.uniform(200, AREA_M - 200)),
             "office": False, "mall": False}
        if i == 0 or 10 <= i <= 17:                 # 办公聚集：病例1 + 8 名同事
            p["office"] = True
            p["work"] = (office_anchor[0] + rnd.uniform(-50, 50),
                         office_anchor[1] + rnd.uniform(-50, 50))
            p["dep_h"] = int(rnd.gauss(8 * 60, 8))
            p["dep_w"] = int(rnd.gauss(18 * 60, 8))
        elif i == 1 or 20 <= i <= 60:               # 商场聚集：病例2 + 40 名游客
            p["mall"] = True
        if "work" not in p and rnd.random() < 0.65:
            p["work"] = (rnd.uniform(200, AREA_M - 200), rnd.uniform(200, AREA_M - 200))
        if "work" in p:
            p["dep_h"] = p.get("dep_h", int(min(560, max(400, rnd.gauss(8 * 60, 25)))))
            p["dep_w"] = p.get("dep_w", int(min(1200, max(1000, rnd.gauss(18 * 60, 25)))))
            dist = math.hypot(p["work"][0] - p["home"][0], p["work"][1] - p["home"][1])
            p["T"] = max(15, int(20 + dist / 200))
        rr = math.sqrt(rnd.random()) * MALL_R
        th = rnd.uniform(0, 2 * math.pi)
        p["mall_off"] = (rr * math.cos(th), rr * math.sin(th))
        p["mall_start"] = 13 * 60 + int(rnd.uniform(-40, 40))
        p["mall_dur"] = int(rnd.uniform(150, 240))
        devs.append(p)
    return devs, devs[0], devs[1]


def true_position(p, m, day):
    """确定性真实位置（米）。"""
    idx, home = p["idx"], p["home"]
    drift = lambda ax, ay: (ax + 25.0 * math.sin((m + idx) * 0.11),
                            ay + 25.0 * math.cos((m + idx * 3) * 0.13))
    if day == 1:                                    # 周六
        if p["mall"] and p["mall_start"] <= m <= p["mall_start"] + p["mall_dur"]:
            ox, oy = p["mall_off"]
            return (MALL[0] + ox + 8.0 * math.sin(m * 0.07 + idx),
                    MALL[1] + oy + 8.0 * math.cos(m * 0.06 + idx))
        return drift(*home)
    if "work" not in p:
        return drift(*home)
    dh, dw, T, work = p["dep_h"], p["dep_w"], p["T"], p["work"]
    if m < dh or m >= dw + T:
        return drift(*home)
    if m < dh + T:                                  # 早通勤: 家 -> 公司
        f = (m - dh) / T
        return (home[0] + (work[0] - home[0]) * f, home[1] + (work[1] - home[1]) * f)
    if m < dw:                                      # 工作时段: 公司附近驻留
        return (work[0] + 10.0 * math.sin(m * 0.05 + idx),
                work[1] + 10.0 * math.cos(m * 0.04 + idx))
    f = (m - dw) / T                                # 晚通勤: 公司 -> 家
    return (work[0] + (home[0] - work[0]) * f, work[1] + (home[1] - work[1]) * f)


def main():
    rnd = random.Random(2026)
    rng = random.Random(2026 + 1)
    stations, n_grid = build_stations()
    devs, case0, case1 = build_devices(rnd)
    smp = os.path.join(ROOT, "samples")
    prof = os.path.join(ROOT, "profiles")
    os.makedirs(smp, exist_ok=True)
    os.makedirs(prof, exist_ok=True)

    # 基站资源表
    with open(os.path.join(smp, "station_table.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["LAC_CI", "LON", "LAT"])
        for sid, (x, y) in sorted(stations.items()):
            w.writerow([sid, f"{lon_of(x):.6f}", f"{lat_of(y):.6f}"])

    # 信令导出（CSV.gz）+ SQLite 数仓形态
    db_path = os.path.join(smp, "demo.sqlite")
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE SIGNALING (MSISDN TEXT, START_TIME TEXT, LAC_CI TEXT, EVENT_TYPE TEXT)")
    n_rows = 0
    with gzip.open(os.path.join(smp, "operator_export.csv.gz"), "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["MSISDN", "IMSI", "START_TIME", "LAC_CI", "EVENT_TYPE"])
        for day in range(DAYS):
            for m in range(0, 1440, PERIOD):
                ts = (BASE_DATE + timedelta(days=day, minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
                rows_db = []
                for p in devs:
                    x, y = true_position(p, m, day)
                    x += rng.gauss(0, 30)
                    y += rng.gauss(0, 30)
                    gx = min(n_grid - 1, max(0, round(x / SPACING)))
                    gy = min(n_grid - 1, max(0, round(y / SPACING)))
                    if rng.random() < 0.12:        # 乒乓切换
                        gx = min(n_grid - 1, max(0, gx + rng.choice((-1, 1))))
                        gy = min(n_grid - 1, max(0, gy + rng.choice((-1, 1))))
                    sid = f"{22840 + gy:05d}_{11007 + gx * 3:05d}"
                    ev = "PERIODIC" if rng.random() < 0.88 else (
                        "HANDOVER" if rng.random() < 0.5 else ("CALL" if rng.random() < 0.5 else "DATA"))
                    w.writerow([p["msisdn"], p["imsi"], ts, sid, ev])
                    rows_db.append((p["msisdn"], ts, sid, ev))
                    n_rows += 1
                conn.executemany("INSERT INTO SIGNALING VALUES (?,?,?,?)", rows_db)
    conn.commit()
    conn.execute("CREATE INDEX idx_sig_time ON SIGNALING(START_TIME)")
    conn.commit()
    conn.close()

    # 病例推送文件（原始号码，接入层统一假名化）
    t_from = BASE_DATE.strftime("%Y-%m-%d %H:%M:%S")
    t_to = (BASE_DATE + timedelta(days=DAYS) - timedelta(minutes=PERIOD)).strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.join(smp, "cases_operator.json"), "w", encoding="utf-8") as f:
        json.dump({"cases": [
            {"phone": case0["msisdn"], "alias": "病例1", "infect_from": t_from,
             "infect_to": t_to, "scene": "办公室同事聚集"},
            {"phone": case1["msisdn"], "alias": "病例2", "infect_from": t_from,
             "infect_to": t_to, "scene": "周六商场聚集"},
        ]}, f, ensure_ascii=False, indent=2)

    # 接入配置（profiles）
    common = {"hash_identity": True, "keep_registry": True,
              "station_table": "samples/station_table.csv",
              "base_date": BASE_DATE.strftime("%Y-%m-%d")}
    csv_profile = {"name": "运营商A-离线导出(演示)", "signaling": {
        "type": "csv", "path": "samples/operator_export.csv.gz",
        "delimiter": ",", "encoding": "utf-8", "time_format": "%Y-%m-%d %H:%M:%S",
        "fields": {"device": "MSISDN", "time": "START_TIME", "station": "LAC_CI",
                   "event": "EVENT_TYPE"}},
        "cases": {"type": "file", "path": "samples/cases_operator.json",
                  "time_format": "%Y-%m-%d %H:%M:%S"}, **common}
    sqlite_profile = {"name": "运营商A-数仓库表(演示)", "signaling": {
        "type": "db", "driver": "sqlite", "database": "samples/demo.sqlite",
        "sql": "SELECT MSISDN, START_TIME, LAC_CI, EVENT_TYPE FROM SIGNALING ORDER BY START_TIME",
        "time_format": "%Y-%m-%d %H:%M:%S",
        "fields": {"device": "MSISDN", "time": "START_TIME", "station": "LAC_CI",
                   "event": "EVENT_TYPE"}},
        "cases": {"type": "file", "path": "samples/cases_operator.json"}, **common}
    mysql_profile = {"name": "运营商A-生产数仓(MySQL, 模板, 参数需替换)", "signaling": {
        "type": "db", "driver": "pymysql", "host": "10.x.x.x", "port": 3306,
        "database": "sig_dw", "user": "epi_reader", "password": "<由密钥管理系统注入>",
        "sql": ("SELECT msisdn_hash, start_time, lac_ci FROM signaling_xdr "
                "WHERE start_time >= '{t_from}' AND start_time <= '{t_to}'"),
        "time_format": "%Y-%m-%d %H:%M:%S",
        "fields": {"device": "msisdn_hash", "time": "start_time", "station": "lac_ci"}},
        "cases": {"type": "api", "url": "https://cdc-intranet.example/api/cases",
                  "headers": {"Authorization": "Bearer <token>"},
                  "time_format": "%Y-%m-%d %H:%M:%S",
                  "cache_path": "data/api_cases_cache.json"},
        "hash_identity": False, "keep_registry": False,
        "station_table": "samples/station_table.csv", "base_date": BASE_DATE.strftime("%Y-%m-%d")}
    kafka_profile = {"name": "运营商A-信令实时流(Kafka, 模板, 参数需替换)", "signaling": {
        "type": "kafka", "bootstrap_servers": "10.x.x.x:9092", "topic": "sig_location_event",
        "group_id": "epi-tracing", "time_format": "epoch_ms", "idle_stop_sec": 15,
        "security_protocol": "SASL_PLAINTEXT", "sasl_user": "epi_reader",
        "sasl_pass": "<由密钥管理系统注入>",
        "fields": {"device": "msisdn", "time": "ts", "station": "lac_ci", "event": "evt"}},
        "cases": {"type": "file", "path": "samples/cases_operator.json"}, **common}
    for name, prof_obj in (("operator_csv_demo", csv_profile), ("operator_sqlite_demo", sqlite_profile),
                           ("operator_mysql", mysql_profile), ("operator_kafka", kafka_profile)):
        with open(os.path.join(prof, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(prof_obj, f, ensure_ascii=False, indent=2)

    print(f"样例生成完毕: {n_rows:,} 条信令 / {len(stations)} 个基站 / {N_DEV} 台设备 / 病例 2 名")
    print(f"  样例目录: {smp}")
    print(f"  接入配置: {prof}")


if __name__ == "__main__":
    main()
