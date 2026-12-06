from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.db.session import get_db
from app.models import User


bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthIdentity:
    user_id: str
    email: str


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    iterations = 310_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, encoded: str | None) -> bool:
    if not encoded:
        return False
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), _b64decode(salt), int(iterations))
        return hmac.compare_digest(actual, _b64decode(expected))
    except (ValueError, TypeError):
        return False


DUMMY_PASSWORD_HASH = hash_password("learnflow-dummy-password")


def create_access_token(user: User) -> tuple[str, int]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.auth_token_expire_minutes)
    header = _b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64encode(json.dumps({
        "sub": user.id, "email": user.email, "iat": int(now.timestamp()), "exp": int(expires.timestamp()),
        "iss": settings.auth_issuer,
    }, separators=(",", ":")).encode())
    signature = _b64encode(hmac.new(settings.auth_secret_key.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{signature}", int((expires - now).total_seconds())


def decode_access_token(token: str) -> AuthIdentity:
    settings = get_settings()
    try:
        header, payload, signature = token.split(".")
        expected = _b64encode(hmac.new(
            settings.auth_secret_key.encode(), f"{header}.{payload}".encode(), hashlib.sha256,
        ).digest())
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        claims = json.loads(_b64decode(payload))
        if claims.get("iss") != settings.auth_issuer or int(claims["exp"]) <= int(datetime.now(timezone.utc).timestamp()):
            raise ValueError
        return AuthIdentity(str(claims["sub"]), str(claims["email"]))
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or expired access token") from exc


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication required")
    identity = decode_access_token(credentials.credentials)
    user = db.scalar(select(User).where(User.id == identity.user_id, User.email == identity.email))
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="account is unavailable")
    return user


def enforce_user_id(requested_user_id: str | None, current_user: User) -> str:
    if requested_user_id is not None and requested_user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user_id does not match authenticated user")
    return current_user.id
