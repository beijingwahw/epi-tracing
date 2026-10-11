# -*- coding: utf-8 -*-
"""数据接入抽象接口（适配器模式）。

真实运营商信令的物理形态各异（离线 CSV 导出 / 数仓 SQL / Kafka 实时流 /
疾控推送 API），字段命名、时间格式、定位方式（基站号需查基站资源表换算
经纬度）也各不相同。本包把这些差异隔离在适配器层：所有数据源只需产出
统一的 `SignalingRecord` / `CaseInfo` 流，排查算法层完全不变。

典型接入配置见 profiles/*.json（连接描述文件）。
"""
from .base import CaseInfo, CaseSource, SignalingRecord, SignalingSource, StationTable, load_trajectories
from .config import build_case_source, build_signaling_source, build_station_table, load_profile
from .csv_source import CsvSignalingSource
from .station import CsvStationTable

__all__ = [
    "CaseInfo", "CaseSource", "SignalingRecord", "SignalingSource", "StationTable",
    "load_trajectories", "load_profile", "build_signaling_source", "build_case_source",
    "build_station_table", "CsvSignalingSource", "CsvStationTable",
]
