# -*- coding: utf-8 -*-
"""Kafka 实时信令流适配器（准实时排查扩展预留）。

适用场景：运营商信令采集侧已把位置类事件发布到 Kafka 主题
（JSON 消息体），排查侧订阅后可做滚动时空交集计算。

依赖：pip install confluent-kafka
消息体字段经 profiles 的 fields 映射，与 CSV/DB 适配器同构。
"""
from typing import Iterator, Optional

from .base import SignalingRecord, SignalingSource, parse_time


class KafkaSignalingSource(SignalingSource):
    def __init__(self, bootstrap_servers: str, topic: str,
                 group_id: str = "epi-tracing",
                 fields: Optional[dict] = None,
                 time_format: str = "epoch_ms",
                 idle_stop_sec: int = 10,
                 max_records: int = 500000,
                 security_protocol: str = "", sasl_user: str = "", sasl_pass: str = ""):
        try:
            from confluent_kafka import Consumer
        except ImportError as e:
            raise RuntimeError(
                "Kafka 适配器需要 confluent-kafka：pip install confluent-kafka\n"
                "（离线/数仓场景请使用 csv / db 适配器）") from e
        conf = {"bootstrap.servers": bootstrap_servers,
                "group.id": group_id,
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False}
        if security_protocol:
            conf["security.protocol"] = security_protocol
            if sasl_user:
                conf.update({"sasl.mechanisms": "PLAIN",
                             "sasl.username": sasl_user, "sasl.password": sasl_pass})
        self._consumer = Consumer(conf)
        self._consumer.subscribe([topic])
        fmap = fields or {}
        self._key = {k: fmap.get(k) or k for k in
                     ("device", "time", "lon", "lat", "station", "event")}
        self._tf = time_format
        self._idle_stop = idle_stop_sec
        self._idle_reset = idle_stop_sec         # 收到消息后恢复的空转阈值
        self._max = max_records

    def iter_records(self) -> Iterator[SignalingRecord]:
        import json as _json
        n = 0
        while n < self._max:
            msg = self._consumer.poll(1.0)
            if msg is None:                      # 空转计时，超时即认为本批消费完成
                self._idle_stop -= 1
                if self._idle_stop <= 0:
                    return
                continue
            self._idle_stop = self._idle_reset
            if msg.error():
                continue
            try:
                payload = _json.loads(msg.value().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            dev = payload.get(self._key["device"])
            ts_raw = payload.get(self._key["time"])
            if not dev or ts_raw is None:
                continue
            try:
                ts = parse_time(ts_raw, self._tf)
            except (ValueError, TypeError, OverflowError):
                continue

            def _flt(k):
                v = payload.get(self._key[k])
                if v in (None, ""):
                    return None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None

            st = payload.get(self._key["station"])
            ev = payload.get(self._key["event"])
            yield SignalingRecord(
                device=str(dev), ts=ts,
                lon=_flt("lon"), lat=_flt("lat"),
                station=str(st).strip() if st is not None else None,
                event=str(ev).strip() if ev is not None else None,
            )
            n += 1

    def close(self):
        try:
            self._consumer.close()
        except Exception:
            pass
