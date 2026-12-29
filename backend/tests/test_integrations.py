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


def test_multimodel_credentials_selection_and_custom_endpoint_isolation(config, monkeypatch):
    roots = ["https://first.example/v1", "https://second.example/v1"]
    monkeypatch.setattr(config, "llm_custom_base_urls", roots)

    async def scenario():
        async with setup() as (db, client, headers):
            client.headers.update(headers[0])

            async def post(path, **fields):
                response = await client.post("/integrations/" + path, json=fields)
                assert "private-secret" not in response.text
                return response

            assert (await post("openai", secret="private-secret", base_url=roots[0])).status_code == 422
            assert (await post("openai", secret="private-secret", model="first")).is_success
            assert (await post("openai", model="second")).is_success
            assert (await post("anthropic", secret="claude-key", model="claude-test")).is_success
            assert (await post("gemini", secret="google-key")).is_success
            cfg = integrations.model_settings(db, "one")
            assert (cfg.llm_api_key, cfg.llm_model, cfg.llm_base_url) == (
                "private-secret", "second", "https://api.openai.com/v1")
            assert integrations.model_settings(db, "two") is config
            assert (await post("default/anthropic")).is_success
            cfg = integrations.model_settings(db, "one")
            assert cfg.llm_model == "claude-test" and cfg.llm_api_key == "claude-key"
            assert cfg.llm_base_url == "https://api.anthropic.com/v1"
            assert (await post("custom", secret="private-secret", model="other",
                               base_url=roots[0] + "/bad")).status_code == 422
            assert (await post("custom", secret="private-secret", model="other", base_url=roots[0])).is_success
            assert (await post("custom", model="same", base_url=roots[1])).status_code == 422
            assert (await post("default/custom")).is_success
            assert integrations.model_settings(db, "one").llm_base_url == roots[0]
            status = await client.get("/integrations")
            assert status.json()["active"] == "custom"
            assert status.json()["profiles"]["openai"]["model"] == "second"
            assert all(key not in status.text for key in ("private-secret", "claude-key", "google-key"))
            monkeypatch.setattr(config, "llm_custom_base_urls", [])
            with pytest.raises(HTTPException):
                integrations.model_settings(db, "one")
            assert (await post("custom/remove")).is_success
            assert integrations.model_settings(db, "one") is config
            client.headers.update(headers[1])
            assert (await post("default/openai")).status_code == 422
            assert (await post("openai/test")).status_code == 422
    asyncio.run(scenario())


@pytest.mark.parametrize("service", ["deepseek", "openai", "anthropic", "gemini", "custom"])
def test_model_routes_json_and_tools(config, service):
    import json
    from app.llm.provider import ChatProvider
    from app.llm.endpoints import OFFICIAL
    root = OFFICIAL.get(service, "https://custom.example/v1")
    cfg = config.model_copy(update={
        "llm_provider": service, f"{service}_api_key": "key", f"{service}_model": "example",
        "deepseek_base_url": OFFICIAL["deepseek"], "custom_base_url": root,
    })
    provider = ChatProvider(cfg)
    tool = {"id": "t1", "type": "function", "function": {"name": "test", "arguments": "{}"}}
    if service == "gemini":
        tool["extra_content"] = {"google": {"thought_signature": "signature"}}

    async def send(request, **kwargs):
        assert str(request.url) == root + "/chat/completions"
        assert request.headers["Authorization"] == "Bearer key"
        payload = json.loads(request.content)
        assert payload["model"] == "example"
        assert ("thinking" in payload) == (service == "deepseek")
        assert ("max_completion_tokens" in payload) == (service == "openai")
        if service in {"custom", "anthropic"} or (service == "gemini" and "tools" in payload):
            assert "response_format" not in payload
        choice = {"message": {"content": '{"answer":"ok"}'}, "finish_reason": "stop"}
        if "tools" in payload:
            choice = {"message": {"tool_calls": [tool]}, "finish_reason": "tool_calls"}
        return httpx.Response(200, request=request, json={"choices": [choice]})

    async def scenario():
        with patch.object(httpx.AsyncClient, "send", side_effect=send):
            assert await provider.complete_json("output", "test") == {"answer": "ok"}
            result = await provider.complete_tools([{"role": "user", "content": "test"}],
                                                   [{"type": "function"}], max_tokens=100)
            assert result["message"]["tool_calls"] == [tool]
    asyncio.run(scenario())


def test_saved_claude_key_lists_models_using_native_auth_and_no_echo():
    async def scenario():
        async with setup() as (db, client, headers):
            client.headers.update(headers[0])
            secret = "test-private-key"
            assert (await client.post("/integrations/anthropic", json={"secret": secret})).is_success

            async def models(url, **kwargs):
                request = httpx.Request("GET", url, **kwargs)
                assert str(request.url) == "https://api.anthropic.com/v1/models"
                assert request.headers["x-api-key"] == secret
                assert "authorization" not in request.headers
                return httpx.Response(200, request=request, json={"data": [{"id": "claude-test"}, {"id": secret}]})

            with patch.object(httpx.AsyncClient, "get", side_effect=models):
                result = await client.post("/integrations/anthropic/test")
                assert result.json() == {"ok": True, "models": ["claude-test"]}
    asyncio.run(scenario())


def test_literature_keys_default_and_search_isolation(monkeypatch):
    from app.services import scholar, literature_sources
    from app.api.research import WorkRef
    from app.retrieval.embedding import HashingEmbeddingProvider
    monkeypatch.setattr("app.api.research.get_embedding_provider", HashingEmbeddingProvider)
    scholar._cache.clear()
    calls = []

    async def scenario():
        async with setup() as (db, client, headers):
            send = httpx.AsyncClient.send

            async def fake(self, request, **kwargs):
                if request.url.host == "test":
                    return await send(self, request, **kwargs)
                calls.append(request)
                if request.url.host == "api.openalex.org":
                    data = {"results": [{"id": "https://openalex.org/W91", "title": "Study"}], "meta": {"count": 1}}
                elif request.url.host == "api.semanticscholar.org":
                    data = {"data": [{"paperId": "a" * 40, "title": "Study", "abstract": "Text"}], "total": 1}
                elif request.url.host == "google.serper.dev":
                    assert request.headers["x-api-key"] == "serper-personal"
                    data = {"organic": [{"title": "Google result", "link": "https://example.org/gs", "snippet": "Summary"}]}
                elif request.url.host == "api.clarivate.com":
                    assert request.headers["X-ApiKey"] == "wos-personal"
                    data = {"hits": [{"title": "WOS result", "uid": "WOS:1234"}], "metadata": {"total": 1}}
                elif request.url.host == "api.wfdata.com":
                    assert request.headers["X-Ca-AppKey"] == "wanfang-personal"
                    data = {"documents": [{"resourceType": "Periodical", "Periodical": {
                        "Title": {"listValue": {"values": [{"stringValue": "万方检索"}]}}, "Id": "example"}}]}
                elif request.url.host == "www.ncpssd.cn":
                    data = {"data": {"rows": [{"id": "1", "title": "人文"}], "total": 1}}
                elif request.url.host == "www.yiigle.com":
                    data = {"data": {"result": {"infos": [{"artTitle": "医学", "artId": 123}], "searchTotal": 1}}}
                elif request.url.host == "raw.githubusercontent.com":
                    data = ({"shards": [{"file": "shards/example.json"}]} if request.url.path.endswith("manifest.json")
                            else {"papers": [{"title": "Evidence", "url": "https://example.org/hub", "year": 2026}]})
                elif request.url.host == "api2.openreview.net":
                    data = {"notes": [{"id": "new", "content": {"venue": {"value": "ICLR 2026 Poster"},
                                                                "title": {"value": "Evidence poster"}}}]}
                elif request.url.host == "api.datacite.org":
                    data = {"data": [{"id": "10.5281/example", "attributes": {"titles": [{"title": "Data"}]}}],
                            "meta": {"total": 1}}
                elif request.url.host == "eutils.ncbi.nlm.nih.gov":
                    if request.url.path.endswith("efetch.fcgi"):
                        return httpx.Response(200, request=request, text=(
                            "<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID><Article>"
                            "<ArticleTitle>Study</ArticleTitle><Abstract><AbstractText>Summary</AbstractText></Abstract>"
                            "</Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"))
                    data = {"esearchresult": {"count": "1", "idlist": ["123"]}}
                else:
                    raise AssertionError(request.url.host)
                return httpx.Response(200, request=request, json=data)

            monkeypatch.setattr(httpx.AsyncClient, "send", fake)
            client.headers.update(headers[0])
            for name in literature_sources.KEYED:
                path = "/integrations/" + name
                secret = name + "-personal"
                saved = await client.post(path, json={"secret": secret})
                assert saved.status_code == 200 and secret not in saved.text
                assert secret not in db.get(UserIntegration, ("one", name)).ciphertext
                assert (await client.post(path + "/test")).status_code == 200
            assert (await client.post("/research/search-settings", json={"provider": "pubmed"})).status_code == 200
            await client.post("/research/preferences", json={"action": "follow", "value": "AI"})
            assert (await client.get("/research/search-settings")).json()["provider"] == "pubmed"
            monkeypatch.setattr(literature_sources.catalog, "_hub_expiry", 0)
            monkeypatch.setattr(literature_sources.catalog, "_hub_index", [])
            paid = {}
            for source in ("semantic", "pubmed", "datacite", "openalex", *literature_sources.catalog.SEARCH):
                params = {"provider": source, "q": "evidence"}
                if source == "openalex":
                    params.update(fields="17|22", page=2)
                response = await client.get("/research/search", params=params)
                assert response.status_code == 200, response.text
                assert "-personal" not in response.text
                work = response.json()["items"][0]
                WorkRef(work_id=work["id"])
                if source in literature_sources.catalog.SEARCH:
                    assert work["provider"] == source and work["landing"].startswith("https://")
                    assert (await client.post("/research/search-settings", json={"provider": source})).status_code == 200
                    if source == "paperhub":
                        assert len(response.json()["items"]) == 2
                    if source in literature_sources.catalog.PAID:
                        paid[source] = work["id"]
                    saved = await client.post("/research/library", json={"work_id": work["id"]})
                    assert saved.status_code == 200, saved.text
                else:
                    assert (await scholar.get_paper(work["id"]))["title"] == work["title"]
                if source == "openalex":
                    assert "primary_topic.field.id:17|22" in calls[-1].url.params["filter"]
                    assert calls[-1].headers["authorization"] == "Bearer openalex-personal"
                if source == "semantic":
                    assert calls[-1].headers["x-api-key"] == "semantic-personal"
                if source == "pubmed":
                    assert b"api_key=pubmed-personal" in calls[-1].content
                if source == "datacite":
                    assert "-personal" not in str(calls[-1].headers)
            for query in ("fields=99", "fields=17%7Cbad", "provider=crossref&fields=17", "provider=unknown"):
                assert (await client.get("/research/search?q=ai&" + query)).status_code == 422
            client.headers.update(headers[1])
            assert (await client.get("/research/search-settings")).json()["provider"] is None
            assert not (await client.get("/integrations")).json()["services"]["semantic"]["saved"]
            for source, work_id in paid.items():
                assert (await client.get("/research/search", params={"provider": source, "q": "evidence"})).status_code == 422
                assert (await client.post("/research/library", json={"work_id": work_id})).status_code == 404
            await client.get("/research/search?provider=semantic&q=other")
            assert "x-api-key" not in calls[-1].headers
            assert not literature_sources.credentials.get()
    try:
        asyncio.run(scenario())
    finally:
        scholar._cache.clear()
