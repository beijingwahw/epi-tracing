# -*- coding: utf-8 -*-
"""零依赖排查示意图（SVG）：无 matplotlib 环境下的地图兜底输出。

内容与 matplotlib 版 tracing_map.png 等价：基站网格、热点、病例传染期
轨迹、三级接触人员散点。纯标准库拼 SVG 字符串，任何环境可用，
浏览器/办公软件直接打开，且可无损缩放。
"""
import os
from collections import defaultdict as dd

STYLE = {"密切接触者": ("#d62728", "X", 4.5, 0.9),
         "时空伴随者": ("#ff9f1c", "o", 3.0, 0.6),
         "一般接触者": ("steelblue", "o", 1.8, 0.4)}

HOTSPOT_LABEL = {"A": "商场", "B": "地铁枢纽", "C": "公园"}


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def draw_map_svg(outdir, meta, trajs_m, rows, case_plans, base):
    """渲染 tracing_map.svg，返回路径。"""
    W = 1000.0
    ml, mr, mt, mb = 56.0, 16.0, 46.0, 62.0        # 边距（px）
    area_w = max(meta.get("area_w_m", 10000.0), 1.0) / 1000.0
    area_h = max(meta.get("area_h_m", 9600.0), 1.0) / 1000.0
    scale = (W - ml - mr) / area_w
    H = mt + mb + area_h * scale

    def X(x_m):
        return round(ml + x_m / 1000.0 * scale, 1)

    def Y(y_m):
        return round(H - mb - y_m / 1000.0 * scale, 1)

    el = []
    el.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W:.0f}" '
              f'height="{H:.0f}" viewBox="0 0 {W:.0f} {H:.0f}" '
              f'font-family="Microsoft YaHei, PingFang SC, sans-serif">')
    el.append(f'<rect width="100%" height="100%" fill="#fafafa"/>')

    # 坐标轴与网格线（每 2km）
    tick = 2
    n_x = int(area_w // tick) + 1
    for i in range(n_x):
        gx = i * tick
        px = X(gx * 1000)
        el.append(f'<line x1="{px}" y1="{mt}" x2="{px}" y2="{H - mb}" '
                  f'stroke="#e2e2e2" stroke-width="1"/>')
        el.append(f'<text x="{px}" y="{H - mb + 18}" font-size="11" fill="#888" '
                  f'text-anchor="middle">{gx}</text>')
    n_y = int(area_h // tick) + 1
    for i in range(n_y):
        gy = i * tick
        py = Y(gy * 1000)
        el.append(f'<line x1="{ml}" y1="{py}" x2="{W - mr}" y2="{py}" '
                  f'stroke="#e2e2e2" stroke-width="1"/>')
        el.append(f'<text x="{ml - 10}" y="{py + 4}" font-size="11" fill="#888" '
                  f'text-anchor="end">{gy}</text>')
    el.append(f'<text x="{(ml + W - mr) / 2:.0f}" y="{H - 14}" font-size="12" '
              f'fill="#666" text-anchor="middle">X (km)</text>')
    el.append(f'<text x="16" y="{(mt + H - mb) / 2:.0f}" font-size="12" fill="#666" '
              f'text-anchor="middle" transform="rotate(-90 16 {(mt + H - mb) / 2:.0f})">Y (km)</text>')
    el.append(f'<text x="{ml}" y="26" font-size="15" fill="#333">'
              f'基于手机信令的染疫人员接触人群排查示意图'
              f'（{_esc(meta.get("source_name") or "模拟数据")}）</text>')

    # 基站
    if meta.get("stations_xy"):
        st_pts = [(X(x), Y(y)) for x, y in meta["stations_xy"]]
        n_st = len(st_pts)
    else:
        sp = meta.get("station_spacing_m", 250.0)
        st_pts = [(X(ix * sp), Y(iy * sp))
                  for iy in range(int(meta.get("area_h_m", 9600) / sp) + 1)
                  for ix in range(int(meta.get("area_w_m", 10000) / sp) + 1)]
        n_st = len(st_pts)
    el.append('<g fill="#c8c8c8">' + "".join(
        f'<circle cx="{px}" cy="{py}" r="1.2"/>' for px, py in st_pts) + "</g>")

    # 热点
    for name, (center, radius) in (meta.get("hotspots") or {}).items():
        hx, hy = center
        label = HOTSPOT_LABEL.get(name, name)
        cx, cy = X(hx), Y(hy)
        el.append(f'<circle cx="{cx}" cy="{cy}" r="{max(radius / 1000 * scale, 6):.0f}" '
                  f'fill="none" stroke="#2ca02c" stroke-dasharray="4 3" opacity="0.6"/>')
        el.append(f'<text x="{cx + 6}" y="{cy - 6}" font-size="12" fill="#2ca02c">'
                  f'{_esc(label)}(r={radius:.0f}m)</text>')

    # 病例传染期轨迹
    for case, (t0, t1) in case_plans.items():
        pts = [(X(x), Y(y)) for t, x, y in trajs_m.get(case, ()) if t0 <= t <= t1]
        if not pts:
            continue
        poly = " ".join(f"{px},{py}" for px, py in pts)
        el.append(f'<polyline points="{poly}" fill="none" stroke="#d62728" '
                  f'stroke-width="1.2" opacity="0.65"/>')
        el.append("".join(f'<circle cx="{px}" cy="{py}" r="1.6" fill="#d62728"/>'
                          for px, py in pts))

    # 接触设备点（接触窗口 ±60min 内的轨迹点）
    contact_pts = dd(list)
    for r in rows:
        for t, x, y in trajs_m.get(r["device_hash"], ()):
            if r["first_t"] - 60 <= t <= r["last_t"] + 60:
                contact_pts[r["level"]].append((X(x), Y(y)))
    for lv, plist in contact_pts.items():
        color, _, r_sz, alpha = STYLE[lv]
        circles = "".join(f'<circle cx="{px}" cy="{py}" r="{r_sz}" fill="{color}" '
                          f'opacity="{alpha}"/>' for px, py in plist[:3000])
        el.append(circles)

    # 图例
    counts = dd(int)
    for r in rows:
        counts[r["level"]] += 1
    ly = mt + 14
    el.append(f'<line x1="{ml}" y1="{ly - 10}" x2="{ml + 150}" y2="{ly - 10}" '
              f'stroke="#d62728" stroke-width="1.5"/>')
    el.append(f'<text x="{ml + 156}" y="{ly - 6}" font-size="11" fill="#333">病例传染期轨迹</text>')
    ly += 18
    el.append(f'<circle cx="{ml + 6}" cy="{ly - 4}" r="1.6" fill="#c8c8c8"/>'
              f'<text x="{ml + 16}" y="{ly}" font-size="11" fill="#333">基站站址({n_st}个)</text>')
    ly += 18
    for lv in ("密切接触者", "时空伴随者", "一般接触者"):
        color, _, _, _ = STYLE[lv]
        el.append(f'<circle cx="{ml + 6}" cy="{ly - 4}" r="4" fill="{color}"/>'
                  f'<text x="{ml + 16}" y="{ly}" font-size="11" fill="#333">'
                  f'{lv}（{counts[lv]}人）</text>')
        ly += 18

    el.append(f'<text x="{ml}" y="{H - mb + 40}" font-size="10" fill="#999">'
              f'生成于 基于手机信令的染疫人员接触人群排查系统 · 数据为模拟/脱敏数据</text>')
    el.append("</svg>")

    path = os.path.join(outdir, "tracing_map.svg")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(el))
    return path
