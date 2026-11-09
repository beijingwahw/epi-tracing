# -*- coding: utf-8 -*-
"""排查结果输出 v2：筛查名单 CSV、接触明细 CSV、汇总报告、效果评估、
可视化地图（SVG 零依赖 + matplotlib 可选增强）。

v2 变化：
  - 筛查名单新增：风险分(0-100)、场景标签、中位距离、近距样本占比；
  - 评估升级：分级混淆矩阵、精确率/召回率/F1（calibrate.metrics_from_rows），
    报告如实呈现信令初筛"宽进"特性与两级复核流程的必要性；
  - 新增章节：聚集性与传播网络（聚集簇 / 二代接触 / 传播风险节点）；
  - 地图兜底：tracing_map.svg 任何环境必有，PNG 在 matplotlib 存在时输出。
"""
import csv
import os
from collections import defaultdict
from datetime import datetime, timedelta

from . import svgmap
from .calibrate import metrics_from_rows, pr_curve
from .tracing import LEVELS


def _t(base, t_min):
    return (base + timedelta(minutes=t_min)).strftime("%m-%d %H:%M")


def write_screening(outdir, rows, base):
    path = os.path.join(outdir, "screening_result.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["序号", "设备标识(哈希)", "风险等级", "风险度", "累计共处时长(分钟)",
                    "最近距离(米)", "平均距离(米)", "首次接触时间", "末次接触时间",
                    "接触样本数", "主要接触区域", "关联病例(尾号)", "处置建议",
                    "风险分(0-100)", "场景标签", "中位距离(米)", "近距样本占比"])
        for i, r in enumerate(rows, 1):
            w.writerow([i, r["device_hash"], r["level"], r["risk"], r["duration_min"],
                        r["min_dist_m"], r["avg_dist_m"], _t(base, r["first_t"]),
                        _t(base, r["last_t"]), r["n_samples"], r["areas"],
                        r["touched_cases"], r["advice"],
                        r.get("score", ""), r.get("scene", ""),
                        r.get("median_dist_m", ""), r.get("frac_near", "")])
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
            for ts, dist, case, *_ in contacts[dev]:
                w.writerow([_t(base, int(ts)), case[-4:], dev[-4:], lv, round(dist)])
                n += 1
                if n >= limit:
                    return path
    return path


def evaluate(outdir, truth_path, rows):
    """用真值标签评估排查效果（仅演示数据可用）。

    返回 v1 兼容键 + v2 指标（混淆矩阵 / F1 / PR 曲线）。
    """
    if not (truth_path and os.path.exists(truth_path)):
        return None
    truth = {}
    with open(truth_path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            truth[row["device_hash"]] = int(row["true_close"] or 0)
    m = metrics_from_rows(rows, truth)

    def _pct(x):
        return f"{x * 100:.1f}%"

    points, auc = pr_curve(rows, truth)
    # 分级核实工作曲线：按风险分从高到低核实的命中情况（流调排班依据）
    ranked = sorted(rows, key=lambda r: -r.get("score", 0))
    at_k = []
    for k in (10, 20, 40, 75, 150):
        if k <= len(ranked):
            hits = sum(1 for r in ranked[:k] if truth.get(r["device_hash"]) == 1)
            at_k.append({"k": k, "tp": hits, "precision": round(hits / k, 4)})
    bands = []
    for lo, hi in ((90, 101), (60, 90), (30, 60), (0, 30)):
        sel = [r for r in rows if lo <= r.get("score", 0) < hi]
        if not sel:
            continue
        tp = sum(1 for r in sel if truth.get(r["device_hash"]) == 1)
        bands.append({"lo": lo, "hi": min(hi, 100), "n": len(sel), "tp": tp,
                      "precision": round(tp / len(sel), 4)})
    ev = {
        # v1 兼容键
        "true_close_total": m["true_close_total"],
        "close_found": m["close"]["tp"],
        "close_recall": _pct(m["close"]["recall"]),
        "comp_found": m["comp"]["tp"],
        "comp_recall": _pct(m["comp"]["recall"]),
        "close_precision": _pct(m["close"]["precision"]),
        "comp_precision": _pct(m["comp"]["precision"]),
        "screened_total": m["screened_total"],
        "missed": m["missed"],
        # v2 指标
        "metrics": m,
        "pr": {"auc": auc, "points": points},
        "at_k": at_k,
        "bands": bands,
    }
    return ev


def write_report(outdir, meta, params, rows, contacts, base, ev, net=None):
    counts = defaultdict(int)
    for r in rows:
        counts[r["level"]] += 1
    scenes = defaultdict(int)
    for r in rows:
        if r.get("scene"):
            scenes[r["scene"]] += 1
    path = os.path.join(outdir, "report.md")

    lines = ["# 染疫人员接触人群排查报告（模拟数据演示）", ""]
    lines.append(f"- 报告生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"- 模拟确诊时间：{meta.get('confirm_ts', '-')}, 传染期：{meta['infect_from'][:16]} ~ {meta['infect_to'][:16]}")
    lines.append(f"- 信令规模：{meta['devices']} 台设备 / {meta['days']} 天 / {meta['rows']:,} 条记录 / {meta['stations']} 个基站")
    lines.append(f"- 排查参数：时间窗 ±{params['t_window_min']:.0f} 分钟；密接 ≤{params['r_close_m']:.0f}m 且共处 ≥{params['dur_close_min']:.0f} 分钟；"
                 f"时空伴随 ≤{params['r_companion_m']:.0f}m 且共处 ≥{params['dur_companion_min']:.0f} 分钟；一般接触 ≤{params['r_general_m']:.0f}m")
    lines.append(f"- 风险评分：GAEN 式加权（距离衰减 × 场景修正，夜间同站 ×0.6、共行 ×1.3），τ={params['dur_close_min']:.0f} 分钟")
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
    if scenes:
        lines.append("")
        lines.append("接触场景构成：" + "、".join(f"{k} {v} 人" for k, v in
                                              sorted(scenes.items(), key=lambda kv: -kv[1])))
    lines.append("")
    lines.append("## 三、重点风险人员（前 15 名，按风险分排序）")
    lines.append("")
    lines.append("| 序号 | 设备标识 | 等级 | 风险分 | 场景 | 共处时长(分) | 最近距离(m) | 首次接触 | 主要接触区域 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(rows[:15], 1):
        lines.append(f"| {i} | `{r['device_hash']}` | {r['level']} | {r.get('score', '—')} | "
                     f"{r.get('scene', '—')} | {r['duration_min']} | "
                     f"{r['min_dist_m']} | {_t(base, r['first_t'])} | {r['areas']} |")
    lines.append("")
    lines.append("> 风险分 = 100×(1-exp(-Σ 加权共处分钟/τ))：63 分≈恰好踩线达密接标准，86 分≈双倍时长证据，同级内分数越高越优先流调。")

    if ev:
        m = ev["metrics"]
        lines.append("")
        lines.append("## 四、算法效果评估（对照模拟真值）")
        lines.append("")
        lines.append(f"- 真实密接（真值轨迹 100m 内共处 ≥30 分钟）：**{m['true_close_total']} 人**")
        lines.append("")
        lines.append("| 口径 | 判定人数 | 命中 | 误报 | 漏报 | 精确率 | 召回率 | F1 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for name, label in (("close", "判为密接"), ("comp", "判为密接+伴随")):
            c = m[name]
            lines.append(f"| {label} | {c['flagged']} | {c['tp']} | {c['fp']} | {c['fn']} | "
                         f"{c['precision']*100:.1f}% | {c['recall']*100:.1f}% | {c['f1']:.3f} |")
        lines.append("")
        lines.append(f"- 按风险分排序核实的 PR-AUC：**{ev['pr']['auc']:.3f}**（先核高分人员，单位核实量换回的真密接更多）")
        if ev.get("at_k"):
            lines.append("- **分级核实工作曲线**（按风险分从高到低核实的命中率，流调排班依据）：")
            lines.append("")
            lines.append("| 核实到第 k 人 | " + " | ".join(str(a["k"]) for a in ev["at_k"]) + " |")
            lines.append("|---|" + "---|" * len(ev["at_k"]))
            lines.append("| 命中真密接 | " + " | ".join(
                f"{a['tp']}（{a['precision']*100:.0f}%）" for a in ev["at_k"]) + " |")
        if ev.get("bands"):
            lines.append("")
            lines.append("| 风险分档 | 人数 | 真密接 | 档内精确率 |")
            lines.append("|---|---|---|---|")
            for b in ev["bands"]:
                lines.append(f"| {b['lo']}~{b['hi']} 分 | {b['n']} | {b['tp']} | {b['precision']*100:.1f}% |")
        lines.append(f"- 筛查总人数 {m['screened_total']} 人（含低风险一般接触）")
        if m["missed"]:
            lines.append(f"- 漏筛 {len(m['missed'])} 人（设备尾号：{', '.join(d[-4:] for d in m['missed'][:10])}"
                         f"{'…' if len(m['missed']) > 10 else ''}），主要受基站定位精度与乒乓切换影响")
        lines.append("- 信令初筛刻意「宽进」（高召回、低精确），精确率的代价由「流调复核」二级流程消化；"
                     "可用 `python main.py calibrate` 对照真值自动寻优阈值。")

    if net:
        lines.append("")
        lines.append("## 五、聚集性与传播网络")
        lines.append("")
        st = net["stats"]
        lines.append(f"- 接触网络：病例接触边 {len(net['case_edges'])} 条 / 同处关联边 {st['dev_edges']} 条"
                     f"（重点设备 {st['focus']} 台）/ 二代接触线索 {st['secondary']} 人")
        if net["clusters"]:
            lines.append("")
            lines.append("### 聚集性疫情簇（病例锚定共现场景，≥3 人）")
            lines.append("")
            lines.append("| 簇 | 人数 | 网格 | 第几天 | 时段 | 场景累计共处(人·分) | 人均共处(分) | 关联病例(尾号) |")
            lines.append("|---|---|---|---|---|---|---|---|")
            for i, c in enumerate(net["clusters"][:8], 1):
                span = f"{_t(base, c['t_from'])} ~ {_t(base, c['t_to'])}" if c["t_from"] is not None else "—"
                lines.append(f"| 簇{i} | {c['size']} | {c['cell']} | 第{c['day'] + 1}天 | {span} | "
                             f"{c['total_dur']:,} | {c['avg_dur']} | {c['via_cases'] or '—'} |")
            lines.append("")
            lines.append("> 以（天, 网格）为场景键、与病例近距（≤800m）共处 ≥10 分钟为成员："
                         "商场/办公室等聚集场景呈集中时段的密集共处，应作为整体转运/管控单元；"
                         "居住圈场景（全天时段）反映基站覆盖区粒度下的同区域共处，"
                         "需流调结合楼栋/单元进一步区分。")
        if net["secondary"]:
            lines.append("")
            lines.append(f"- **二代接触线索 {len(net['secondary'])} 人**：与密接者共处但未被病例排查直接命中"
                         "（信号漏采或时段错开），建议纳入二次排查。前 10：")
            for s in net["secondary"][:10]:
                lines.append(f"  - `{s['dev']}`（经由 `{s['via'][-4:]}`，共处 {s['dur']} 分钟 / 最近 {s['dist']}m）")
        if net["top_nodes"]:
            lines.append("")
            lines.append("### 传播风险节点（按累计共处强度 Top5）")
            lines.append("")
            for n in net["top_nodes"][:5]:
                lines.append(f"- `{n['dev']}`：强度 {n['strength']} 分钟 / 关联 {n['degree']} 人")

    lines.append("")
    lines.append("## 六、接触时间分布")
    lines.append("")
    hour_cnt = defaultdict(int)
    for samples in contacts.values():
        for ts, *_ in samples:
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
    """排查示意图：SVG 零依赖必有 + matplotlib PNG 可选增强。

    返回 (svg_path, png_path)，png_path 在无 matplotlib 时为 None。
    """
    svg_path = svgmap.draw_map_svg(outdir, meta, trajs_m, rows, case_plans, base)
    png_path = None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return svg_path, None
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
    style = {"密切接触者": ("#d62728", "X", 22, 0.9),
             "时空伴随者": ("#ff9f1c", "o", 10, 0.55),
             "一般接触者": ("steelblue", ".", 5, 0.35)}
    counts = defaultdict(int)
    for r in rows:
        counts[r["level"]] += 1
    for lv, st in style.items():
        if counts[lv]:
            ax.scatter([], [], c=st[0], marker=st[1], s=st[2], alpha=st[3],
                       label=f"{lv}（{counts[lv]}人）")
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
    png_path = os.path.join(outdir, "tracing_map.png")
    fig.savefig(png_path)
    plt.close(fig)
    return svg_path, png_path
