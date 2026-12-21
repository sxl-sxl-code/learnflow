import asyncio
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException

from app.agents.api import router as agent_router
from app.api.errors import install_exception_handlers
from app.api.router import router
from app.config.settings import get_settings
from app.db.session import get_db
from app.evaluation.agent_fixtures import ScriptedToolProvider
from app.evaluation.fixtures import isolated_db
from app.models import User, UserIntegration
from app.security.auth import create_access_token
from app.services import integrations
from app.services.github_ingestion import create_or_get_github_resource, process_github_resource_async


@pytest.fixture(autouse=True)
def config(monkeypatch):
    settings = get_settings()
    for name, value in dict(integration_encryption_key=Fernet.generate_key().decode(), agent_enabled=True,
                            agent_runtime_backend="harness", mcp_enabled=False, agent_log_path=None,
                            workflow_checkpointer="memory", deepseek_api_key="server-key",
                            deepseek_base_url="https://proxy.invalid", github_token=None).items():
        monkeypatch.setattr(settings, name, value)
    return settings


@asynccontextmanager
async def setup():
    app = FastAPI()
    app.include_router(router)
    app.include_router(agent_router)
    install_exception_handlers(app)
    with isolated_db() as db:
        async def database():
            yield db

        app.dependency_overrides[get_db] = database
        users = [User(id=name, email=name + "@example.test") for name in ("one", "two")]
        db.add_all(users)
        db.commit()
        headers = [{"Authorization": "Bearer " + create_access_token(user)[0]} for user in users]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield db, client, headers


def test_crud_owner_encryption_and_no_echo(config):
    async def scenario():
        async with setup() as (db, client, headers):
            path = "/integrations/deepseek"
            secret = "private-key-one"
            assert (await client.get("/integrations")).status_code == 401
            assert (await client.post(path, json={"secret": secret})).status_code == 401
            client.headers.update(headers[0])
            for bad in [{"secret": secret, "user_id": "two"}, {"secret": secret + "\nxyz"},
                        {"secret": {"secret": secret}}, {"secret": secret, "library_id": "12"}]:
                result = await client.post(path, json=bad)
                assert result.status_code == 422 and secret not in result.text
            result = await client.post(path, json={"secret": secret})
            assert result.status_code == 200 and secret not in result.text
            row = db.get(UserIntegration, ("one", "deepseek"))
            assert secret not in row.ciphertext
            other = UserIntegration(user_id="two", service="deepseek", ciphertext=row.ciphertext)
            with pytest.raises(HTTPException):
                integrations.decrypt(other)
            status = await client.get("/integrations")
            assert status.json()["services"]["deepseek"] == {"saved": True, "default": True}
            assert secret not in status.text and "server-key" not in status.text
            personal = integrations.model_settings(db, "one")
            assert personal.deepseek_api_key == secret and personal.deepseek_base_url == integrations.DEEPSEEK_URL
            assert integrations.model_settings(db, "two") is config and config.deepseek_api_key == "server-key"
            client.headers.update(headers[1])
            assert not (await client.get("/integrations")).json()["services"]["deepseek"]["saved"]
            assert (await client.post(path + "/test")).status_code == 422
            await client.post(path + "/remove")
            assert integrations.model_settings(db, "one").deepseek_api_key == secret
            client.headers.update(headers[0])
            await client.post(path, json={"secret": "replacement"})
            assert integrations.model_settings(db, "one").deepseek_api_key == "replacement"
            await client.post(path + "/remove")
            assert integrations.model_settings(db, "one") is config
    asyncio.run(scenario())


def test_check_before_saving_and_zotero_chat():
    async def scenario():
        async with setup() as (db, client, headers):
            client.headers.update(headers[0])

            async def external(url, **kwargs):
                request = httpx.Request("GET", url, **kwargs)
                if request.url.host == "api.zotero.org":
                    assert request.url.path == "/users/123/items/top"
                    assert request.headers["Zotero-API-Key"] == "personal-zotero"
                    return httpx.Response(200, request=request, json=[
                        {"key": "ABCD1234", "data": {"title": "Citation", "abstractNote": "My abstract",
                                                     "extra": "ignored-private-field"}}
                    ])
                assert request.headers["authorization"] == "Bearer invalid-key"
                return httpx.Response(401, request=request, text="invalid-key")

            with patch.object(httpx.AsyncClient, "get", side_effect=external):
                for name in ("github", "deepseek"):
                    result = await client.post(f"/integrations/{name}/test", json={"secret": "invalid-key"})
                    assert result.status_code == 422 and "invalid-key" not in result.text
                path = "/integrations/zotero"
                payload = {"secret": "personal-zotero", "library_id": "123"}
                for invalid in ("../me", "0", "", "123/"):
                    result = await client.post(path, json={**payload, "library_id": invalid})
                    assert result.status_code == 422 and payload["secret"] not in result.text
                assert (await client.post(path + "/test", json=payload)).is_success
                assert not db.get(UserIntegration, ("one", "zotero"))
                assert (await client.post(path, json=payload)).is_success
                assert (await client.post(path + "/test")).is_success
                scripted = ScriptedToolProvider([{"tool": "zotero__zotero_search_items",
                                                   "arguments": {"query": "Citation"}}])
                with patch("app.agents.api.DeepSeekProvider", return_value=scripted):
                    result = await client.post("/agent/runs", json={"task": "Search Zotero"})
                assert result.json()["final"]["citations"][0].startswith("mcp:zotero:")
                assert "My abstract" in result.text
                assert "personal-zotero" not in result.text and "ignored-private-field" not in result.text
    asyncio.run(scenario())


def test_github_worker_resolves_owner_key_after_queueing():
    async def scenario():
        async with setup() as (db, client, headers):
            resource, _ = create_or_get_github_resource(db, "https://github.com/org/repo", "one", "User")
            for index in range(2):
                result = await client.post("/integrations/github", headers=headers[index],
                                           json={"secret": f"personal-{index}"})
                assert result.is_success
            used = []

            async def snapshot(self, ref, mode):
                used.append(self.token)
                raise ValueError("fixture")

            with patch("app.services.github_ingestion.SessionLocal", return_value=db), \
                    patch("app.ingestion.github.GitHubClient.fetch_snapshot", snapshot):
                await process_github_resource_async(resource.id)
            assert used == ["personal-0"]
    asyncio.run(scenario())


def test_storage_key_is_persistent_in_dev_and_required_in_production(config, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "integration_encryption_key", "")
    token = integrations.cipher().encrypt(b"fixture")
    assert integrations.cipher().decrypt(token) == b"fixture"
    assert (tmp_path / "data/integrations.key").stat().st_mode & 0o077 == 0
    monkeypatch.setattr(config, "app_env", "production")
    with pytest.raises(HTTPException):
        integrations.cipher()
