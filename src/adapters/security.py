# -*- coding: utf-8 -*-
"""脱敏与审计安全层。

职责边界（对齐真实合规流程）：
  - 疾控/排查侧（SecurityGate）：所有进入排查系统的原始标识（手机号/IMSI）
    一律经 HMAC-SHA256 + 盐值转成不可逆假名；盐值由密钥管理保管，
    系统内不落任何明文标识；每一次数据访问写入审计日志。
  - 运营商侧（Registry）：唯一持有 假名->原始号码 映射（反查表）的一方。
    排查出的筛查名单（假名）需经授权函返回运营商反查真实号码后，
    才能落地为可通知的管控名单。

本演示中盐值保存在 secrets/salt.key（生产环境应使用 KMS/HSM），
反查表保存在 secrets/registry.json（生产环境应置于运营商隔离网段）。
"""
import hashlib
import hmac
import json
import os
import secrets as _secrets
from datetime import datetime


class SecurityGate:
    """标识假名化 + 访问审计。"""

    def __init__(self, salt: bytes, audit_path: str = "audit/audit.log",
                 actor: str = "cdc_user", enabled: bool = True):
        self._salt = salt
        self._audit_path = audit_path
        self.actor = actor
        self.enabled = enabled

    @classmethod
    def from_profile(cls, profile: dict, root: str = ".",
                     audit_path: str = None, actor: str = None) -> "SecurityGate":
        salt_dir = os.path.join(root, "secrets")
        salt_path = profile.get("salt_path") or os.path.join(salt_dir, "salt.key")
        if not os.path.isabs(salt_path):
            salt_path = os.path.join(root, salt_path)
        os.makedirs(os.path.dirname(salt_path), exist_ok=True)
        if os.path.exists(salt_path):
            with open(salt_path, "rb") as f:
                salt = f.read().strip()
            if not salt:
                salt = _secrets.token_hex(32).encode()
                with open(salt_path, "wb") as f:
                    f.write(salt)
        else:
            salt = _secrets.token_hex(32).encode()
            with open(salt_path, "wb") as f:
                f.write(salt)
        return cls(
            salt,
            audit_path=audit_path or os.path.join(root, "audit", "audit.log"),
            actor=actor or profile.get("actor", "cdc_user"),
            enabled=bool(profile.get("hash_identity", True)),
        )

    def pseudonymize(self, raw: str) -> str:
        """原始标识 -> 16 位十六进制假名（HMAC-SHA256 截断）。

        同一盐值下可重复（跨批数据可关联），无盐不可逆。
        若输入已是本系统格式的假名（16 位 hex），原样返回。
        """
        raw = raw.strip()
        if len(raw) == 16 and all(c in "0123456789abcdef" for c in raw.lower()) \
                and not raw.isdigit():
            return raw.lower()
        return hmac.new(self._salt, raw.upper().encode("utf-8"),
                        hashlib.sha256).hexdigest()[:16]

    def audit(self, action: str, detail: dict):
        """追加一条审计记录（JSON Lines）。"""
        os.makedirs(os.path.dirname(self._audit_path), exist_ok=True)
        entry = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "actor": self.actor, "action": action, **detail}
        with open(self._audit_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


class Registry:
    """运营商侧反查表：假名 -> 原始标识。

    ⚠️ 仅限运营商在授权范围内使用：疾控将筛查名单（假名）连同授权函
    提交运营商，由运营商反查号码并直接下发管控通知；本表绝不应进入
    排查侧系统。
    """

    def __init__(self, path: str):
        self.path = path
        self._map: dict = {}
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self._map = json.load(f)

    def update(self, registry: dict):
        self._map.update(registry)
        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self._map, f, ensure_ascii=False, indent=1)

    def reidentify(self, pseudonyms) -> dict:
        return {p: self._map.get(p, "") for p in pseudonyms}

    def __len__(self):
        return len(self._map)
