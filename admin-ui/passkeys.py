"""WebAuthn (Passkey) registration and authentication store for HGE admin console."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import urllib.parse

import backend

try:
    from webauthn import (
        generate_authentication_options,
        generate_registration_options,
        options_to_json,
        verify_authentication_response,
        verify_registration_response,
    )
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )
    AVAILABLE = True
except ImportError:
    AVAILABLE = False

PASSKEY_DB = backend.DATA / "passkeys.sqlite"
CHALLENGE_TTL = 300.0
USER_ID = b"hge-admin-owner"
RP_NAME = "HG · Hachimi Gateway"


class PasskeyError(backend.Rejected):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message, status=status)


def _db_path() -> Path:
    return PASSKEY_DB


@contextmanager
def _store():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(path, timeout=2)
    conn.execute("PRAGMA busy_timeout=2000")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS passkeys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            credential_id BLOB UNIQUE NOT NULL,
            public_key BLOB NOT NULL,
            sign_count INTEGER NOT NULL DEFAULT 0,
            name TEXT NOT NULL,
            created_at REAL NOT NULL,
            last_used_at REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS challenges (
            id TEXT PRIMARY KEY,
            challenge BLOB NOT NULL,
            kind TEXT NOT NULL,
            expires_at REAL NOT NULL
        )"""
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def rp_id_for(origin: str) -> str:
    host = (urllib.parse.urlsplit(origin).hostname or "").strip().lower()
    if not host:
        raise PasskeyError("网关域名配置无效，无法使用通行密钥", 500)
    return host


def _require_available() -> None:
    if not AVAILABLE:
        raise PasskeyError("当前运行环境未安装 webauthn 依赖，暂不可用", 503)


def status() -> dict:
    count = 0
    if _db_path().exists():
        try:
            with _store() as db:
                count = int(db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0])
        except sqlite3.Error:
            count = 0
    return {"available": AVAILABLE, "has_passkeys": AVAILABLE and count > 0, "count": count}


def list_passkeys() -> list[dict]:
    with _store() as db:
        rows = db.execute(
            "SELECT id, name, created_at, last_used_at FROM passkeys ORDER BY id ASC"
        ).fetchall()
    return [
        {
            "id": int(r[0]),
            "name": str(r[1]),
            "created_at": int(float(r[2]) * 1000),
            "last_used_at": int(float(r[3]) * 1000) if r[3] is not None else None,
        }
        for r in rows
    ]


def summary() -> dict:
    items = list_passkeys() if AVAILABLE or _db_path().exists() else []
    return {
        "available": AVAILABLE,
        "has_passkeys": AVAILABLE and len(items) > 0,
        "count": len(items),
        "items": items,
    }


def register_options(origin: str) -> dict:
    _require_available()
    rp_id = rp_id_for(origin)
    now = time.time()
    with _store() as db:
        existing = [bytes(r[0]) for r in db.execute("SELECT credential_id FROM passkeys").fetchall()]
        opts = generate_registration_options(
            rp_id=rp_id,
            rp_name=RP_NAME,
            user_id=USER_ID,
            user_name="owner",
            user_display_name="HG 管理员",
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=cid) for cid in existing],
        )
        cid = secrets.token_urlsafe(16)
        db.execute("DELETE FROM challenges WHERE expires_at < ?", (now,))
        db.execute(
            "INSERT INTO challenges(id, challenge, kind, expires_at) VALUES (?, ?, ?, ?)",
            (cid, opts.challenge, "register", now + CHALLENGE_TTL),
        )
    return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}


def register_verify(origin: str, challenge_id: str, credential: dict, name: str = "") -> dict:
    _require_available()
    if not isinstance(challenge_id, str) or not challenge_id.strip():
        raise PasskeyError("登记会话无效，请重试")
    if not isinstance(credential, dict):
        raise PasskeyError("通行密钥数据格式无效")
    clean_name = " ".join(str(name or "").split())[:48] or "未命名设备"
    rp_id = rp_id_for(origin)
    now = time.time()
    with _store() as db:
        row = db.execute(
            "SELECT challenge FROM challenges WHERE id=? AND kind=? AND expires_at>?",
            (challenge_id, "register", now),
        ).fetchone()
        db.execute("DELETE FROM challenges WHERE id=?", (challenge_id,))
        if not row:
            raise PasskeyError("登记会话已过期，请重新发起")
        expected_challenge = bytes(row[0])
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=expected_challenge,
                expected_rp_id=rp_id,
                expected_origin=origin,
                require_user_verification=True,
            )
        except Exception as exc:
            raise PasskeyError(f"通行密钥校验失败：{exc}") from exc
        try:
            cur = db.execute(
                "INSERT INTO passkeys(credential_id, public_key, sign_count, name, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    verified.credential_id,
                    verified.credential_public_key,
                    int(verified.sign_count),
                    clean_name,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise PasskeyError("该通行密钥已登记，请勿重复添加", 409) from exc
        pid = int(cur.lastrowid)
    return {
        "id": pid,
        "name": clean_name,
        "created_at": int(now * 1000),
        "last_used_at": None,
    }


def login_options(origin: str) -> dict:
    _require_available()
    rp_id = rp_id_for(origin)
    now = time.time()
    with _store() as db:
        rows = db.execute("SELECT credential_id FROM passkeys ORDER BY id ASC").fetchall()
        if not rows:
            raise PasskeyError("尚未登记任何 Passkey，请先使用管理密码登录并在系统健康页添加", 400)
        opts = generate_authentication_options(
            rp_id=rp_id,
            allow_credentials=[PublicKeyCredentialDescriptor(id=bytes(r[0])) for r in rows],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        cid = secrets.token_urlsafe(16)
        db.execute("DELETE FROM challenges WHERE expires_at < ?", (now,))
        db.execute(
            "INSERT INTO challenges(id, challenge, kind, expires_at) VALUES (?, ?, ?, ?)",
            (cid, opts.challenge, "login", now + CHALLENGE_TTL),
        )
    return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}


def login_verify(origin: str, challenge_id: str, credential: dict) -> dict:
    _require_available()
    if not isinstance(challenge_id, str) or not challenge_id.strip():
        raise PasskeyError("登录会话无效，请重试", 400)
    if not isinstance(credential, dict):
        raise PasskeyError("通行密钥响应无效", 400)
    try:
        raw_id = base64url_to_bytes(str(credential.get("rawId") or credential.get("id") or ""))
    except Exception as exc:
        raise PasskeyError("通行密钥编号无效", 400) from exc
    rp_id = rp_id_for(origin)
    now = time.time()
    with _store() as db:
        ch = db.execute(
            "SELECT challenge FROM challenges WHERE id=? AND kind=? AND expires_at>?",
            (challenge_id, "login", now),
        ).fetchone()
        db.execute("DELETE FROM challenges WHERE id=?", (challenge_id,))
        if not ch:
            raise PasskeyError("登录验证已过期，请重新点击 Passkey 登录", 400)
        pk = db.execute(
            "SELECT id, public_key, sign_count, name FROM passkeys WHERE credential_id=?",
            (raw_id,),
        ).fetchone()
        if not pk:
            raise PasskeyError("该通行密钥未在此网关登记", 401)
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=bytes(ch[0]),
                expected_rp_id=rp_id,
                expected_origin=origin,
                credential_public_key=bytes(pk[1]),
                credential_current_sign_count=int(pk[2]),
                require_user_verification=True,
            )
        except Exception as exc:
            raise PasskeyError(f"Passkey 验证失败：{exc}", 401) from exc
        db.execute(
            "UPDATE passkeys SET sign_count=?, last_used_at=? WHERE id=?",
            (int(verified.new_sign_count), now, int(pk[0])),
        )
        return {"id": int(pk[0]), "name": str(pk[3])}


def delete_passkey(passkey_id: int) -> dict:
    if not isinstance(passkey_id, int) or isinstance(passkey_id, bool) or passkey_id <= 0:
        raise PasskeyError("无效的通行密钥编号", 400)
    with _store() as db:
        cur = db.execute("DELETE FROM passkeys WHERE id=?", (passkey_id,))
        if cur.rowcount < 1:
            raise PasskeyError("通行密钥不存在或已移除", 404)
    return {"status": "ok", "deleted_id": passkey_id}
