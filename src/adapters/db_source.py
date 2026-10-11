# -*- coding: utf-8 -*-
"""数据库适配器：直接从运营商数据仓库查询信令。

- driver="sqlite"：零依赖，可用于联调与演示（samples/demo.sqlite）；
- driver="pymysql" / "psycopg2"：生产库（MySQL/PostgreSQL 等），
  需自行安装对应驱动包；Hive/Spark 场景可先用导出任务落成 CSV 再走
  CSV 适配器，或按同样接口扩展 Thrift/JDBC 适配器。

sql 中可使用占位符 {t_from} {t_to}（传染期窗口，与 trace 联动时注入）。
"""
from typing import Iterator, Optional

from .base import SignalingRecord, SignalingSource, parse_time


class DbSignalingSource(SignalingSource):
    def __init__(self, driver: str = "sqlite",
                 database: str = "",
                 host: str = "", port: int = 0,
                 user: str = "", password: str = "",
                 sql: str = "",
                 fields: Optional[dict] = None,
                 time_format: str = "%Y-%m-%d %H:%M:%S",
                 limit: Optional[int] = None):
        self._driver = driver
        self._sql = sql
        self._tf = time_format
        self._limit = limit
        fmap = fields or {}
        self._col = {
            "device": fmap.get("device", "MSISDN"),
            "time": fmap.get("time", "START_TIME"),
            "lon": fmap.get("lon"),
            "lat": fmap.get("lat"),
            "station": fmap.get("station", "LAC_CI"),
            "event": fmap.get("event"),
        }
        self._params = dict(database=database, host=host, port=port,
                            user=user, password=password)
        self._conn = self._connect()

    def _connect(self):
        if self._driver == "sqlite":
            import sqlite3
            return sqlite3.connect(self._params["database"])
        if self._driver == "pymysql":
            try:
                import pymysql
            except ImportError as e:
                raise RuntimeError("请先安装 pymysql: pip install pymysql") from e
            return pymysql.connect(host=self._params["host"], port=self._params["port"],
                                   user=self._params["user"],
                                   password=self._params["password"],
                                   database=self._params["database"])
        if self._driver == "psycopg2":
            try:
                import psycopg2
            except ImportError as e:
                raise RuntimeError("请先安装 psycopg2: pip install psycopg2-binary") from e
            return psycopg2.connect(host=self._params["host"], port=self._params["port"],
                                    user=self._params["user"],
                                    password=self._params["password"],
                                    dbname=self._params["database"])
        raise ValueError(f"不支持的 driver: {self._driver}（sqlite/pymysql/psycopg2）")

    def iter_records(self) -> Iterator[SignalingRecord]:
        cur = self._conn.cursor()
        cur.execute(self._sql)
        cols = [d[0] for d in cur.description]

        def _get(row, name):
            if not name or name not in cols:
                return None
            return row[cols.index(name)]

        n = 0
        for row in cur:
            dev, ts_raw = _get(row, self._col["device"]), _get(row, self._col["time"])
            if not dev or not ts_raw:
                continue
            try:
                ts = parse_time(ts_raw, self._tf)
            except (ValueError, TypeError, OverflowError):
                continue

            def _flt(name):
                v = _get(row, self._col[name])
                if v in (None, ""):
                    return None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None

            station = _get(row, self._col["station"])
            event = _get(row, self._col["event"])
            yield SignalingRecord(
                device=str(dev), ts=ts,
                lon=_flt("lon"), lat=_flt("lat"),
                station=str(station).strip() if station is not None else None,
                event=str(event).strip() if event is not None else None,
            )
            n += 1
            if self._limit and n >= self._limit:
                return
        cur.close()

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass
