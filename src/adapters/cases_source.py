# -*- coding: utf-8 -*-
"""确诊病例信息源。

- FileCaseSource：本地 JSON（疾控推送落地文件 / 人工登记导出）；
- ApiCaseSource：疾控业务系统 HTTP 接口（GET 返回 JSON 数组），
  需 token 鉴权时经 headers 配置。
"""
import json
import os
import urllib.request
from typing import Iterator, Optional

from .base import CaseInfo, CaseSource, parse_time


class FileCaseSource(CaseSource):
    def __init__(self, path: str,
                 fields: Optional[dict] = None,
                 time_format: str = "%Y-%m-%d %H:%M:%S"):
        fmap = fields or {}
        self._col = {
            "device": fmap.get("device", "phone"),
            "alias": fmap.get("alias", "alias"),
            "infect_from": fmap.get("infect_from", "infect_from"),
            "infect_to": fmap.get("infect_to", "infect_to"),
            "scene": fmap.get("scene", "scene"),
        }
        self._tf = time_format
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self._cases = data["cases"] if isinstance(data, dict) and "cases" in data else data

    def iter_cases(self) -> Iterator[CaseInfo]:
        for c in self._cases:
            yield CaseInfo(
                device=str(c.get(self._col["device"], "")).strip(),
                alias=str(c.get(self._col["alias"], "") or ""),
                infect_from=parse_time(c[self._col["infect_from"]], self._tf)
                if c.get(self._col["infect_from"]) else None,
                infect_to=parse_time(c[self._col["infect_to"]], self._tf)
                if c.get(self._col["infect_to"]) else None,
                scene=str(c.get(self._col["scene"], "") or ""),
            )


class ApiCaseSource(CaseSource):
    """疾控推送接口适配器（预留）。

    约定：GET {url} 返回 JSON 数组，元素字段经 fields 映射；
    鉴权 token 经 headers 传入。内网联调时可用 mock 服务替代。
    """

    def __init__(self, url: str,
                 fields: Optional[dict] = None,
                 time_format: str = "%Y-%m-%d %H:%M:%S",
                 headers: Optional[dict] = None,
                 timeout: int = 15,
                 cache_path: Optional[str] = None):
        self._url = url
        self._fmap = fields or {}
        self._tf = time_format
        self._headers = headers or {}
        self._timeout = timeout
        self._cache_path = cache_path

    def iter_cases(self) -> Iterator[CaseInfo]:
        payload = None
        if self._cache_path and os.path.exists(self._cache_path):
            with open(self._cache_path, encoding="utf-8") as f:
                payload = json.load(f)
        else:
            req = urllib.request.Request(self._url, headers=self._headers)
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if self._cache_path:
                os.makedirs(os.path.dirname(self._cache_path) or ".", exist_ok=True)
                with open(self._cache_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=1)
        tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".tmp_cases.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        try:
            src = FileCaseSource(tmp, fields=self._fmap, time_format=self._tf)
            yield from src.iter_cases()
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
