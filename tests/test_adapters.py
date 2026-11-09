# -*- coding: utf-8 -*-
"""接入层：CSV/DB/病例源/基站表/乒乓合并/假名化/反查表/装配。"""
import gzip
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime

from src.adapters.base import CaseInfo, SignalingRecord, _pingpong_smooth, \
    load_trajectories, parse_time
from src.adapters.cases_source import FileCaseSource
from src.adapters.csv_source import CsvSignalingSource
from src.adapters.db_source import DbSignalingSource
from src.adapters.security import Registry, SecurityGate
from src.adapters.station import CsvStationTable


class TestParseTime(unittest.TestCase):
    def test_str(self):
        self.assertEqual(parse_time("2026-10-09 08:00:00", "%Y-%m-%d %H:%M:%S"),
                         datetime(2026, 10, 9, 8, 0, 0))

    def test_epoch(self):
        self.assertEqual(parse_time("1760000000", "epoch"),
                         datetime.fromtimestamp(1760000000))

    def test_epoch_ms(self):
        self.assertEqual(parse_time("1760000000000", "epoch_ms"),
                         datetime.fromtimestamp(1760000000))


class TestPingpong(unittest.TestCase):
    def test_aba_merged(self):
        out, merged = _pingpong_smooth(["A", "B", "A", "A"])
        self.assertEqual(out, ["A", "A", "A", "A"])
        self.assertEqual(merged, 1)

    def test_normal_kept(self):
        out, merged = _pingpong_smooth(["A", "A", "B", "B"])
        self.assertEqual(out, ["A", "A", "B", "B"])
        self.assertEqual(merged, 0)


class TestCsvSource(unittest.TestCase):
    def test_fields_mapping_and_gz(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "sig.csv.gz")
            with gzip.open(path, "wt", encoding="utf-8", newline="") as f:
                f.write("MSISDN,START_TIME,LAC_CI\r\n")
                f.write("13900000001,2026-10-16 09:00:00,22840_11007\r\n")
                f.write("13900000002,bad-time,22840_11010\r\n")   # 坏时间被跳过
            src = CsvSignalingSource(
                path, fields={"device": "MSISDN", "time": "START_TIME", "station": "LAC_CI"},
                time_format="%Y-%m-%d %H:%M:%S")
            recs = list(src.iter_records())
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0].device, "13900000001")
            self.assertEqual(recs[0].station, "22840_11007")
            self.assertEqual(recs[0].ts, datetime(2026, 10, 16, 9, 0, 0))


class TestDbSource(unittest.TestCase):
    def test_sqlite(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "t.sqlite")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE S (MSISDN TEXT, T TEXT, CI TEXT)")
            conn.execute("INSERT INTO S VALUES ('139', '2026-10-16 09:00:00', 'c1')")
            conn.commit()
            conn.close()
            src = DbSignalingSource(driver="sqlite", database=db,
                                    sql="SELECT MSISDN, T, CI FROM S",
                                    fields={"device": "MSISDN", "time": "T", "station": "CI"})
            recs = list(src.iter_records())
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0].station, "c1")
            src.close()


class TestStationTable(unittest.TestCase):
    def test_alias_columns(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         encoding="utf-8", newline="") as f:
            f.write("eci,longitude,latitude\r\n1001,121.4,31.2\r\n")
            path = f.name
        try:
            st = CsvStationTable(path)
            self.assertEqual(st.lookup("1001"), (121.4, 31.2))
            self.assertEqual(st.bbox(), (121.4, 31.2, 121.4, 31.2))
        finally:
            os.unlink(path)

    def test_explicit_fields(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         encoding="utf-8", newline="") as f:
            f.write("x,y,z\r\nS1,121.5,31.3\r\n")
            path = f.name
        try:
            st = CsvStationTable(path, fields={"station": "x", "lon": "y", "lat": "z"})
            self.assertEqual(st.size(), 1)
        finally:
            os.unlink(path)


class TestCaseSource(unittest.TestCase):
    def test_file_formats(self):
        with tempfile.TemporaryDirectory() as td:
            # 两种形态：纯数组 / cases 包装
            for name, payload in (
                ("a.json", [{"phone": "139", "infect_from": "2026-10-16 00:00:00",
                             "infect_to": "2026-10-17 00:00:00"}]),
                ("b.json", {"cases": [{"phone": "138", "alias": "X",
                                       "infect_from": "2026-10-16 00:00:00",
                                       "infect_to": "2026-10-17 00:00:00"}]}),
            ):
                p = os.path.join(td, name)
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(payload, f)
                cases = list(FileCaseSource(p).iter_cases())
                self.assertEqual(len(cases), 1)
                self.assertTrue(cases[0].infect_from)


class TestSecurity(unittest.TestCase):
    def test_gate_stable_and_passthrough(self):
        g1 = SecurityGate(b"salt", audit_path=os.path.join(tempfile.gettempdir(), "a.log"))
        g2 = SecurityGate(b"salt", audit_path=os.path.join(tempfile.gettempdir(), "b.log"))
        # 同盐同值稳定
        self.assertEqual(g1.pseudonymize("13900000001"),
                         g2.pseudonymize("13900000001"))
        g3 = SecurityGate(b"other", audit_path=os.path.join(tempfile.gettempdir(), "c.log"))
        self.assertNotEqual(g1.pseudonymize("13900000001"),
                            g3.pseudonymize("13900000001"))
        # 已是 16 位 hex 假名 → 直通
        pseudo = g1.pseudonymize("13900000001")
        self.assertEqual(g1.pseudonymize(pseudo), pseudo)

    def test_registry(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "reg.json")
            reg = Registry(p)
            reg.update({"abc": "139"})
            self.assertEqual(len(reg), 1)
            self.assertEqual(Registry(p).reidentify(["abc", "zzz"]),
                             {"abc": "139", "zzz": ""})


class TestLoadTrajectories(unittest.TestCase):
    def _source(self, recs):
        class S:
            def iter_records(self):
                yield from recs

            def close(self):
                pass
        return S()

    def test_station_lookup_and_pingpong(self):
        with tempfile.TemporaryDirectory() as td:
            st_path = os.path.join(td, "st.csv")
            with open(st_path, "w", encoding="utf-8", newline="") as f:
                f.write("station,lon,lat\r\nA,121.4,31.2\r\nB,121.5,31.3\r\n")
            st = CsvStationTable(st_path)
            recs = [SignalingRecord(device="d", ts=datetime(2026, 10, 16, 8 + i // 4, (i * 15) % 60),
                                    station=["A", "B", "A", "A"][i])
                    for i in range(4)]
            trajs, stats, _ = load_trajectories(self._source(recs), st)
            self.assertEqual(stats["pingpong_merged"], 1)
            self.assertEqual(len(trajs["d"]), 4)
            self.assertEqual(trajs["d"][1][1], 121.4)   # B 回填为 A

    def test_pseudonymize_and_registry(self):
        with tempfile.TemporaryDirectory() as td:
            gate = SecurityGate(b"salt", audit_path=os.path.join(td, "audit.log"))
            recs = [SignalingRecord(device="13900000001", ts=datetime(2026, 10, 16, 8),
                                    lon=121.4, lat=31.2)]
            trajs, _, registry = load_trajectories(self._source(recs), None, gate,
                                                   keep_raw=True)
            (pseudo,) = trajs.keys()
            self.assertEqual(len(pseudo), 16)
            self.assertNotEqual(pseudo, "13900000001")
            self.assertEqual(registry, {pseudo: "13900000001"})


if __name__ == "__main__":
    unittest.main()
