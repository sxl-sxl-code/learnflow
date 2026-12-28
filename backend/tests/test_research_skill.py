import asyncio

import httpx
import pytest
from fastapi import HTTPException

from app.services.research_skill import skill_location


@pytest.mark.parametrize("url", [
    "https://github.com/team/project/blob/main/docs/SKILL.md",
    "https://github.com/team/project/tree/main/docs",
    "https://raw.githubusercontent.com/team/project/refs/heads/main/docs/SKILL.md",
])
def test_github_skill_links(url):
    assert skill_location(url) == ("https://api.github.com/repos/team/project/contents/docs/SKILL.md", {"ref": "main"})


@pytest.mark.parametrize("url", [
    "https://github.com.example.org/team/project",
    "https://github.com@localhost/team/project",
    "https://github.com/team/project/blob/main/README.md",
    "https://github.com/team/project/tree/main/%2e%2e",
])
def test_invalid_links(url):
    with pytest.raises(HTTPException):
        skill_location(url)


def test_install_run_uninstall(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.api import research
    from app.evaluation.fixtures import isolated_db
    from app.models import User, Resource, ContentUnit
    from app.services import research_skill, research_reading

    sha = "1" * 40
    calls = []

    async def send(client, request, **kwargs):
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer personal"
        path = request.url.path
        if path.endswith("/commits/main"):
            return httpx.Response(200, request=request, json={"sha": sha})
        if path.endswith("/git/trees/" + sha):
            return httpx.Response(200, request=request, json={"tree": [
                {"path": "docs/" + f, "mode": "100644"} for f in ("SKILL.md", "templates/style.md", "scripts/run.py")
            ]})
        assert request.url.params["ref"] == sha
        assert path.endswith(".md")
        return httpx.Response(200, request=request, text="模板" if "style" in path else "对比研究")

    async def complete(provider, prompt, body):
        data = json.loads(body)
        assert "personal" not in body
        if "files" in data:
            assert data["files"]["templates/style.md"] == "模板"
            assert data["scripts"] == ["scripts/run.py"]
            return {"name": "对比", "steps": ["提取方法", "总结差异"], "requires_execution": False}
        calls.append(data["current_step"])
        if data["final_step"]:
            assert data["previous"][0]["text"] == "提取方法"
        return {"paragraphs": [{"text": data["current_step"], "sources": [1]}]}

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(research_skill, "github_token", lambda db, uid: "personal")
    monkeypatch.setattr(research_skill.ChatProvider, "complete_json", complete)
    settings = SimpleNamespace(llm_configured=True, agent_enabled=True)
    monkeypatch.setattr(research_skill, "model_settings", lambda db, uid: settings)
    monkeypatch.setattr(research_reading, "model_settings", lambda db, uid: settings)
    monkeypatch.setattr(research_skill, "active_model", lambda db, uid: "server")
    async def scenario():
        with isolated_db() as db:
            a, b = User(), User()
            db.add_all([a, b])
            db.commit()
            link = research.SkillLink(url="https://github.com/team/project/tree/main/docs")
            with pytest.raises(HTTPException) as error:
                await research.install_skill(link, db, a)
            assert error.value.status_code == 409
            monkeypatch.setattr(research_skill, "active_model", lambda db, uid: "openai")
            installed = await research.install_skill(link, db, a)
            assert installed["revision"] == sha
            assert (await research.install_skill(link, db, a))["id"] == installed["id"]
            assert await research.list_skills(db, b) == []
            assert len(await research.list_skills(db, a)) == 1
            with pytest.raises(HTTPException):
                await research.uninstall_skill(installed["id"], db, b)
            row = Resource(user_id=a.id, source_type="paper", title="Test", content_hash="abc",
                           resource_metadata={"paper": {"abstract": "test"}})
            db.add(row)
            db.flush()
            db.add(ContentUnit(resource_id=row.id, text="test", unit_metadata={}))
            db.commit()
            for mode in ("ideas", "review"):
                task = research.ReadingTask(task=mode, ids=[row.id], skill_id=installed["id"])
                report = await research.reading(task, db, a)
                assert report["paragraphs"][0].text == "总结差异"
            assert calls == ["提取方法", "总结差异"] * 2
            await research.uninstall_skill(installed["id"], db, a)
            assert await research.list_skills(db, a) == []

    asyncio.run(scenario())
