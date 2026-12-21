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
from app.services.integrations import DEEPSEEK_URL, cipher, decrypt, encrypt

router = APIRouter(prefix="/integrations", tags=["integrations"])
Service = Literal["deepseek", "github", "zotero"]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: SecretStr
    library_id: str | None = Field(None, pattern=r"^[1-9][0-9]{0,15}$")

    def validated_secret(self, service: Service) -> str:
        if (service == "zotero") != bool(self.library_id):
            raise HTTPException(422, "仅 Zotero 需要填写数字用户 ID。")
        value = self.secret.get_secret_value().strip()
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
    return {
        "storage_ready": storage_ready,
        "agent_enabled": settings.agent_enabled,
        "harness": settings.agent_runtime_backend == "harness",
        "model": settings.deepseek_model,
        "services": {
            "deepseek": {"saved": "deepseek" in saved, "default": settings.llm_configured},
            "github": {"saved": "github" in saved, "default": bool(settings.github_token)},
            "zotero": {"saved": "zotero" in saved, "default": zotero_default,
                       "library_id": saved["zotero"].library_id if "zotero" in saved else None},
        },
    }


@router.post("/{service}")
async def save(service: Service, payload: Credentials, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    secret = payload.validated_secret(service)
    row = db.get(UserIntegration, (user.id, service)) or UserIntegration(user_id=user.id, service=service)
    row.library_id = payload.library_id
    row.ciphertext = encrypt(row, secret)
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
        db.delete(row)
        db.commit()
    return {"saved": False, "library_id": None}


@router.post("/{service}/test")
async def test_connection(service: Service, payload: Credentials | None = None,
                          db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if payload is not None:
        secret, library_id = payload.validated_secret(service), payload.library_id
    else:
        row = db.get(UserIntegration, (user.id, service))
        if not row:
            raise HTTPException(422, "请先输入个人密钥。")
        secret, library_id = decrypt(row), row.library_id
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            if service == "zotero":
                await items(client, library_id, secret, limit=1)
            else:
                url = DEEPSEEK_URL + "/models" if service == "deepseek" else "https://api.github.com/user"
                result = await client.get(url, headers={"Authorization": f"Bearer {secret}"})
                result.raise_for_status()
                data = result.json()
                if not isinstance(data, dict) or ("data" if service == "deepseek" else "login") not in data:
                    raise ValueError
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (400, 401, 403, 404):
            raise HTTPException(422, "验证失败，请检查密钥、访问权限和用户 ID。") from None
        if code == 429:
            raise HTTPException(429, "服务请求过于频繁，请稍后重试。") from None
        raise HTTPException(502, "外部服务暂时不可用。") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "无法连接外部服务，请稍后重试。") from None
    return {"ok": True}
