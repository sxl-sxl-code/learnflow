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
from app.llm.endpoints import OFFICIAL, PROVIDERS, allowed_endpoints

DEEPSEEK_URL = OFFICIAL["deepseek"]
PREFERENCE = "active_model"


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


def encrypt(row: UserIntegration, secret: str, **options) -> str:
    payload = json.dumps([row.user_id, row.service, row.library_id, secret, options]).encode()
    return cipher().encrypt(payload).decode()


def unpack(row: UserIntegration) -> tuple[str, dict]:
    try:
        owner, service, library, secret, *options = json.loads(cipher().decrypt(row.ciphertext.encode()))
        if (owner, service, library) != (row.user_id, row.service, row.library_id):
            raise InvalidToken
        return secret, options[0] if options else {}  # original four-field records
    except (InvalidToken, ValueError):
        raise HTTPException(503, "个人密钥无法解密，请联系管理员或重新保存。") from None


def decrypt(row: UserIntegration) -> str:
    return unpack(row)[0]


def active_model(db, user_id):
    preference = db.get(UserIntegration, (user_id, PREFERENCE))
    if preference:
        return decrypt(preference)
    # Before multiple providers existed, saving DeepSeek implicitly selected it.
    return "deepseek" if db.get(UserIntegration, (user_id, "deepseek")) else "server"


def select_model(db, user_id, service):
    row = db.get(UserIntegration, (user_id, PREFERENCE)) or UserIntegration(user_id=user_id, service=PREFERENCE)
    row.ciphertext = encrypt(row, service)
    db.add(row)


def personal_endpoint(service, base_url, settings):
    if service == "custom":
        if not base_url or base_url not in allowed_endpoints(settings):
            raise HTTPException(422, "请选择管理员已允许的自定义 API 地址。")
        return base_url
    if base_url:
        raise HTTPException(422, "官方密钥只能用于对应的官方服务。")
    return OFFICIAL[service]


def model_settings(db: Session, user_id: str, settings: Settings | None = None) -> Settings:
    settings = settings or get_settings()
    service = active_model(db, user_id)
    if service == "server":
        return settings
    row = db.get(UserIntegration, (user_id, service))
    if not row or service not in PROVIDERS:
        raise HTTPException(409, "请重新选择个人模型。")
    secret, options = unpack(row)
    root = personal_endpoint(service, options.get("base_url"), settings)
    updates = {"llm_provider": service, f"{service}_api_key": secret}
    if options.get("model"):
        updates[f"{service}_model"] = options["model"]
    if service in {"custom", "deepseek"}:
        updates[f"{service}_base_url"] = root
    return settings.model_copy(update=updates)


def github_token(db: Session, user_id: str) -> str | None:
    row = db.get(UserIntegration, (user_id, "github"))
    return decrypt(row) if row else None
