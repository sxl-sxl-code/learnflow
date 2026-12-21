"""Resolve credentials only in the owning user's request or ingestion job."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.config.settings import Settings, get_settings
from app.models import UserIntegration

DEEPSEEK_URL = "https://api.deepseek.com"


def _development_key() -> bytes:
    # Publish a fully written, owner-only key even on concurrent first saves.
    path = Path("data/integrations.key")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent) as tmp:
            tmp.write(Fernet.generate_key())
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    return path.read_bytes()


def cipher() -> Fernet:
    settings = get_settings()
    key = settings.integration_encryption_key
    try:
        if not key and settings.app_env == "development":
            return Fernet(_development_key())
        return Fernet(key or "")
    except (OSError, ValueError):
        raise HTTPException(503, "服务器未正确配置 INTEGRATION_ENCRYPTION_KEY，请联系管理员。") from None


def encrypt(row: UserIntegration, secret: str) -> str:
    payload = json.dumps([row.user_id, row.service, row.library_id, secret]).encode()
    return cipher().encrypt(payload).decode()


def decrypt(row: UserIntegration) -> str:
    try:
        owner, service, library, secret = json.loads(cipher().decrypt(row.ciphertext.encode()))
        if (owner, service, library) != (row.user_id, row.service, row.library_id):
            raise InvalidToken
        return secret
    except (InvalidToken, ValueError):
        raise HTTPException(503, "个人密钥无法解密，请联系管理员或重新保存。") from None


def model_settings(db: Session, user_id: str, settings: Settings | None = None) -> Settings:
    settings = settings or get_settings()
    row = db.get(UserIntegration, (user_id, "deepseek"))
    if not row:
        return settings
    # A personal key is never sent to a server-configured third-party proxy.
    return settings.model_copy(update={
        "llm_provider": "deepseek", "deepseek_base_url": DEEPSEEK_URL, "deepseek_api_key": decrypt(row),
    })


def github_token(db: Session, user_id: str) -> str | None:
    row = db.get(UserIntegration, (user_id, "github"))
    return decrypt(row) if row else None
