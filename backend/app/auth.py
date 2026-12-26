"""Minimal officer authentication: PBKDF2 password hashes + HMAC-signed bearer tokens.

Kept dependency-free on purpose (no bcrypt/JWT native wheels). In production this would be the
insurer's SSO (SAML/OIDC); the workbench only needs a username and role.
"""
import base64
import hashlib
import hmac
import json
import os
import time

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User

TOKEN_TTL_S = 12 * 3600


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(candidate.hex(), digest_hex)


def _sign(body: bytes) -> str:
    key = get_settings().secret_key.encode()
    return base64.urlsafe_b64encode(hmac.new(key, body, hashlib.sha256).digest()).decode().rstrip("=")


def issue_token(user: User) -> str:
    body = json.dumps({"u": user.username, "r": user.role, "exp": int(time.time()) + TOKEN_TTL_S}).encode()
    return base64.urlsafe_b64encode(body).decode().rstrip("=") + "." + _sign(body)


def _decode(token: str) -> dict:
    try:
        b64, sig = token.split(".")
        body = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(401, "Invalid token") from exc
    if not hmac.compare_digest(sig, _sign(body)):
        raise HTTPException(401, "Invalid token")
    data = json.loads(body)
    if data["exp"] < time.time():
        raise HTTPException(401, "Session expired")
    return data


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Not signed in")
    data = _decode(authorization.split(" ", 1)[1])
    user = db.scalar(select(User).where(User.username == data["u"], User.active.is_(True)))
    if not user:
        raise HTTPException(401, "Unknown user")
    return user


def require_supervisor(user: User = Depends(current_user)) -> User:
    if user.role != "supervisor":
        raise HTTPException(403, "Supervisor only")
    return user


DEMO_USERS = [
    ("officer1", "Asha Kulkarni", "officer"),
    ("officer2", "Rahul Menon", "officer"),
    ("officer3", "Priya Shah", "officer"),
    ("officer4", "Imran Qureshi", "officer"),
    ("officer5", "Neha Gupta", "officer"),
    ("supervisor", "Dr. K. Rao (Claims Head)", "supervisor"),
]
DEMO_PASSWORD = "starr-demo"


def seed_users(db: Session) -> None:
    for username, name, role in DEMO_USERS:
        if not db.scalar(select(User).where(User.username == username)):
            db.add(User(username=username, full_name=name, role=role, password_hash=hash_password(DEMO_PASSWORD)))
    db.commit()
