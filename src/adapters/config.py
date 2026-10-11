# -*- coding: utf-8 -*-
"""连接描述文件（profile）加载与数据源装配。

profile 是"真实运营商数据接入"的唯一配置入口，JSON 格式：

{
  "name": "运营商A-离线导出(演示)",
  "signaling": {
    "type": "csv | db | kafka",
    ...                 // 各类型专属参数: path/delimiter/fields 或 driver/sql 或 bootstrap/topic
  },
  "station_table": "samples/station_table.csv",   // 可选, 基站号->经纬度
  "cases": { "type": "file | api", ... },          // 病例信息源
  "hash_identity": true,      // 原始标识是否需假名化(运营商侧已脱敏则 false)
  "keep_registry": true,      // 运营商侧是否留存反查表
  "base_date": "2026-10-16"   // 时间基准(缺省取病例传染期最早日期)
}
"""
import json
import os

from .base import CaseSource, SignalingSource
from .cases_source import ApiCaseSource, FileCaseSource
from .csv_source import CsvSignalingSource
from .db_source import DbSignalingSource
from .kafka_source import KafkaSignalingSource
from .station import CsvStationTable

SIGNALING_SOURCES = {"csv": CsvSignalingSource, "db": DbSignalingSource,
                     "kafka": KafkaSignalingSource}
CASE_SOURCES = {"file": FileCaseSource, "api": ApiCaseSource}


def load_profile(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        profile = json.load(f)
    sig = profile.get("signaling")
    if not sig or sig.get("type") not in SIGNALING_SOURCES:
        raise ValueError(f"profile 缺少有效 signaling.type（可选: {sorted(SIGNALING_SOURCES)}）")
    return profile


def build_signaling_source(profile: dict, root: str = ".",
                           time_window=None, limit=None) -> SignalingSource:
    """按 profile 装配信令数据源。time_window=(t_from_str, t_to_str) 可注入 SQL。"""
    cfg = dict(profile["signaling"])
    stype = cfg.pop("type")
    if stype == "db" and time_window:
        t_from, t_to = time_window
        cfg["sql"] = cfg["sql"].replace("{t_from}", str(t_from)).replace("{t_to}", str(t_to))
    if stype == "csv" and not os.path.isabs(cfg.get("path", "")):
        cfg["path"] = os.path.join(root, cfg["path"])
    if stype == "db" and cfg.get("driver") == "sqlite" and not os.path.isabs(cfg.get("database", "")):
        cfg["database"] = os.path.join(root, cfg["database"])
    if limit:
        cfg["limit"] = limit
    return SIGNALING_SOURCES[stype](**cfg)


def build_station_table(profile: dict, root: str = "."):
    """装配基站资源表（profile 未配置则返回 None）。"""
    cfg = profile.get("station_table")
    if not cfg:
        return None
    if isinstance(cfg, str):
        cfg = {"path": cfg}
    path = cfg["path"]
    if not os.path.isabs(path):
        path = os.path.join(root, path)
    return CsvStationTable(path, fields=cfg.get("fields"),
                           encoding=cfg.get("encoding", "utf-8"))


def build_case_source(cases_cfg: dict, root: str = ".") -> CaseSource:
    cfg = dict(cases_cfg)
    ctype = cfg.pop("type", "file")
    if ctype == "file" and not os.path.isabs(cfg.get("path", "")):
        cfg["path"] = os.path.join(root, cfg["path"])
    if ctype == "api" and cfg.get("cache_path") and not os.path.isabs(cfg["cache_path"]):
        cfg["cache_path"] = os.path.join(root, cfg["cache_path"])
    return CASE_SOURCES[ctype](**cfg)
