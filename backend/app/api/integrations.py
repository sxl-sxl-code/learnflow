from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents.zotero import items
from app.config.settings import get_settings
from app.db.session import get_db
from app.models import User, UserIntegration
from app.security.auth import get_current_user
from app.llm.endpoints import Provider, PROVIDERS, allowed_endpoints, model_list_request
from app.services import literature_sources
from app.services.integrations import (
    active_model, cipher, decrypt, encrypt, personal_endpoint, select_model, unpack,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])
Service = Provider | Literal["github", "zotero", "openalex", "semantic", "pubmed", "serper", "wos", "wanfang"]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: SecretStr = SecretStr("")
    model: str | None = Field(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_./:+@-]{0,159}$")
    base_url: str | None = Field(None, max_length=500)
    library_id: str | None = Field(None, pattern=r"^[1-9][0-9]{0,15}$")

    def validated_secret(self, service: Service, row: UserIntegration | None = None) -> str:
        if service in PROVIDERS:
            personal_endpoint(service, self.base_url, get_settings())
        elif self.model or self.base_url:
            raise HTTPException(422, "该服务不支持模型配置。")
        if (service == "zotero") != bool(self.library_id):
            raise HTTPException(422, "仅 Zotero 需要填写数字用户 ID。")
        value = self.secret.get_secret_value().strip()
        if not value and service in PROVIDERS and row:
            secret, options = unpack(row)
            if self.base_url != options.get("base_url"):
                raise HTTPException(422, "更换接口地址时请重新输入该地址的密钥。")
            return secret
        if not (1 <= len(value) <= 1024 and value.isascii() and value.isprintable() and " " not in value):
            raise HTTPException(422, "请检查密钥长度，去除空格、换行和非英文字符。")
        return value


@router.get("")
async def status(request: Request, response: Response, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    settings = get_settings()
    saved = {row.service: row for row in db.scalars(
        select(UserIntegration).where(UserIntegration.user_id == user.id)
    )}
    manager = getattr(request.app.state, "mcp_manager", None)
    zotero_default = any(
        s.owner_user_id == user.id and s.enabled and s.namespace == "zotero"
        for s in getattr(manager, "servers", {}).values()
    )
    try:
        cipher()
        storage_ready = True
    except HTTPException:
        storage_ready = False
    profiles = {}
    for service in PROVIDERS:
        options = {}
        if storage_ready and service in saved:
            try:
                options = unpack(saved[service])[1]
            except HTTPException:
                # Keep settings accessible so a key can be replaced after rotation.
                pass
        profiles[service] = {
            "model": options.get("model") or getattr(settings, f"{service}_model"),
            "base_url": options.get("base_url"),
        }
    try:
        active = active_model(db, user.id)
    except HTTPException:
        active = None
    return {
        "active": active,
        "profiles": profiles,
        "custom_urls": allowed_endpoints(settings),
        "server_provider": settings.llm_provider if settings.llm_configured else None,
        "storage_ready": storage_ready,
        "agent_enabled": settings.agent_enabled,
        "harness": settings.agent_runtime_backend == "harness",
        "model": settings.llm_model,
        "services": {
            **{name: {"saved": name in saved, "default": settings.llm_configured and settings.llm_provider == name}
               for name in PROVIDERS},
            **{name: {"saved": name in saved, "default": name == "openalex" and bool(settings.openalex_api_key)}
               for name in literature_sources.KEYED},
            "github": {"saved": "github" in saved, "default": bool(settings.github_token)},
            "zotero": {"saved": "zotero" in saved, "default": zotero_default,
                       "library_id": saved["zotero"].library_id if "zotero" in saved else None},
        },
    }


@router.post("/default/{service}")
async def change_default(service: Provider | Literal["server"], db: Session = Depends(get_db),
                         user: User = Depends(get_current_user)):
    if service != "server":
        row = db.get(UserIntegration, (user.id, service))
        if not row:
            raise HTTPException(422, "请先保存该服务的密钥。")
        personal_endpoint(service, unpack(row)[1].get("base_url"), get_settings())
    select_model(db, user.id, service)
    db.commit()
    return {"active": service}


@router.post("/{service}")
async def save(service: Service, payload: Credentials, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    existing = db.get(UserIntegration, (user.id, service))
    if not payload.secret.get_secret_value().strip() and not payload.model:
        raise HTTPException(422, "请输入密钥或需要更新的模型 ID。")
    secret = payload.validated_secret(service, existing)
    options = {}
    if service in PROVIDERS:
        if service == "custom" and not payload.model:
            raise HTTPException(422, "请填写自定义模型 ID。")
        options = {"model": payload.model, "base_url": payload.base_url}
        # Saving another provider must preserve an explicit selection, even "server".
        if not existing and not db.scalar(select(UserIntegration.service).where(
            UserIntegration.user_id == user.id, UserIntegration.service.in_(PROVIDERS)
        ).limit(1)):
            select_model(db, user.id, service)
    row = existing or UserIntegration(user_id=user.id, service=service)
    row.library_id = payload.library_id
    row.ciphertext = encrypt(row, secret, **options)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "配置已发生变更，请刷新页面重试。") from None
    return {"saved": True, "library_id": row.library_id}


@router.post("/{service}/remove")
async def remove(service: Service, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.get(UserIntegration, (user.id, service))
    if row:
        if service in PROVIDERS and active_model(db, user.id) == service:
            select_model(db, user.id, "server")
        db.delete(row)
        db.commit()
    return {"saved": False, "library_id": None}


@router.post("/{service}/test")
async def test_connection(service: Service, payload: Credentials | None = None,
                          db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.get(UserIntegration, (user.id, service))
    if payload is not None:
        secret, library_id = payload.validated_secret(service, row), payload.library_id
        base_url = payload.base_url
    else:
        if not row:
            raise HTTPException(422, "请先输入个人密钥。")
        secret, options = unpack(row)
        library_id, base_url = row.library_id, options.get("base_url")
    models = []
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            if service in literature_sources.KEYED:
                await literature_sources.test_key(client, service, secret)
            elif service == "zotero":
                await items(client, library_id, secret, limit=1)
            else:
                if service == "github":
                    url, headers = "https://api.github.com/user", {"Authorization": f"Bearer {secret}"}
                else:
                    root = personal_endpoint(service, base_url, get_settings())
                    url, headers = model_list_request(service, root, secret)
                result = await client.get(url, headers=headers)
                result.raise_for_status()
                data = result.json()
                if not isinstance(data, dict) or ("login" if service == "github" else "data") not in data:
                    raise ValueError
                if service in PROVIDERS:
                    if not isinstance(data["data"], list):
                        raise ValueError
                    models = [item["id"] for item in data["data"][:300] if isinstance(item, dict)
                              and isinstance(item.get("id"), str) and len(item["id"]) <= 160 and secret not in item["id"]]
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (400, 401, 403, 404):
            raise HTTPException(422, "验证失败，请检查密钥、访问权限和用户 ID。") from None
        if code == 429:
            raise HTTPException(429, "服务请求过于频繁，请稍后重试。") from None
        raise HTTPException(502, "外部服务暂时不可用。") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "无法连接外部服务，请稍后重试。") from None
    return {"ok": True, "models": models}
