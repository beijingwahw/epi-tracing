# -*- coding: utf-8 -*-
"""基站资源表适配器：基站标识(LAC/CI、ECI 等) -> (经度, 纬度)。

真实信令通常只携带基站号，位置需经运营商的基站资源表换算；
表格式为 CSV：station_id,lon,lat（表头字段名可经 fields 映射）。
"""
import csv
import gzip
import os
from typing import Optional


_ID_ALIASES = ("station", "station_id", "stationid", "lac_ci", "lacci", "cell_id",
               "cellid", "eci", "enodeb_id", "基站", "基站编号")
_LON_ALIASES = ("lon", "lng", "longitude", "long", "经度")
_LAT_ALIASES = ("lat", "latitude", "纬度")


def _resolve_columns(header, fmap, *alias_groups):
    """优先用 fields 映射，其次按常见别名（大小写不敏感）自动识别列名。"""
    resolved = []
    lower = {h.strip().lower(): h for h in header}
    for aliases, key in zip(alias_groups, ("station", "lon", "lat")):
        name = (fmap or {}).get(key)
        if name and name in header:
            resolved.append(name)
            continue
        for a in aliases:
            if a in lower:
                resolved.append(lower[a])
                break
        else:
            resolved.append(None)
    return resolved


class CsvStationTable:
    def __init__(self, path: str,
                 fields: Optional[dict] = None,
                 encoding: str = "utf-8"):
        self._pos = {}
        opener = gzip.open if str(path).endswith(".gz") else open
        with opener(path, "rt", encoding=encoding, newline="") as f:
            rd = csv.DictReader(f)
            c_id, c_lon, c_lat = _resolve_columns(rd.fieldnames or [], fields,
                                                  _ID_ALIASES, _LON_ALIASES, _LAT_ALIASES)
            if not (c_id and c_lon and c_lat):
                raise ValueError(
                    f"基站资源表列无法识别: {path}（表头 {rd.fieldnames}；"
                    f"可在 profile 的 station_table.fields 里显式映射 station/lon/lat）")
            for row in rd:
                sid = (row.get(c_id) or "").strip()
                if not sid:
                    continue
                try:
                    self._pos[sid] = (float(row[c_lon]), float(row[c_lat]))
                except (TypeError, ValueError, KeyError):
                    continue
        if not self._pos:
            raise ValueError(f"基站资源表为空或字段不符: {path}")

    def lookup(self, station_id: str) -> Optional[tuple[float, float]]:
        return self._pos.get((station_id or "").strip())

    def bbox(self):
        if not self._pos:
            return None
        lons = [p[0] for p in self._pos.values()]
        lats = [p[1] for p in self._pos.values()]
        return min(lons), min(lats), max(lons), max(lats)

    def size(self):
        return len(self._pos)
