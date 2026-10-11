# -*- coding: utf-8 -*-
"""排查结果输出：筛查名单 CSV、接触明细 CSV、汇总报告、算法效果评估、可视化地图。"""
import csv
import os
from collections import defaultdict
from datetime import datetime, timedelta

from .tracing import LEVELS


def _t(base, t_min):
    return (base + timedelta(minutes=t_min)).strftime("%m-%d %H:%M")


def write_screening(outdir, rows, base):
    path = os.path.join(outdir, "screening_result.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["序号", "设备标识(哈希)", "风险等级", "风险度", "累计共处时长(分钟)",
                    "最近距离(米)", "平均距离(米)", "首次接触时间", "末次接触时间",
                    "接触样本数", "主要接触区域", "关联病例(尾号)", "处置建议"])
        for i, r in enumerate(rows, 1):
            w.writerow([i, r["device_hash"], r["level"], r["risk"], r["duration_min"],
                        r["min_dist_m"], r["avg_dist_m"], _t(base, r["first_t"]),
                        _t(base, r["last_t"]), r["n_samples"], r["areas"],
                        r["touched_cases"], r["advice"]])
    return path


def write_events(outdir, contacts, base, rows, limit=20000):
    path = os.path.join(outdir, "contact_events.csv")
    level_of = {r["device_hash"]: r["level"] for r in rows}
    order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
    devs = sorted(contacts, key=lambda d: (order.get(level_of.get(d, "一般接触者"), 2), -len(contacts[d])))
    n = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["接触时间", "病例设备(尾号)", "接触设备(尾号)", "风险等级", "距离(米)"])
        for dev in devs:
            lv = level_of.get(dev, "一般接触者")
            for ts, dist, case, _, _ in contacts[dev]:
                w.writerow([_t(base, int(ts)), case[-4:], dev[-4:], lv, round(dist)])
                n += 1
                if n >= limit:
                    return path
    return path


def evaluate(outdir, truth_path, rows):
    """用生成器留下的真实接触标签评估排查效果（仅演示数据可用）。"""
    if not (truth_path and os.path.exists(truth_path)):
        return None
    truth = {}
    with open(truth_path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            truth[row["device_hash"]] = int(row["true_close"])
    true_set = {d for d, v in truth.items() if v == 1}
    close_set = {r["device_hash"] for r in rows if r["level"] == "密切接触者"}
    comp_set = {r["device_hash"] for r in rows if r["level"] in ("密切接触者", "时空伴随者")}
    all_set = {r["device_hash"] for r in rows}

    def _pr(n, d):
        return f"{n / d * 100:.1f}%" if d else "—"

    hit_close = true_set & close_set
    hit_comp = true_set & comp_set
    return {
        "true_close_total": len(true_set),
        "close_found": len(hit_close),
        "close_recall": _pr(len(hit_close), len(true_set)),
        "comp_found": len(hit_comp),
        "comp_recall": _pr(len(hit_comp), len(true_set)),
        "close_precision": _pr(len(hit_close), len(close_set)) if close_set else "—",
        "comp_precision": _pr(len(hit_comp), len(comp_set)) if comp_set else "—",
        "screened_total": len(all_set),
        "missed": sorted(true_set - all_set),
    }


def write_report(outdir, meta, params, rows, contacts, base, ev):
    counts = defaultdict(int)
    for r in rows:
        counts[r["level"]] += 1
    path = os.path.join(outdir, "report.md")

    lines = ["# 染疫人员接触人群排查报告（模拟数据演示）", ""]
    lines.append(f"- 报告生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"- 模拟确诊时间：{meta.get('confirm_ts', '-')}, 传染期：{meta['infect_from'][:16]} ~ {meta['infect_to'][:16]}")
    lines.append(f"- 信令规模：{meta['devices']} 台设备 / {meta['days']} 天 / {meta['rows']:,} 条记录 / {meta['stations']} 个基站")
    lines.append(f"- 排查参数：时间窗 ±{params['t_window_min']:.0f} 分钟；密接 ≤{params['r_close_m']:.0f}m 且共处 ≥{params['dur_close_min']:.0f} 分钟；"
                 f"时空伴随 ≤{params['r_companion_m']:.0f}m 且共处 ≥{params['dur_companion_min']:.0f} 分钟；一般接触 ≤{params['r_general_m']:.0f}m")
    lines.append("")
    lines.append("## 一、确诊病例与传染期")
    lines.append("")
    lines.append("| 病例 | 场景 | 传染期 |")
    lines.append("|---|---|---|")
    for c in meta["cases_info"]:
        lines.append(f"| {c['alias']} | {c['scene']} | {meta['infect_from'][:16]} ~ {meta['infect_to'][:16]} |")
    lines.append("")
    lines.append("## 二、排查结果统计")
    lines.append("")
    lines.append("| 风险等级 | 人数 | 处置原则 |")
    lines.append("|---|---|---|")
    for lv in ("密切接触者", "时空伴随者", "一般接触者"):
        lines.append(f"| {lv}（{LEVELS[lv]['risk']}风险） | {counts[lv]} | {LEVELS[lv]['advice']} |")
    lines.append(f"| **合计** | **{len(rows)}** | |")
    lines.append("")
    lines.append("## 三、重点风险人员（前 15 名）")
    lines.append("")
    lines.append("| 序号 | 设备标识 | 等级 | 共处时长(分) | 最近距离(m) | 首次接触 | 主要接触区域 |")
    lines.append("|---|---|---|---|---|---|---|")
    for i, r in enumerate(rows[:15], 1):
        lines.append(f"| {i} | `{r['device_hash']}` | {r['level']} | {r['duration_min']} | "
                     f"{r['min_dist_m']} | {_t(base, r['first_t'])} | {r['areas']} |")
    lines.append("")

    if ev:
        lines.append("## 四、算法效果评估（对照模拟真值）")
        lines.append("")
        lines.append(f"- 真实密接（真值轨迹 100m 内共处 ≥30 分钟）：**{ev['true_close_total']} 人**")
        lines.append(f"- 判为“密切接触者”命中 {ev['close_found']} 人，召回率 {ev['close_recall']}，精确率 {ev['close_precision']}")
        lines.append(f"- “密切接触者 + 时空伴随者”合计命中 {ev['comp_found']} 人，召回率 {ev['comp_recall']}，精确率 {ev['comp_precision']}")
        lines.append(f"- 筛查总人数 {ev['screened_total']} 人（含低风险一般接触）")
        if ev["missed"]:
            lines.append(f"- 漏筛 {len(ev['missed'])} 人（设备尾号：{', '.join(d[-4:] for d in ev['missed'][:10])}"
                         f"{'…' if len(ev['missed']) > 10 else ''}），主要受基站定位精度与乒乓切换影响")
        lines.append("")

    lines.append("## 五、接触时间分布")
    lines.append("")
    hour_cnt = defaultdict(int)
    for samples in contacts.values():
        for ts, _, _, _, _ in samples:
            hour_cnt[int((int(ts) // 60) % 24)] += 1
    if hour_cnt:
        mx = max(hour_cnt.values())
        lines.append("| 时段 | 接触样本数 | 分布 |")
        lines.append("|---|---|---|")
        for h in sorted(hour_cnt):
            bar = "█" * max(1, round(hour_cnt[h] / mx * 30))
            lines.append(f"| {h:02d}:00-{h+1:02d}:00 | {hour_cnt[h]} | {bar} |")
    lines.append("")
    lines.append("---")
    lines.append("*本报告数据全部为程序模拟生成，设备标识已哈希脱敏，仅用于公共卫生流调技术教学演示。*")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def draw_map(outdir, meta, trajs_m, rows, case_plans, base):
    """绘制排查示意图（需 matplotlib）。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun"]
    plt.rcParams["axes.unicode_minus"] = False

    fig, ax = plt.subplots(figsize=(10, 10.4), dpi=150)
    # 基站背景：真实数据用实际站址，模拟数据画规则网格
    if meta.get("stations_xy"):
        xs = [p[0] for p in meta["stations_xy"]]
        ys = [p[1] for p in meta["stations_xy"]]
        ax.scatter(xs, ys, s=2, c="#c8c8c8", zorder=1, label=f"基站站址({len(xs)}个)")
    else:
        sp = meta["station_spacing_m"]
        gx = [i * sp / 1000 for i in range(int(meta["area_w_m"] / sp) + 1)]
        gy = [i * sp / 1000 for i in range(int(meta["area_h_m"] / sp) + 1)]
        ax.scatter(gx * len(gy), [y for y in gy for _ in gx], s=1, c="#d0d0d0", zorder=1,
                   label="基站网格")

    # 热点
    for name, (center, radius) in meta["hotspots"].items():
        hx, hy = center
        label = {"A": "商场", "B": "地铁枢纽", "C": "公园"}.get(name, name)
        ax.scatter(hx / 1000, hy / 1000, marker="*", s=220, c="green", zorder=3)
        ax.annotate(f"{label}(r={radius:.0f}m)", (hx / 1000, hy / 1000), xytext=(6, 6),
                    textcoords="offset points", fontsize=9, color="green")

    # 病例轨迹
    for case, (t0, t1) in case_plans.items():
        pts = [(x / 1000, y / 1000) for t, x, y in trajs_m.get(case, ()) if t0 <= t <= t1]
        if pts:
            xs, ys = zip(*pts)
            ax.plot(xs, ys, "-", c="red", lw=1.2, alpha=0.65, zorder=4)
            ax.scatter(xs, ys, s=6, c="red", zorder=4)

    # 接触设备的位置点，按风险着色
    level_of = {r["device_hash"]: r["level"] for r in rows}
    style = {"密切接触者": ("#d62728", "X", 22, 0.9),
             "时空伴随者": ("#ff9f1c", "o", 10, 0.55),
             "一般接触者": ("steelblue", ".", 5, 0.35)}
    plotted = set()
    for r in rows:
        lv = r["level"]
        if lv in plotted:
            continue
        plotted.add(lv)
        ax.scatter([], [], c=style[lv][0], marker=style[lv][1], s=style[lv][2],
                   alpha=style[lv][3], label=f"{lv}（{sum(1 for x in rows if x['level'] == lv)}人）")
    # 重新遍历取各设备轨迹点中接触时段附近的点
    from collections import defaultdict as dd
    contact_pts = dd(list)
    for r in rows:
        dev = r["device_hash"]
        for t, x, y in trajs_m.get(dev, ()):
            if r["first_t"] - 60 <= t <= r["last_t"] + 60:
                contact_pts[r["level"]].append((x / 1000, y / 1000))
    for lv, pts in contact_pts.items():
        if not pts:
            continue
        xs, ys = zip(*pts[:3000])
        ax.scatter(xs, ys, c=style[lv][0], marker=style[lv][1], s=style[lv][2],
                   alpha=style[lv][3], zorder=5)

    ax.plot([], [], c="red", lw=1.5, label="病例传染期轨迹")
    ax.set_xlabel("X (km)")
    ax.set_ylabel("Y (km)")
    title_suffix = meta.get("source_name") or "模拟数据"
    ax.set_title(f"基于手机信令的染疫人员接触人群排查示意图（{title_suffix}）")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.09), ncol=3,
              fontsize=8, framealpha=0.9)
    ax.set_xlim(-0.3, meta["area_w_m"] / 1000 + 0.3)
    ax.set_ylim(-0.3, meta["area_h_m"] / 1000 + 0.3)
    ax.grid(alpha=0.15)
    fig.tight_layout()
    path = os.path.join(outdir, "tracing_map.png")
    fig.savefig(path)
    plt.close(fig)
    return path
