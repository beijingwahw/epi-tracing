# -*- coding: utf-8 -*-
"""接入层抽象基类与统一数据模型。"""
import abc
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator, Optional


@dataclass
class SignalingRecord:
    """一条规范化信令记录（各适配器的统一输出）。"""
    device: str                       # 设备标识: 原始(MSISDN/IMSI)或已脱敏哈希
    ts: datetime                      # 信令时间
    lon: Optional[float] = None       # 经度（数据源直接给出时）
    lat: Optional[float] = None       # 纬度
    station: Optional[str] = None     # 基站标识（LAC/CI、ECI、SAC 等）
    event: Optional[str] = None       # 事件类型（位置更新/切换/呼叫等）


@dataclass
class CaseInfo:
    """一名确诊病例及其传染期窗口。"""
    device: str                       # 病例设备标识（原始或哈希，与信令同一标识体系）
    alias: str = ""
    infect_from: Optional[datetime] = None
    infect_to: Optional[datetime] = None
    scene: str = ""


class SignalingSource(abc.ABC):
    """信令数据源接口。实现类只需把外部数据逐条转成 SignalingRecord。

    坐标与脱敏不在实现类内处理：无坐标记录携带 station 标识，
    由 load_trajectories() 统一查基站资源表换算并做假名化。
    """

    @abc.abstractmethod
    def iter_records(self) -> Iterator[SignalingRecord]:
        ...

    def close(self) -> None:
        pass


class CaseSource(abc.ABC):
    """确诊病例信息源（疾控系统推送等）。"""

    @abc.abstractmethod
    def iter_cases(self) -> Iterator[CaseInfo]:
        ...


class StationTable(abc.ABC):
    """基站资源表接口：基站标识 -> (经度, 纬度)。"""

    @abc.abstractmethod
    def lookup(self, station_id: str) -> Optional[tuple[float, float]]:
        ...

    @abc.abstractmethod
    def bbox(self) -> Optional[tuple[float, float, float, float]]:
        """(min_lon, min_lat, max_lon, max_lat)，供局部坐标系与制图使用。"""
        ...


def parse_time(value, fmt: str) -> datetime:
    """按描述文件的时间格式解析时间值。

    fmt 取值: "epoch"(秒) / "epoch_ms"(毫秒) / strftime 格式串，
    缺省按 ISO "YYYY-MM-DD HH:MM:SS" 解析。
    """
    s = str(value).strip()
    if fmt == "epoch":
        return datetime.fromtimestamp(int(float(s)))
    if fmt == "epoch_ms":
        return datetime.fromtimestamp(int(float(s)) / 1000.0)
    return datetime.strptime(s, fmt or "%Y-%m-%d %H:%M:%S")


def _pingpong_smooth(stations: list) -> tuple:
    """乒乓切换合并：A,B,A 型单样本偏移回填为 A。

    真实网络中设备在小区边缘会在相邻基站间快速来回（乒乓切换），
    造成"瞬间共处"假象；主流处理是把快速往复归属回主服务小区。
    返回 (平滑后序列, 被合并的样本数)。
    """
    out = list(stations)
    merged = 0
    for i in range(1, len(out) - 1):
        if out[i] and out[i] != out[i - 1] and out[i + 1] == out[i - 1]:
            out[i] = out[i - 1]
            merged += 1
    return out, merged


def load_trajectories(source: SignalingSource,
                      station_table: Optional[StationTable] = None,
                      gate=None,
                      keep_raw: bool = False,
                      full: bool = False,
                      pingpong_filter: bool = True):
    """把任意数据源的记录流加工为排查算法所需轨迹。

    - 无经纬度但携带基站号的记录，经基站资源表换算坐标；
    - pingpong_filter=True 且记录携带基站号时，先做乒乓切换合并
      （单样本基站偏移回填），消除"瞬间同基站"假接触；
    - 若提供 SecurityGate(gate) 且启用，原始标识被替换为 HMAC-SHA256 假名
      （病例名单使用同一盐值哈希后即可与信令关联）；
    - keep_raw=True 时额外返回 假名->原始标识 映射（仅限运营商侧留存，
      即"反查表"，生产环境应存放于隔离网段并加密）；
    - full=True 时轨迹点保留 (ts, lon, lat, station, event)，
      供 ingest 落地规范信令使用；否则为 (ts, lon, lat)。

    返回 (trajectories, stats, registry):
      trajectories: {假名: [(ts, lon, lat[, station, event]), ...]}（按时间升序）
    """
    raw = {}
    stats = Counter()
    registry: dict = {}
    for rec in source.iter_records():
        dev = rec.device.strip() if rec.device else ""
        if not dev:
            stats["no_device"] += 1
            continue
        if gate is not None and gate.enabled:
            pseudo = gate.pseudonymize(dev)
            if keep_raw and pseudo not in registry:
                registry[pseudo] = dev
            dev = pseudo
        raw.setdefault(dev, []).append(
            (rec.ts, rec.lon, rec.lat, (rec.station or "").strip(), rec.event or ""))
        stats["records"] += 1

    trajs = {}
    for dev, seq in raw.items():
        seq.sort(key=lambda s: s[0])
        if pingpong_filter and any(s[3] for s in seq):
            sts, merged = _pingpong_smooth([s[3] for s in seq])
            if merged:
                stats["pingpong_merged"] += merged
                seq = [(ts, lon, lat, st2, ev)
                       for (ts, lon, lat, _, ev), st2 in zip(seq, sts)]
        pts = []
        for ts, lon, lat, st, ev in seq:
            if (lon is None or lat is None) and st:
                pos = station_table.lookup(st) if station_table else None
                if pos is None:
                    stats["unknown_station"] += 1
                    continue
                lon, lat = pos
            if lon is None or lat is None:
                stats["no_position"] += 1
                continue
            pts.append((ts, lon, lat, st, ev) if full else (ts, lon, lat))
        if pts:
            trajs[dev] = pts
    stats["devices"] = len(trajs)
    return trajs, stats, registry
