"""Chat resource selection must only list the authenticated learner's material."""
import asyncio
from datetime import datetime

from fastapi import FastAPI
import httpx

from app.api.router import router
from app.db.session import get_db
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.fixtures import isolated_db
from app.models import Resource
from app.security.auth import create_access_token


def test_resource_listing_is_owned_filterable_and_paginated():
    async def scenario():
        app = FastAPI()
        app.include_router(router, prefix='/api/v1')
        with isolated_db() as db:
            learner, other = await seed_agent(db)
            learner.user.email = 'chat-owner@example.test'
            other.user.email = 'chat-other@example.test'
            learner.resource.created_at = datetime(2026, 1, 1)
            recent = Resource(user_id=learner.user.id, source_type='markdown', title='Recent learning note',
                              content_hash='recent', created_at=datetime(2026, 1, 2))
            pending = Resource(user_id=learner.user.id, source_type='pdf', title='Pending private material',
                               content_hash='pending', ingestion_status='processing', created_at=datetime(2026, 1, 3))
            db.add_all([recent, pending]); db.commit()
            async def test_db():
                yield db
            app.dependency_overrides[get_db] = test_db
            token, _ = create_access_token(learner.user)
            other_token, _ = create_access_token(other.user)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                assert (await client.get('/api/v1/resources')).status_code == 401
                headers = {'Authorization': 'Bearer ' + token}
                response = await client.get('/api/v1/resources?completed_only=true', headers=headers)
                assert response.status_code == 200, response.text
                assert [r['id'] for r in response.json()] == [recent.id, learner.resource.id]
                scoped = await client.get('/api/v1/resources?user_id=' + other.user.id, headers=headers)
                assert {r['id'] for r in scoped.json()} == {recent.id, learner.resource.id, pending.id}
                page = await client.get('/api/v1/resources?completed_only=true&limit=1&offset=1', headers=headers)
                assert [r['id'] for r in page.json()] == [learner.resource.id]
                foreign = await client.get('/api/v1/resources', headers={'Authorization': 'Bearer ' + other_token})
                assert [r['id'] for r in foreign.json()] == [other.resource.id]
                for query in ('limit=0', 'limit=101', 'offset=-1'):
                    assert (await client.get('/api/v1/resources?' + query, headers=headers)).status_code == 422
    asyncio.run(scenario())
