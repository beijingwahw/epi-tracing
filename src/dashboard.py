# -*- coding: utf-8 -*-
"""交互式排查指挥舱：单文件自包含 HTML 仪表盘（零依赖、无 CDN、离线可用）。

输出 output/dashboard.html，双击即开，包含：
  - 时空地图画布：基站网、热点、病例轨迹动画回放（时间轴拖动/播放）、
    接触人员按等级与风险分着色，支持缩放/平移/悬停查看；
  - 风险分分布直方图、分时接触柱状图；
  - 接触网络图（Python 侧 Fruchterman-Reingold 力导向布局，前端静态渲染）；
  - 聚集簇、二代接触线索、Top 风险人员表（可排序）；
  - 评估指标（混淆矩阵 / F1 / PR-AUC）与校准建议回显。

设计约束：全部数据以 JSON 内嵌，单文件任何浏览器可开，不联网、不装依赖。
"""
import json
import math
import os
import random
from collections import defaultdict
from datetime import datetime, timedelta

PTS_CAP = {"密切接触者": 60, "时空伴随者": 36, "一般接触者": 12}
LV_COLORS = {"密切接触者": "#ff4d4f", "时空伴随者": "#ffa940", "一般接触者": "#69b7ff"}


def _downsample(pts, cap):
    if len(pts) <= cap:
        return pts
    step = len(pts) / cap
    return [pts[int(i * step)] for i in range(cap)]


def _hourly(contacts):
    cnt = defaultdict(int)
    for samples in contacts.values():
        for ts, *_ in samples:
            cnt[int((int(ts) // 60) % 24)] += 1
    return sorted(cnt.items())


def _score_hist(rows):
    bins = [0] * 10
    per = {"密切接触者": [0] * 10, "时空伴随者": [0] * 10, "一般接触者": [0] * 10}
    for r in rows:
        b = min(int(r.get("score", 0) // 10), 9)
        bins[b] += 1
        per[r["level"]][b] += 1
    return per


def _mean_pos(pts):
    if not pts:
        return (0.0, 0.0)
    return (sum(p[1] for p in pts) / len(pts), sum(p[2] for p in pts) / len(pts))


def _layout(geo_pos, edges, iters=160, seed=7):
    """Fruchterman-Reingold 力导向布局（几何位置初始化，保持空间语义）。"""
    n = len(geo_pos)
    if n == 0:
        return []
    rnd = random.Random(seed)
    span_x = max(p[0] for p in geo_pos) - min(p[0] for p in geo_pos) or 1.0
    span_y = max(p[1] for p in geo_pos) - min(p[1] for p in geo_pos) or 1.0
    pos = [[p[0] + rnd.uniform(-0.1, 0.1) * span_x, p[1] + rnd.uniform(-0.1, 0.1) * span_y]
           for p in geo_pos]
    k = math.sqrt(math.sqrt(span_x * span_y + 1.0) / max(n, 1)) * 6.0 + 0.5
    t0 = span_x * 0.08 + 0.5
    for it in range(iters):
        t = t0 * (1 - it / iters)
        disp = [[0.0, 0.0] for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n):
                dx, dy = pos[i][0] - pos[j][0], pos[i][1] - pos[j][1]
                d2 = dx * dx + dy * dy + 1e-6
                d = math.sqrt(d2)
                f = k * k / d2
                ux, uy = dx / d, dy / d
                disp[i][0] += ux * f
                disp[i][1] += uy * f
                disp[j][0] -= ux * f
                disp[j][1] -= uy * f
        for i, j, w in edges:
            dx, dy = pos[i][0] - pos[j][0], pos[i][1] - pos[j][1]
            d = math.sqrt(dx * dx + dy * dy) + 1e-6
            wgt = min(w / 30.0, 3.0) or 0.3
            f = d * d / (k / max(wgt, 0.3))
            ux, uy = dx / d, dy / d
            disp[i][0] -= ux * f
            disp[i][1] -= uy * f
            disp[j][0] += ux * f
            disp[j][1] += uy * f
        for i in range(n):
            d = math.hypot(disp[i][0], disp[i][1])
            if d > 1e-9:
                step = min(d, t)
                pos[i][0] += disp[i][0] / d * step
                pos[i][1] += disp[i][1] / d * step
    xs = [p[0] for p in pos]
    ys = [p[1] for p in pos]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    sx = (x1 - x0) or 1.0
    sy = (y1 - y0) or 1.0
    return [[round((p[0] - x0) / sx, 4), round((p[1] - y0) / sy, 4)] for p in pos]


def _network_payload(net, rows, trajs_m, case_plans, contacts):
    """选取代表节点与边，几何初始化 + 力导向布局。"""
    if not net:
        return None
    order = {"密切接触者": 0, "时空伴随者": 1, "一般接触者": 2}
    by_id = {r["device_hash"]: r for r in rows}
    picked = [r["device_hash"] for r in
              sorted(rows, key=lambda r: (order.get(r["level"], 3), -r.get("score", 0)))[:100]]
    node_ids, geo_pos, nodes = [], [], []
    for case, (t0, t1) in case_plans.items():
        pts = [(t, x / 1000, y / 1000) for t, x, y in trajs_m.get(case, ()) if t0 <= t <= t1]
        node_ids.append(case)
        geo_pos.append(_mean_pos(pts))
        nodes.append({"id": case, "type": "case", "lv": "病例",
                      "score": 100, "deg": 0})
    for dev in picked:
        if dev in node_ids:
            continue
        r = by_id.get(dev, {})
        samples = contacts.get(dev, [])
        pts = [(s[0], s[3] / 1000, s[4] / 1000) for s in samples] or \
              [(t, x / 1000, y / 1000) for t, x, y in trajs_m.get(dev, ())]
        node_ids.append(dev)
        geo_pos.append(_mean_pos(pts))
        nodes.append({"id": dev, "type": "dev", "lv": r.get("level", ""),
                      "score": r.get("score", 0), "deg": 0})
    idx = {d: i for i, d in enumerate(node_ids)}
    edges = []
    seen = set()
    for e in net["case_edges"]:
        a, b = idx.get(e["case"]), idx.get(e["dev"])
        if a is not None and b is not None and (a, b) not in seen:
            seen.add((a, b))
            edges.append([a, b, e["dur"]])
    for e in net["dev_edges"]:
        if len(edges) >= 600:
            break
        a, b = idx.get(e["a"]), idx.get(e["b"])
        if a is not None and b is not None and (a, b) not in seen:
            seen.add((a, b))
            edges.append([a, b, e["dur"]])
    for a, b, w in edges:
        nodes[a]["deg"] += 1
        nodes[b]["deg"] += 1
    layout = _layout(geo_pos, edges)
    return {"nodes": nodes, "edges": edges, "layout": layout}


def build_payload(meta, params, rows, contacts, trajs_m, case_plans, base,
                  net=None, ev=None, calib=None):
    stations = meta.get("stations_xy")
    if stations:
        st_pts = _downsample([(x / 1000.0, y / 1000.0) for x, y in stations], 2200)
    else:
        sp = meta.get("station_spacing_m", 250.0) / 1000.0
        st_pts = [(ix * sp, iy * sp)
                  for iy in range(int(meta["area_h_m"] / 1000 / sp) + 1)
                  for ix in range(int(meta["area_w_m"] / 1000 / sp) + 1)]
        st_pts = _downsample(st_pts, 2200)

    hotspots = [{"name": k, "label": {"A": "商场", "B": "地铁枢纽", "C": "公园"}.get(k, k),
                 "x": c[0] / 1000.0, "y": c[1] / 1000.0, "r": r / 1000.0}
                for k, (c, r) in (meta.get("hotspots") or {}).items()]

    cases = []
    t_max = 0
    for case, (t0, t1) in case_plans.items():
        pts = _downsample([(t, x / 1000.0, y / 1000.0) for t, x, y in trajs_m.get(case, ())
                           if t0 <= t <= t1], 1200)
        t_max = max(t_max, t1)
        alias = next((c.get("alias", case[-4:]) for c in meta.get("cases_info", [])
                      if c.get("device_hash") == case), case[-4:])
        cases.append({"id": case, "alias": alias, "pts": pts})

    devices = []
    for r in rows:
        dev = r["device_hash"]
        cap = PTS_CAP.get(r["level"], 12)
        pts = _downsample([(t, x / 1000.0, y / 1000.0) for t, x, y in trajs_m.get(dev, ())
                           if r["first_t"] - 90 <= t <= r["last_t"] + 90], cap)
        if not pts:
            pts = [(r["first_t"], 0, 0)]
        t_max = max(t_max, r["last_t"])
        devices.append({"id": dev, "lv": r["level"], "score": r.get("score", 0),
                        "dur": r["duration_min"], "mind": r["min_dist_m"],
                        "first": r["first_t"], "last": r["last_t"],
                        "scene": r.get("scene", ""), "pts": pts})

    def _ts(t):
        return (base + timedelta(minutes=int(t))).strftime("%m-%d %H:%M")

    counts = defaultdict(int)
    for r in rows:
        counts[r["level"]] += 1

    payload = {
        "title": meta.get("source_name") or "模拟数据",
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "counts": dict(counts),
        "total": len(rows),
        "params": {k: params[k] for k in
                   ("t_window_min", "r_close_m", "r_companion_m", "r_general_m",
                    "dur_close_min", "dur_companion_min", "period_min")},
        "area": {"w": meta["area_w_m"] / 1000.0, "h": meta["area_h_m"] / 1000.0},
        "stations": st_pts,
        "hotspots": hotspots,
        "cases": cases,
        "devices": devices,
        "tMax": int(t_max),
        "hourly": _hourly(contacts),
        "scoreHist": _score_hist(rows),
        "network": _network_payload(net, rows, trajs_m, case_plans, contacts),
        "clusters": [{"size": c["size"], "via": c["via_cases"], "cell": c.get("cell", ""),
                      "day": c.get("day", 0) + 1,
                      "span": f"{_ts(c['t_from'])}~{_ts(c['t_to'])}" if c["t_from"] is not None else "—",
                      "members": c["members"][:8]} for c in (net or {}).get("clusters", [])[:12]],
        "secondary": [{"dev": s["dev"][-4:], "via": s["via"][-4:], "dur": s["dur"],
                       "dist": s["dist"]} for s in (net or {}).get("secondary", [])[:20]],
        "top": [[r["device_hash"], r["level"], r.get("score", 0), r["duration_min"],
                 r["min_dist_m"], _ts(r["first_t"]), r.get("scene", "")] for r in rows[:100]],
    }
    if ev:
        m = ev["metrics"]
        payload["eval"] = {
            "trueClose": m["true_close_total"], "close": m["close"], "comp": m["comp"],
            "prAuc": ev["pr"]["auc"], "pr": ev["pr"]["points"],
            "atK": ev.get("at_k", []), "bands": ev.get("bands", []),
        }
    if calib:
        payload["calib"] = {
            "recommended": calib["recommended"]["params"],
            "before": {"f1": calib["before"]["close"]["f1"],
                       "precision": calib["before"]["close"]["precision"],
                       "recall": calib["before"]["close"]["recall"]},
            "after": {"f1": calib["after"]["close"]["f1"],
                      "precision": calib["after"]["close"]["precision"],
                      "recall": calib["after"]["close"]["recall"]},
            "command": calib["command"],
        }
    return payload


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>染疫接触排查指挥舱 · __TITLE__</title>
<style>
:root{--bg:#0b101b;--panel:#121a2b;--panel2:#0e1524;--line:#1f2a40;--tx:#dbe4f3;
--dim:#8494ad;--close:#ff4d4f;--comp:#ffa940;--gen:#69b7ff;--accent:#4f7cff}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--tx);font:14px/1.6 "Microsoft YaHei",system-ui,sans-serif;
display:flex;flex-direction:column;height:100vh;overflow:hidden}
header{display:flex;align-items:center;gap:14px;padding:10px 16px;background:var(--panel);
border-bottom:1px solid var(--line);flex:0 0 auto}
header h1{font-size:16px;font-weight:600}
header .sub{color:var(--dim);font-size:12px}
header .kpis{margin-left:auto;display:flex;gap:10px}
.kpi{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:4px 12px;text-align:center}
.kpi b{display:block;font-size:18px}
.kpi span{font-size:11px;color:var(--dim)}
main{display:flex;flex:1;min-height:0}
#mapwrap{flex:1;position:relative;min-width:0}
canvas#map{position:absolute;inset:0;width:100%;height:100%;cursor:grab}
#timectl{position:absolute;left:12px;right:12px;bottom:12px;background:rgba(14,21,36,.92);
border:1px solid var(--line);border-radius:10px;padding:8px 12px;display:flex;gap:10px;align-items:center}
#timectl input[type=range]{flex:1;accent-color:var(--accent)}
#tlabel{min-width:86px;text-align:center;font-variant-numeric:tabular-nums;color:var(--accent)}
button,select{background:var(--panel2);color:var(--tx);border:1px solid var(--line);
border-radius:6px;padding:4px 10px;cursor:pointer;font-size:12px}
button:hover{border-color:var(--accent)}
#legend{position:absolute;top:12px;left:12px;background:rgba(14,21,36,.92);border:1px solid var(--line);
border-radius:10px;padding:8px 12px;font-size:12px;display:flex;flex-direction:column;gap:4px}
#legend label{display:flex;align-items:center;gap:6px;cursor:pointer;color:var(--dim)}
#legend label.on{color:var(--tx)}
#tip{position:absolute;pointer-events:none;background:rgba(20,28,46,.96);border:1px solid var(--line);
border-radius:8px;padding:8px 10px;font-size:12px;display:none;z-index:5;max-width:260px}
aside{width:400px;flex:0 0 400px;background:var(--panel);border-left:1px solid var(--line);
overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:12px}
.card{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.card h3{font-size:13px;color:var(--dim);margin-bottom:8px;font-weight:600}
.card canvas{width:100%;height:120px;display:block}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{padding:3px 6px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--dim);cursor:pointer;user-select:none}
tr:hover td{background:rgba(79,124,255,.08)}
.lv0{color:var(--close)}.lv1{color:var(--comp)}.lv2{color:var(--gen)}
.tag{display:inline-block;padding:0 6px;border-radius:4px;font-size:11px;
background:#1a2438;color:var(--dim);margin:2px 4px 2px 0}
.mono{font-family:Consolas,monospace}
.dim{color:var(--dim);font-size:12px}
.row2{display:flex;gap:12px}.row2>.card{flex:1}
.big{font-size:20px;font-weight:700}
.ok{color:#52c41a}.warn{color:var(--close)}
#evalbox table td,#evalbox table th{text-align:right}
#evalbox table td:first-child,#evalbox table th:first-child{text-align:left}
.bar{height:6px;border-radius:3px;background:var(--close);min-width:2px}
</style>
</head>
<body>
<header>
  <h1>染疫接触排查指挥舱</h1><span class="sub" id="subtitle"></span>
  <div class="kpis" id="kpis"></div>
</header>
<main>
<div id="mapwrap">
  <canvas id="map"></canvas>
  <div id="legend"></div>
  <div id="tip"></div>
  <div id="timectl">
    <button id="play">▶ 播放</button>
    <input type="range" id="time" min="0" max="100" value="100">
    <span id="tlabel"></span>
    <select id="speed"><option value="1">1×</option><option value="3" selected>3×</option><option value="8">8×</option></select>
    <button id="reset">重置视图</button>
  </div>
</div>
<aside>
  <div class="card" id="evalbox"><h3>算法效果（对照真值）</h3><div class="dim">—</div></div>
  <div class="card" id="calibbox" style="display:none"><h3>阈值校准建议</h3></div>
  <div class="row2">
    <div class="card"><h3>风险分分布</h3><canvas id="hist"></canvas></div>
    <div class="card"><h3>分时接触量</h3><canvas id="hourly"></canvas></div>
  </div>
  <div class="card"><h3>接触网络（力导向）</h3><canvas id="net" style="height:220px"></canvas>
    <div class="dim">红=病例 · 点大小=关联人数 · 线透明度=共处时长</div></div>
  <div class="card"><h3>聚集性疫情簇</h3><div id="clusters"></div></div>
  <div class="card"><h3>二代接触线索（未被直接命中）</h3><div id="secondary"></div></div>
  <div class="card"><h3>重点风险人员 TOP100（点击表头排序）</h3>
    <div style="max-height:340px;overflow:auto">
    <table id="top"><thead><tr>
      <th data-k="0">设备标识</th><th data-k="1">等级</th><th data-k="2">风险分</th>
      <th data-k="3">共处/分</th><th data-k="4">最近/m</th><th data-k="5">首次接触</th>
      <th data-k="6">场景</th></tr></thead><tbody></tbody></table></div></div>
  <div class="card dim" id="paramsbox"></div>
</aside>
</main>
<script>
const D = __DATA__;
const LVC = {"密切接触者":"#ff4d4f","时空伴随者":"#ffa940","一般接触者":"#69b7ff"};
const LVI = {"密切接触者":0,"时空伴随者":1,"一般接触者":2};
let tCur = D.tMax, playing = false, playT = null;
let view = null;   // {scale, tx, ty}
const show = {"密切接触者":true,"时空伴随者":true,"一般接触者":true,
              "stations":true,"hotspots":true,"cases":true};

/* ---------- 头部 ---------- */
document.getElementById("subtitle").textContent =
  D.title + " · " + D.generated + " · 共 " + D.total + " 人";
document.getElementById("kpis").innerHTML =
  kpi("密接", D.counts["密切接触者"]||0, "var(--close)") +
  kpi("时空伴随", D.counts["时空伴随者"]||0, "var(--comp)") +
  kpi("一般接触", D.counts["一般接触者"]||0, "var(--gen)") +
  (D.eval ? kpi("PR-AUC", D.eval.prAuc.toFixed(3), "var(--ok)") : "");
function kpi(label, val, color){return `<div class="kpi"><b style="color:${color}">${val}</b><span>${label}</span></div>`;}

/* ---------- 地图 ---------- */
const cv = document.getElementById("map"), ctx = cv.getContext("2d");
const tip = document.getElementById("tip");
function fit(){
  const r = cv.getBoundingClientRect(), dpr = window.devicePixelRatio||1;
  cv.width = r.width*dpr; cv.height = r.height*dpr; ctx.setTransform(dpr,0,0,dpr,0,0);
  const pad = 40, w = r.width-pad*2, h = (r.height-90)-pad;
  const s = Math.min(w/(D.area.w||1), h/(D.area.h||1));
  view = {scale:s, tx:pad + (w - s*D.area.w)/2, ty:pad + (h - s*D.area.h)/2, base:s};
  draw();
}
const X = x => view.tx + x*view.scale, Y = y => view.ty + (D.area.h - y)*view.scale;
function draw(){
  const r = cv.getBoundingClientRect();
  ctx.clearRect(0,0,r.width,r.height);
  ctx.fillStyle = "#0b101b"; ctx.fillRect(0,0,r.width,r.height);
  /* 网格 */
  ctx.strokeStyle = "#141d30"; ctx.lineWidth = 1;
  for(let gx=0; gx<=D.area.w; gx++){ctx.beginPath();ctx.moveTo(X(gx),Y(0));ctx.lineTo(X(gx),Y(D.area.h));ctx.stroke();}
  for(let gy=0; gy<=D.area.h; gy++){ctx.beginPath();ctx.moveTo(X(0),Y(gy));ctx.lineTo(X(D.area.w),Y(gy));ctx.stroke();}
  /* 基站 */
  if(show.stations){ctx.fillStyle="#22304a";
    for(const [sx,sy] of D.stations){const px=X(sx),py=Y(sy);
      if(px<-4||py<-4||px>r.width+4||py>r.height+4)continue;
      ctx.fillRect(px-1,py-1,2,2);}}
  /* 热点 */
  if(show.hotspots) for(const h of D.hotspots){
    ctx.beginPath();ctx.setLineDash([5,4]);ctx.strokeStyle="rgba(82,196,26,.55)";
    ctx.arc(X(h.x),Y(h.y),Math.max(h.r*view.scale,6),0,7);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle="rgba(82,196,26,.9)";ctx.font="11px sans-serif";
    ctx.fillText(h.label+"(r="+Math.round(h.r*1000)+"m)",X(h.x)+8,Y(h.y)-6);}
  /* 病例轨迹（截至当前时间） */
  if(show.cases) for(const c of D.cases){
    ctx.strokeStyle="rgba(255,60,60,.75)";ctx.lineWidth=1.4;ctx.beginPath();let started=false;
    for(const [t,x,y] of c.pts){ if(t>tCur)break;
      const px=X(x),py=Y(y); if(!started){ctx.moveTo(px,py);started=true;}else ctx.lineTo(px,py);}
    ctx.stroke();
    let last=null; for(const p of c.pts){if(p[0]<=tCur)last=p;}
    if(last){ctx.beginPath();ctx.fillStyle="#ff3b3b";ctx.arc(X(last[1]),Y(last[2]),4,0,7);ctx.fill();
      ctx.beginPath();ctx.strokeStyle="rgba(255,59,59,.5)";ctx.arc(X(last[1]),Y(last[2]),8,0,7);ctx.stroke();
      ctx.fillStyle="#ffb3b3";ctx.font="11px sans-serif";ctx.fillText(c.alias,X(last[1])+10,Y(last[2])+4);}}
  /* 接触设备（截至当前时间的轨迹点 + 最新点高亮） */
  hover.length = 0;
  for(const d of D.devices){
    if(!show[d.lv]) continue;
    const col = LVC[d.lv]||"#888";
    let last=null;
    ctx.fillStyle=col;
    const rad = d.lv==="密切接触者"?2.6:(d.lv==="时空伴随者"?2.0:1.4);
    ctx.globalAlpha = 0.35 + 0.6*(d.score/100);
    for(const [t,x,y] of d.pts){ if(t>tCur)break;
      const px=X(x),py=Y(y);
      if(px>-4&&py>-4&&px<r.width+4&&py<r.height+4) ctx.fillRect(px-rad,py-rad,rad*2,rad*2);
      last=[x,y];}
    ctx.globalAlpha=1;
    if(last){const px=X(last[0]),py=Y(last[1]);
      ctx.beginPath();ctx.arc(px,py,rad+1.2,0,7);ctx.fill();
      hover.push([px,py,d]);}
  }
}
const hover=[];
/* 悬停提示 */
cv.addEventListener("mousemove",e=>{
  const mx=e.offsetX,my=e.offsetY;let best=null,bd=12;
  for(const[px,py,d]of hover){const dd=Math.hypot(px-mx,py-my);if(dd<bd){bd=dd;best=d;}}
  if(!best){tip.style.display="none";return;}
  tip.style.display="block";
  tip.style.left=Math.min(mx+14,cv.getBoundingClientRect().width-270)+"px";
  tip.style.top=(my+10)+"px";
  tip.innerHTML=`<b class="mono">${best.id}</b><br>等级：<span class="lv${LVI[best.lv]}">${best.lv}</span>
  　风险分：<b>${best.score}</b><br>共处 ${best.dur} 分钟 · 最近 ${best.mind}m<br>场景：${best.scene}`;
});
cv.addEventListener("mouseleave",()=>tip.style.display="none");
/* 缩放/平移 */
cv.addEventListener("wheel",e=>{e.preventDefault();
  const k=Math.exp(-e.deltaY*0.0012),ns=Math.min(Math.max(view.scale*k,view.base*0.4),view.base*40);
  const r=cv.getBoundingClientRect(),mx=e.clientX-r.left,my=e.clientY-r.top;
  view.tx=mx-(mx-view.tx)*ns/view.scale; view.ty=my-(my-view.ty)*ns/view.scale; view.scale=ns; draw();
},{passive:false});
let dragging=false,lx=0,ly=0;
cv.addEventListener("mousedown",e=>{dragging=true;lx=e.clientX;ly=e.clientY;cv.style.cursor="grabbing";});
window.addEventListener("mousemove",e=>{if(!dragging)return;
  view.tx+=e.clientX-lx;view.ty+=e.clientY-ly;lx=e.clientX;ly=e.clientY;draw();});
window.addEventListener("mouseup",()=>{dragging=false;cv.style.cursor="grab";});
cv.addEventListener("dblclick",fit);
document.getElementById("reset").onclick=fit;
/* 图例 */
const legend=document.getElementById("legend");
function renderLegend(){
  legend.innerHTML="";
  for(const lv of ["密切接触者","时空伴随者","一般接触者"]){
    const l=document.createElement("label");
    l.className=show[lv]?"on":"";
    l.innerHTML=`<input type="checkbox" ${show[lv]?"checked":""}>
      <span style="width:9px;height:9px;border-radius:50%;background:${LVC[lv]};display:inline-block"></span>
      ${lv} (${D.counts[lv]||0})`;
    l.querySelector("input").onchange=e=>{show[lv]=e.target.checked;renderLegend();draw();};
    legend.appendChild(l);}
  for(const [k,label] of [["cases","病例轨迹"],["hotspots","热点区域"],["stations","基站"]]){
    const l=document.createElement("label");
    l.className=show[k]?"on":"";
    l.innerHTML=`<input type="checkbox" ${show[k]?"checked":""}>${label}`;
    l.querySelector("input").onchange=e=>{show[k]=e.target.checked;renderLegend();draw();};
    legend.appendChild(l);}
}
/* 时间轴 */
const timeEl=document.getElementById("time"),tlabel=document.getElementById("tlabel");
timeEl.max=D.tMax;
function fmtT(t){const dt=new Date(D.t0ms+t*60000);
  const p=n=>String(n).padStart(2,"0");
  return (dt.getMonth()+1)+"-"+p(dt.getDate())+" "+p(dt.getHours())+":"+p(dt.getMinutes());}
function setTime(t){tCur=Math.max(0,Math.min(t,D.tMax));timeEl.value=tCur;
  tlabel.textContent=fmtT(tCur);hover.length=0;draw();}
timeEl.addEventListener("input",()=>setTime(+timeEl.value));
document.getElementById("play").onclick=function(){
  playing=!playing;this.textContent=playing?"⏸ 暂停":"▶ 播放";
  if(playing){if(tCur>=D.tMax)setTime(0);
    playT=performance.now();requestAnimationFrame(step);}else playT=null;};
function step(now){if(!playing)return;
  const sp=+document.getElementById("speed").value;
  setTime(tCur+(now-playT)/1000*60*sp/3);playT=now;
  if(tCur<D.tMax)requestAnimationFrame(step);
  else{playing=false;document.getElementById("play").textContent="▶ 播放";}}

/* ---------- 右侧图表 ---------- */
function hist(){
  const c=document.getElementById("hist");const r=c.getBoundingClientRect();
  const dpr=window.devicePixelRatio||1;c.width=r.width*dpr;c.height=120*dpr;
  const g=c.getContext("2d");g.setTransform(dpr,0,0,dpr,0,0);
  const bins=D.scoreHist,keys=["密切接触者","时空伴随者","一般接触者"];
  const mx=Math.max(1,...keys.map(k=>Math.max(...bins[k])));
  const bw=r.width/10;
  for(let i=0;i<10;i++){let y=120;
    for(const k of keys){const v=bins[k][i];if(!v)continue;
      const h=(v/mx)*108;y-=h;
      g.fillStyle=LVC[k];g.globalAlpha=.85;g.fillRect(i*bw+2,y,bw-4,h);g.globalAlpha=1;}
    g.fillStyle="#8494ad";g.font="9px sans-serif";g.fillText(i*10,i*bw+bw/2-6,119);}}
function hourly(){
  const c=document.getElementById("hourly");const r=c.getBoundingClientRect();
  const dpr=window.devicePixelRatio||1;c.width=r.width*dpr;c.height=120*dpr;
  const g=c.getContext("2d");g.setTransform(dpr,0,0,dpr,0,0);
  const map={};for(const[h,n]of D.hourly)map[h]=n;
  const mx=Math.max(1,...Object.values(map));
  const bw=r.width/24;
  for(let h=0;h<24;h++){const v=map[h]||0;const hh=(v/mx)*104;
    g.fillStyle="rgba(79,124,255,.85)";g.fillRect(h*bw+1,118-hh,bw-2,hh);
    if(h%6===0){g.fillStyle="#8494ad";g.font="9px sans-serif";g.fillText(h,h*bw+1,119);}}}
function netdraw(){
  const N=D.network;if(!N)return;
  const c=document.getElementById("net");const r=c.getBoundingClientRect();
  const dpr=window.devicePixelRatio||1;c.width=r.width*dpr;c.height=220*dpr;
  const g=c.getContext("2d");g.setTransform(dpr,0,0,dpr,0,0);
  const W=r.width-20,H=200,px=i=>10+N.layout[i][0]*W,py=i=>10+N.layout[i][1]*H;
  const wmax=Math.max(1,...N.edges.map(e=>e[2]));
  for(const[i,j,w]of N.edges){g.strokeStyle=`rgba(143,163,197,${0.12+0.5*w/wmax})`;
    g.lineWidth=0.6+w/wmax*1.6;g.beginPath();g.moveTo(px(i),py(i));g.lineTo(px(j),py(j));g.stroke();}
  for(let i=0;i<N.nodes.length;i++){const n=N.nodes[i];
    const rad=n.type==="case"?6:2+Math.min(n.deg,20)*0.28;
    g.beginPath();
    if(n.type==="case"){g.fillStyle="#ff3b3b";
      for(let a=0;a<10;a++){const R=a%2?rad/2:rad,th=a*Math.PI/5-Math.PI/2;
        const fn=a?"lineTo":"moveTo";g[fn](px(i)+R*Math.cos(th),py(i)+R*Math.sin(th));}
      g.closePath();g.fill();}
    else{g.fillStyle=n.lv?LVC[n.lv]:"#888";g.arc(px(i),py(i),rad,0,7);g.fill();}}}

/* ---------- 评估/校准/列表 ---------- */
(function(){
  const box=document.getElementById("evalbox");
  if(!D.eval){box.querySelector("div").textContent="无真值标签（真实数据路径）";return;}
  const e=D.eval,c=e.close,m=e.comp;
  box.innerHTML=`<h3>算法效果（对照真值）</h3>
  <div class="dim">真密接 <b class="big ok">${e.trueClose}</b> 人</div>
  <table style="margin-top:6px"><thead><tr><th>口径</th><th>判定</th><th>命中</th>
  <th>精确率</th><th>召回率</th><th>F1</th></tr></thead><tbody>
  <tr><td>密接</td><td>${c.flagged}</td><td>${c.tp}</td>
  <td>${(c.precision*100).toFixed(1)}%</td><td>${(c.recall*100).toFixed(1)}%</td><td>${c.f1.toFixed(3)}</td></tr>
  <tr><td>高+中</td><td>${m.flagged}</td><td>${m.tp}</td>
  <td>${(m.precision*100).toFixed(1)}%</td><td>${(m.recall*100).toFixed(1)}%</td><td>${m.f1.toFixed(3)}</td></tr>
  </tbody></table>
  <div class="dim" style="margin-top:6px">按风险分排序核实的 PR-AUC：<b class="ok">${e.prAuc.toFixed(3)}</b>
  　·　信令初筛刻意「宽进」，精确率交给流调复核流程消化</div>
  ${e.atK && e.atK.length ? `<div class="dim" style="margin-top:4px">分级核实命中：${e.atK.map(a=>"前"+a.k+"人 "+(a.precision*100).toFixed(0)+"%").join(" · ")}</div>` : ""}`;
  if(D.calib){const b=document.getElementById("calibbox");b.style.display="block";
    const k=D.calib;
    b.innerHTML=`<h3>阈值校准建议（calibrate）</h3>
    <div>推荐：密接 ≤${k.recommended.r_close_m}m / ${k.recommended.dur_close_min}min，
    伴随 ≤${k.recommended.r_companion_m}m / ${k.recommended.dur_companion_min}min</div>
    <table style="margin-top:4px"><tbody>
    <tr><th></th><th>F1</th><th>精确率</th><th>召回率</th></tr>
    <tr><td>默认阈值</td><td>${k.before.f1.toFixed(3)}</td>
    <td>${(k.before.precision*100).toFixed(1)}%</td><td>${(k.before.recall*100).toFixed(1)}%</td></tr>
    <tr><td>校准后</td><td class="ok">${k.after.f1.toFixed(3)}</td>
    <td class="ok">${(k.after.precision*100).toFixed(1)}%</td><td>${(k.after.recall*100).toFixed(1)}%</td></tr>
    </tbody></table><div class="dim mono" style="margin-top:4px">${k.command}</div>`;}
})();
(function(){
  const el=document.getElementById("clusters");
  if(!D.clusters.length){el.innerHTML='<span class="dim">未识别到 ≥3 人聚集簇</span>';return;}
  el.innerHTML=D.clusters.map((c,i)=>`<div style="margin:4px 0">
   <b>簇${i+1}</b> · ${c.size}人 · ${c.cell||""} 第${c.day}天 · 病例尾号 ${c.via||"—"} · ${c.span}<br>
   <span class="dim mono">${c.members.map(m=>m.slice(-4)).join(" ")}</span></div>`).join("");
})();
(function(){
  const el=document.getElementById("secondary");
  if(!D.secondary.length){el.innerHTML='<span class="dim">无二代接触线索</span>';return;}
  el.innerHTML=D.secondary.map(s=>`<span class="tag mono">…${s.dev}</span>`).join("") +
   `<div class="dim" style="margin-top:4px">与密接者共处但未被病例排查直接命中，建议二次排查（前 ${D.secondary.length} 人）</div>`;
})();
(function(){
  const tb=document.querySelector("#top tbody");
  const lvName=["密切接触者","时空伴随者","一般接触者"];
  function render(){tb.innerHTML=D.top.map(r=>`<tr>
    <td class="mono">${r[0]}</td><td class="lv${LVI[r[1]]}">${r[1]}</td>
    <td><div style="display:flex;align-items:center;gap:4px">${r[2]}
    <div class="bar" style="width:${r[2]/100*40}px;opacity:.7"></div></div></td>
    <td>${r[3]}</td><td>${r[4]}</td><td class="dim">${r[5]}</td>
    <td class="dim">${r[6]}</td></tr>`).join("");}
  render();
  let cur=-1,asc=false;
  document.querySelectorAll("#top th").forEach(th=>th.onclick=()=>{
    const k=+th.dataset.k;asc=cur===k?!asc:true;cur=k;
    D.top.sort((a,b)=>{const x=a[k],y=b[k];
      return (typeof x==="number"?x-y:String(x).localeCompare(String(y)))*(asc?1:-1);});
    render();});
})();
(function(){
  const p=D.params;
  document.getElementById("paramsbox").innerHTML=
   `排查参数：时间窗 ±${p.t_window_min}min · 密接 ≤${p.r_close_m}m/${p.dur_close_min}min · `+
   `伴随 ≤${p.r_companion_m}m/${p.dur_companion_min}min · 泛化 ≤${p.r_general_m}m · 上报周期 ${p.period_min}min<br>`+
   `风险分 = 100×(1−exp(−Σ加权共处分钟/τ))，τ=${p.dur_close_min}min · 夜间同站×0.6 · 共行×1.3<br>`+
   `数据全部为模拟/脱敏数据，仅用于公共卫生流调技术教学演示。`;
})();

/* ---------- 启动 ---------- */
renderLegend();
fit();hist();hourly();netdraw();
window.addEventListener("resize",()=>{fit();hist();hourly();netdraw();});
setTime(D.tMax);
</script>
</body>
</html>
"""


def write_dashboard(outdir, meta, params, rows, contacts, trajs_m, case_plans, base,
                    net=None, ev=None, calib=None):
    """渲染自包含 HTML 指挥舱，返回路径。"""
    payload = build_payload(meta, params, rows, contacts, trajs_m, case_plans, base,
                            net=net, ev=ev, calib=calib)
    payload["t0ms"] = int(base.timestamp() * 1000)   # 时间轴 0 点 = 数据基准时刻
    html = TEMPLATE.replace("__TITLE__", str(payload["title"])) \
                   .replace("__DATA__", json.dumps(payload, ensure_ascii=False,
                                                   separators=(",", ":")))
    path = os.path.join(outdir, "dashboard.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path
