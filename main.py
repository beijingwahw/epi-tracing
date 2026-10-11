# -*- coding: utf-8 -*-
"""基于手机信令定位的染疫人员接触人群排查系统（教学演示）。

数据接入方式：
  A. 模拟数据演示     python main.py demo
  B. 真实运营商数据   python main.py trace --profile profiles/operator_csv_demo.json
     （或先落地再排查） python main.py ingest --profile ... && python main.py trace --data data/real_signaling.csv.gz --cases-file data/real_cases.json
  C. 运营商侧反查     python main.py reidentify --registry secrets/registry.json --screening output/screening_result.csv
"""
import argparse
import csv
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import datagen, report, tracing
from src.adapters import (build_case_source, build_signaling_source, build_station_table,
                          load_profile, load_trajectories)
from src.adapters.security import Registry, SecurityGate

ROOT = os.path.dirname(os.path.abspath(__file__))


def _utf8_stdout():
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def add_threshold_args(ap):
    ap.add_argument("--t-window", type=float, default=tracing.DEFAULTS["t_window_min"],
                    help="时空耦合时间窗/分钟 (默认 %(default)s)")
    ap.add_argument("--r-close", type=float, default=tracing.DEFAULTS["r_close_m"],
                    help="密接判定半径/米 (默认 %(default)s)")
    ap.add_argument("--r-companion", type=float, default=tracing.DEFAULTS["r_companion_m"],
                    help="时空伴随判定半径/米 (默认 %(default)s)")
    ap.add_argument("--r-general", type=float, default=tracing.DEFAULTS["r_general_m"],
                    help="一般接触排查半径/米 (默认 %(default)s)")
    ap.add_argument("--dur-close", type=float, default=tracing.DEFAULTS["dur_close_min"],
                    help="密接最短共处时长/分钟 (默认 %(default)s)")
    ap.add_argument("--dur-companion", type=float, default=tracing.DEFAULTS["dur_companion_min"],
                    help="伴随最短共处时长/分钟 (默认 %(default)s)")
    ap.add_argument("--period", type=float, default=tracing.DEFAULTS["period_min"],
                    help="信令上报周期/分钟 (默认 %(default)s)")
    return ap


def params_from(args):
    return {
        "t_window_min": args.t_window,
        "r_close_m": args.r_close,
        "r_companion_m": args.r_companion,
        "r_general_m": args.r_general,
        "dur_close_min": args.dur_close,
        "dur_companion_min": args.dur_companion,
        "period_min": args.period,
    }


def _print_summary(rows, base_date, ev):
    counts = {}
    for r in rows:
        counts[r["level"]] = counts.get(r["level"], 0) + 1
    print("\n==== 排查结果汇总 ====")
    for lv in ("密切接触者", "时空伴随者", "一般接触者"):
        print(f"  {lv}: {counts.get(lv, 0)} 人")
    print(f"  合计: {len(rows)} 人")
    if rows:
        from datetime import timedelta as _td
        print("\n重点风险人员 TOP10:")
        print(f"  {'设备标识':<18}{'等级':<8}{'共处/分':>7}{'最近/m':>8}  首次接触")
        for r in rows[:10]:
            ft = (base_date + _td(minutes=r["first_t"])).strftime("%m-%d %H:%M")
            print(f"  {r['device_hash']:<18}{r['level']:<8}{r['duration_min']:>7}{r['min_dist_m']:>8}  {ft}")
    if ev:
        print("\n效果评估(对照模拟真值): 真实密接 %d 人, 高风险命中 %s (召回 %s), 高+中命中 %s (召回 %s)" % (
            ev["true_close_total"], ev["close_found"], ev["close_recall"], ev["comp_found"], ev["comp_recall"]))


def run_pipeline(out_dir, trajs, base_date, case_plans, meta, params, truth_path=None, gate=None):
    """排查与输出。

    trajs      : {device: [(t分钟, lon, lat), ...]}
    case_plans : {device: (t_from, t_to)} 分钟窗口
    """
    print(f"[1/3] 设备数 {len(trajs)}, 病例 {len(case_plans)} 名, 基准时刻 {base_date}")
    trajs_m = tracing.to_meters(trajs, meta["lon0"], meta["lat0"])

    print("[2/3] 时空交集排查 ...")
    rows, contacts = tracing.trace(trajs_m, case_plans, params)

    os.makedirs(out_dir, exist_ok=True)
    print("[3/3] 输出结果 ...")
    p1 = report.write_screening(out_dir, rows, base_date)
    p2 = report.write_events(out_dir, contacts, base_date, rows)
    ev = report.evaluate(out_dir, truth_path, rows) if truth_path else None
    p3 = report.write_report(out_dir, meta, params, rows, contacts, base_date, ev)
    p4 = report.draw_map(out_dir, meta, trajs_m, rows, case_plans, base_date)

    print("完成。结果文件：")
    for p in (p1, p2, p3, p4):
        if p:
            print("      -", p)
    if gate:
        gate.audit("trace", {"cases": len(case_plans), "screened": len(rows),
                             "levels": {lv: sum(1 for r in rows if r["level"] == lv)
                                        for lv in ("密切接触者", "时空伴随者", "一般接触者")}})
    _print_summary(rows, base_date, ev)
    return rows


# ---------------------------------------------------------------- 模拟演示
def cmd_demo(args):
    data_dir = os.path.join(ROOT, args.datadir)
    out_dir = os.path.join(ROOT, args.outdir)
    os.makedirs(data_dir, exist_ok=True)

    print(f"[0/3] 生成模拟信令数据: {args.devices} 设备 x {args.days} 天 (seed={args.seed}) ...")
    meta = datagen.generate(data_dir, devices=args.devices, days=args.days, seed=args.seed)
    print(f"      信令 {meta['rows']:,} 条 -> {meta['signaling']}")

    with open(meta["cases"], encoding="utf-8") as f:
        cases_meta = json.load(f)
    base_date = datetime.strptime(cases_meta["base_date"], "%Y-%m-%d %H:%M:%S")
    t0 = int((datetime.strptime(cases_meta["infect_from"], "%Y-%m-%d %H:%M:%S") - base_date).total_seconds() // 60)
    t1 = int((datetime.strptime(cases_meta["infect_to"], "%Y-%m-%d %H:%M:%S") - base_date).total_seconds() // 60)
    case_plans = {c["device_hash"]: (t0, t1) for c in cases_meta["cases"]}
    meta.update(cases_info=cases_meta["cases"], infect_from=cases_meta["infect_from"],
                infect_to=cases_meta["infect_to"], confirm_ts=cases_meta["confirm_ts"])

    print(f"[1/3] 读取信令: {meta['signaling']}")
    trajs = tracing.load_signaling(meta["signaling"], base_date)
    run_pipeline(out_dir, trajs, base_date, case_plans, meta, params_from(args), truth_path=meta["truth"])


# ------------------------------------------------------- 运营商数据接入/排查
def _load_case_infos(profile, cases_file, root, gate):
    cfg = {"type": "file", "path": cases_file} if cases_file else profile.get("cases")
    if not cfg:
        raise ValueError("缺少病例信息源: profile.cases 或 --cases-file")
    src = build_case_source(cfg, root)
    infos = [c for c in src.iter_cases() if c.device]
    if gate and gate.enabled:
        for c in infos:
            c.device = gate.pseudonymize(c.device)
    return infos


def _meta_from_profile(profile, station_table, trajs, case_infos, base_date):
    """由基站表/轨迹包围盒构建排查与制图所需的 meta（真实数据路径）。"""
    import math as _m
    lon0 = lat0 = None
    stations_xy = None
    if station_table is not None and hasattr(station_table, "_pos"):
        bbox = station_table.bbox()
        if bbox:
            lon0, lat0, max_lon, max_lat = bbox
            kx = 111320.0 * _m.cos(_m.radians(lat0 + (max_lat - lat0) / 2))
            ky = 110540.0
            stations_xy = [((lo - lon0) * kx / 1000.0, (la - lat0) * ky / 1000.0)
                           for lo, la in station_table._pos.values()]
            w_m = (max_lon - lon0) * kx
            h_m = (max_lat - lat0) * ky
    if lon0 is None:                                # 无基站表时退化为轨迹包围盒
        lons = [lo for pts in trajs.values() for _, lo, _ in pts]
        lats = [la for pts in trajs.values() for _, _, la in pts]
        lon0, lat0 = min(lons), min(lats)
        max_lon, max_lat = max(lons), max(lats)
        kx = 111320.0 * _m.cos(_m.radians(lat0 + (max_lat - lat0) / 2))
        w_m = (max_lon - lon0) * kx
        h_m = (max_lat - lat0) * 110540.0
    return {
        "devices": len(trajs), "days": 1, "rows": 0,
        "stations": station_table.size() if station_table else 0,
        "station_spacing_m": 0,
        "lon0": lon0, "lat0": lat0, "area_w_m": w_m, "area_h_m": h_m,
        "hotspots": {}, "stations_xy": stations_xy,
        "cases_info": [{"alias": c.alias or c.device[-4:], "scene": c.scene, "device_hash": c.device}
                       for c in case_infos],
        "infect_from": min((c.infect_from for c in case_infos if c.infect_from),
                           default=base_date).strftime("%Y-%m-%d %H:%M"),
        "infect_to": max((c.infect_to for c in case_infos if c.infect_to),
                         default=base_date).strftime("%Y-%m-%d %H:%M"),
        "source_name": profile.get("name", "外部数据源"),
    }


def cmd_ingest(args):
    """把外部数据源落地为规范信令（脱敏后），供反复排查使用。"""
    profile = load_profile(args.profile)
    gate = SecurityGate.from_profile(profile, ROOT)
    station_table = build_station_table(profile, ROOT)
    case_infos = _load_case_infos(profile, args.cases_file, ROOT, gate)

    print(f"[1/3] 连接数据源: {profile.get('name', args.profile)}")
    src = build_signaling_source(profile, ROOT)
    print("[2/3] 读取 -> 基站定位 -> 脱敏 ...")
    trajs, stats, registry = load_trajectories(
        src, station_table, gate,
        keep_raw=bool(profile.get("keep_registry", False)), full=True)
    src.close()
    print(f"      记录 {stats['records']:,} / 设备 {stats['devices']} / "
          f"未知基站 {stats['unknown_station']} / 无位置 {stats['no_position']} / "
          f"乒乓合并 {stats['pingpong_merged']}")
    if stats["records"] == 0:
        print("未读到任何有效记录，请检查 profile 字段映射与时间格式。")
        return

    os.makedirs(args.datadir_abs, exist_ok=True)
    out_sig = os.path.join(args.datadir_abs, "real_signaling.csv.gz")
    import gzip
    with gzip.open(out_sig, "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "device_hash", "station_id", "lon", "lat", "event"])
        for dev, pts in trajs.items():
            for ts, lon, lat, st, ev in pts:
                w.writerow([ts.strftime("%Y-%m-%d %H:%M:%S"), dev, st or "",
                            f"{lon:.6f}", f"{lat:.6f}", ev or ""])

    base_date = min((c.infect_from for c in case_infos if c.infect_from), default=None)
    base_str = (base_date or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    meta = _meta_from_profile(profile, station_table, trajs, case_infos, base_date)
    meta.update(rows=stats["records"], devices=stats["devices"])
    with open(os.path.join(args.datadir_abs, "real_meta.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in meta.items() if k != "stations_xy"}, f,
                  ensure_ascii=False, indent=2, default=str)

    out_cases = os.path.join(args.datadir_abs, "real_cases.json")
    with open(out_cases, "w", encoding="utf-8") as f:
        json.dump({"base_date": base_str,
                   "cases": [{"device_hash": c.device, "alias": c.alias, "scene": c.scene,
                              "infect_from": c.infect_from.strftime("%Y-%m-%d %H:%M:%S"),
                              "infect_to": c.infect_to.strftime("%Y-%m-%d %H:%M:%S")}
                             for c in case_infos if c.infect_from and c.infect_to]},
                  f, ensure_ascii=False, indent=2)

    if registry:
        reg = Registry(os.path.join(ROOT, profile.get("registry_path", "secrets/registry.json")))
        reg.update(registry)
        print(f"      运营商侧反查表已更新: {reg.path}（共 {len(reg)} 条, 请存放于隔离环境）")

    gate.audit("ingest", {"profile": args.profile, "records": stats["records"],
                          "devices": stats["devices"], "out": out_sig})
    print(f"[3/3] 落地完成: {out_sig}")
    print(f"      病例文件: {out_cases}（已脱敏）")
    print(f"      后续排查: python main.py trace --data {out_sig} --cases-file {out_cases}")


def cmd_trace(args):
    out_dir = os.path.join(ROOT, args.outdir)

    if args.profile:                                # 真实数据源直连排查
        profile = load_profile(args.profile)
        gate = SecurityGate.from_profile(profile, ROOT)
        station_table = build_station_table(profile, ROOT)
        case_infos = _load_case_infos(profile, args.cases_file, ROOT, gate)
        if not case_infos:
            raise ValueError("病例信息源为空")
        base_date = datetime.strptime(profile["base_date"], "%Y-%m-%d") \
            if profile.get("base_date") else \
            min(c.infect_from for c in case_infos if c.infect_from)

        def _t(c):
            return int((c - base_date).total_seconds() // 60)
        case_plans = {c.device: (_t(c.infect_from), _t(c.infect_to))
                      for c in case_infos if c.infect_from and c.infect_to}
        tw = (min(c.infect_from for c in case_infos).strftime("%Y-%m-%d %H:%M:%S"),
              max(c.infect_to for c in case_infos).strftime("%Y-%m-%d %H:%M:%S"))
        print(f"[0/3] 连接数据源: {profile.get('name', args.profile)}")
        src = build_signaling_source(profile, ROOT, time_window=tw, limit=args.limit)
        trajs_dt, stats, _ = load_trajectories(src, station_table, gate)
        src.close()
        print(f"      记录 {stats['records']:,} / 设备 {stats['devices']} / "
              f"未知基站 {stats['unknown_station']} / 无位置 {stats['no_position']} / "
              f"乒乓合并 {stats['pingpong_merged']}")
        if stats["records"] == 0:
            print("未读到任何有效记录，请检查 profile 字段映射与时间格式。")
            return
        trajs = {d: [(int((ts - base_date).total_seconds() // 60), lo, la)
                     for ts, lo, la in pts] for d, pts in trajs_dt.items()}
        meta = _meta_from_profile(profile, station_table, trajs, case_infos, base_date)
        meta.update(area_w_m=max(meta["area_w_m"], 1.0), area_h_m=max(meta["area_h_m"], 1.0),
                    devices=stats["devices"], rows=stats["records"])
        run_pipeline(out_dir, trajs, base_date, case_plans, meta, params_from(args), gate=gate)
        return

    # 落地文件排查（规范格式 / ingest 产物）
    if args.cases_file:
        with open(args.cases_file, encoding="utf-8") as f:
            cj = json.load(f)
        base_date = datetime.strptime(cj["base_date"], "%Y-%m-%d %H:%M:%S")
        case_plans = {c["device_hash"]: (
            int((datetime.strptime(c["infect_from"], "%Y-%m-%d %H:%M:%S") - base_date).total_seconds() // 60),
            int((datetime.strptime(c["infect_to"], "%Y-%m-%d %H:%M:%S") - base_date).total_seconds() // 60))
            for c in cj["cases"]}
        meta_extra = [{"alias": c.get("alias", ""), "scene": c.get("scene", ""),
                       "device_hash": c["device_hash"]} for c in cj["cases"]]
    else:
        if not (args.data and args.cases and args.base):
            raise ValueError("需要 --profile, 或 --data+--cases+--base, 或 --data+--cases-file")
        base_date = datetime.strptime(args.base, "%Y-%m-%d")
        t0 = int((datetime.strptime(args.t_from, "%Y-%m-%d %H:%M") - base_date).total_seconds() // 60)
        t1 = int((datetime.strptime(args.t_to, "%Y-%m-%d %H:%M") - base_date).total_seconds() // 60)
        case_plans = {d.strip(): (t0, t1) for d in args.cases.split(",") if d.strip()}
        meta_extra = [{"alias": d[-4:], "scene": "外部指定", "device_hash": d} for d in case_plans]

    sig = args.data if args.data and os.path.isabs(args.data) else os.path.join(ROOT, args.data or "")
    data_dir = os.path.dirname(sig)
    print(f"[0/3] 读取信令: {sig}")
    trajs = tracing.load_signaling(sig, base_date)

    meta = {
        "devices": len(trajs), "days": 1, "rows": 0, "stations": 0,
        "station_spacing_m": 0, "lon0": 121.4, "lat0": 31.2,
        "area_w_m": 10000, "area_h_m": 9600, "hotspots": {},
        "cases_info": meta_extra,
        "infect_from": args.t_from if hasattr(args, "t_from") and args.t_from else "",
        "infect_to": "",
    }
    mp = os.path.join(data_dir, "real_meta.json")
    if os.path.exists(mp):
        with open(mp, encoding="utf-8") as f:
            meta.update({k: v for k, v in json.load(f).items()})
        import math as _m
        lon0, lat0 = meta["lon0"], meta["lat0"]
        kx = 111320.0 * _m.cos(_m.radians(lat0))
        ky = 110540.0
        seen_pos, st_xy = set(), []
        for pts in trajs.values():
            for _, lo, la in pts:
                key = (lo, la)
                if key not in seen_pos:
                    seen_pos.add(key)
                    st_xy.append(((lo - lon0) * kx / 1000.0, (la - lat0) * ky / 1000.0))
        meta["stations_xy"] = st_xy
        if seen_pos:
            lons = [p[0] for p in seen_pos]
            lats = [p[1] for p in seen_pos]
            meta["area_w_m"] = (max(lons) - min(lons)) * kx
            meta["area_h_m"] = (max(lats) - min(lats)) * ky
    run_pipeline(out_dir, trajs, base_date, case_plans, meta, params_from(args))


def cmd_reidentify(args):
    """运营商侧动作：把疾控回传的筛查名单（假名）反查为真实号码。"""
    reg = Registry(os.path.join(ROOT, args.registry) if not os.path.isabs(args.registry) else args.registry)
    ids = []
    if args.ids:
        ids = [s.strip() for s in args.ids.split(",") if s.strip()]
    elif args.screening:
        with open(args.screening, encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f)]
        lv_order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
        rows.sort(key=lambda r: (lv_order.get(r["风险等级"], 3), -int(r["累计共处时长(分钟)"])))
        ids = [r["设备标识(哈希)"] for r in rows[:args.top]]
    if not ids:
        raise ValueError("请通过 --ids 或 --screening 提供待反查假名")
    mapping = reg.reidentify(ids)
    miss = sum(1 for v in mapping.values() if not v)
    out_dir = os.path.join(ROOT, "output")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "reidentified.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["假名(设备哈希)", "原始号码", "反查时间"])
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for p, raw in mapping.items():
            w.writerow([p, raw or "（反查表中无记录）", stamp])
    print(f"反查完成: {len(ids)} 条, 未命中 {miss} 条 -> {out}")
    print("⚠️ 反查结果属受控个人信息，仅限运营商按授权向管控部门提供，禁止扩散。")
    gate = SecurityGate.from_profile({"hash_identity": True}, ROOT,
                                     audit_path=os.path.join(ROOT, "audit", "audit.log"),
                                     actor="operator_registry")
    gate.audit("reidentify", {"count": len(ids), "missed": miss, "source":
                              args.screening or "--ids"})


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="基于手机信令的染疫人员接触人群排查系统（教学演示）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = add_threshold_args(sub.add_parser("demo", help="生成模拟数据并一键演示排查"))
    d.add_argument("--devices", type=int, default=2000)
    d.add_argument("--days", type=int, default=3)
    d.add_argument("--seed", type=int, default=42)
    d.add_argument("--datadir", default="data")
    d.add_argument("--outdir", default="output")
    d.set_defaults(func=cmd_demo)

    t = add_threshold_args(sub.add_parser("trace", help="排查: --profile 直连数据源 / --data 落地文件"))
    t.add_argument("--profile", help="接入配置 profiles/*.json（真实运营商数据）")
    t.add_argument("--data", help="信令文件路径 (csv / csv.gz)")
    t.add_argument("--cases", help="确诊设备哈希, 逗号分隔")
    t.add_argument("--cases-file", help="病例文件 (ingest 产物 real_cases.json)")
    t.add_argument("--base", help="数据基准日期, 如 2026-10-09")
    t.add_argument("--from", dest="t_from", default="2026-10-09 00:00", help="传染期开始")
    t.add_argument("--to", dest="t_to", default="2026-10-11 23:45", help="传染期结束")
    t.add_argument("--limit", type=int, default=None, help="调试: 只读前 N 条记录")
    t.add_argument("--datadir", default="data")
    t.add_argument("--outdir", default="output")
    t.set_defaults(func=cmd_trace)

    g = sub.add_parser("ingest", help="外部数据源 -> 脱敏 -> 规范信令落地")
    g.add_argument("--profile", required=True, help="接入配置 profiles/*.json")
    g.add_argument("--cases-file", default=None, help="覆盖 profile 中的病例文件")
    g.add_argument("--datadir", default="data")
    g.set_defaults(func=cmd_ingest)

    r = sub.add_parser("reidentify", help="运营商侧: 筛查名单假名 -> 真实号码（受控操作）")
    r.add_argument("--registry", default="secrets/registry.json")
    r.add_argument("--ids", default=None, help="逗号分隔的假名列表")
    r.add_argument("--screening", default=None, help="筛查名单 CSV (output/screening_result.csv)")
    r.add_argument("--top", type=int, default=20, help="从筛查名单反查前 N 名")
    r.set_defaults(func=cmd_reidentify)

    args = ap.parse_args()
    if hasattr(args, "datadir") and not hasattr(args, "datadir_abs"):
        args.datadir_abs = os.path.join(ROOT, args.datadir)
    args.func(args)


if __name__ == "__main__":
    main()
