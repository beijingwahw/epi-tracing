# -*- coding: utf-8 -*-
"""离线导出文件适配器：CSV / CSV.gz / TSV。

真实运营商离线导出（话单/信令批次文件）通常是自定义字段命名的
平面文件，经 profiles/*.json 的 fields 映射转换为统一记录。
"""
import csv
import gzip
from typing import Iterator, Optional

from .base import SignalingRecord, SignalingSource, parse_time


def _open_text(path, encoding):
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", encoding=encoding, newline="")
    return open(path, "r", encoding=encoding, newline="")


class CsvSignalingSource(SignalingSource):
    def __init__(self, path: str,
                 fields: Optional[dict] = None,
                 time_format: str = "%Y-%m-%d %H:%M:%S",
                 delimiter: str = ",",
                 encoding: str = "utf-8",
                 limit: Optional[int] = None):
        fmap = fields or {}
        self._col = {
            "device": fmap.get("device", "device_hash"),
            "time": fmap.get("time", "ts"),
            "lon": fmap.get("lon"),
            "lat": fmap.get("lat"),
            "station": fmap.get("station"),
            "event": fmap.get("event"),
        }
        self._tf = time_format
        self._path = path
        self._delim = delimiter
        self._enc = encoding
        self._limit = limit

    def iter_records(self) -> Iterator[SignalingRecord]:
        n = 0
        with _open_text(self._path, self._enc) as f:
            for row in csv.DictReader(f, delimiter=self._delim):
                dev = row.get(self._col["device"])
                ts_raw = row.get(self._col["time"])
                if not dev or not ts_raw:
                    continue
                try:
                    ts = parse_time(ts_raw, self._tf)
                except (ValueError, TypeError, OverflowError):
                    continue

                def _flt(name):
                    src = self._col[name]
                    if not src or row.get(src) in (None, ""):
                        return None
                    try:
                        return float(row[src])
                    except ValueError:
                        return None

                yield SignalingRecord(
                    device=dev,
                    ts=ts,
                    lon=_flt("lon"),
                    lat=_flt("lat"),
                    station=(row.get(self._col["station"]) or "").strip()
                             if self._col["station"] else None,
                    event=(row.get(self._col["event"]) or "").strip()
                           if self._col["event"] else None,
                )
                n += 1
                if self._limit and n >= self._limit:
                    return
