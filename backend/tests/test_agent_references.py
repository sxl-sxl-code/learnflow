import asyncio
import json

import pytest
from pydantic import ValidationError

from app.agents.runner import run_agent
from app.agents.tools import Dispatcher, ToolContext, ToolError
from app.config.settings import Settings
from app.evaluation.agent_config import load_evaluation_config
from app.evaluation.agent_dataset import AgentCase, case_hash, render
from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
from app.evaluation.agent_references import normalize_generated_references
from app.evaluation.agent_scenarios import load_scenarios, seed_scenario
from app.evaluation.fixtures import isolated_db, stable_id
from langgraph.checkpoint.memory import InMemorySaver


def test_missing_material_fixture_clears_all_content_routes_without_changing_existing_scenarios():
    from app.evaluation.agent_scenarios import Scenario
    from app.evaluation.fixtures import hashing_retrieval
    config = load_evaluation_config()
    catalog = load_scenarios(config).model_copy(deep=True)
    material = catalog.fixtures['standard'].material
    catalog.fixtures['no_material_evidence'] = Scenario(
        material=material, profile=None, searchable=False, concept_description='')
    async def scenario():
        with isolated_db() as db, hashing_retrieval():
            own = await seed_scenario(db, 'no_material_evidence', catalog)
            dispatcher = Dispatcher(db, ToolContext(own.user.id, (own.resource.id,)))
            for name, args in [
                ('search_knowledge', {'resource_id':own.resource.id, 'query':'资料正文'}),
                ('get_mastery', {'concept_id':own.concept.id}),
                ('get_memory', {'concept_id':own.concept.id}),
                ('get_review_tasks', {'concept_id':own.concept.id}),
            ]:
                assert await dispatcher.execute(name, dispatcher.validate(name, json.dumps(args))) == []
            card = await dispatcher.execute('get_concept', dispatcher.validate('get_concept', json.dumps({'concept_id':own.concept.id})))
            assert card[0]['name'] and card[0]['description'] == ''
        with isolated_db() as db:
            own = await seed_scenario(db, 'standard', catalog)
            assert own.concept.description == catalog.materials[material].text[:160]
    asyncio.run(scenario())


def sample(resource='$resource'):
    return dict(case_id='id-reference', category='single_tool', fixture='standard', user_input='查询资料',
                expected_tools=[{'name':'search_knowledge','arguments':{'resource_id':resource}}],
                expected_outcome='返回相关片段', argument_criteria=f'使用资源 {resource}')


def test_material_alias_is_normalized_for_new_generation_and_bound_for_old_reviewed_cases():
    config = load_evaluation_config()
    catalog = load_scenarios(config)
    alias = catalog.materials[catalog.fixtures['standard'].material].id
    original = sample(alias)
    normalized = normalize_generated_references(original, catalog)
    assert normalized['expected_tools'][0]['arguments']['resource_id'] == '$resource'
    assert '$resource' in normalized['argument_criteria']
    assert original['expected_tools'][0]['arguments']['resource_id'] == alias
    case = AgentCase.model_validate(original, context={'config':config,'catalog':catalog})
    digest = case_hash(case)
    async def scenario():
        with isolated_db() as db:
            own = await seed_scenario(db, 'standard', catalog)
            bound = render(case.model_dump(), own)
            assert bound['expected_tools'][0]['arguments']['resource_id'] == own.resource.id
            assert own.resource.id in bound['argument_criteria']
            assert case_hash(case) == digest
    asyncio.run(scenario())


def test_wrong_placeholder_unknown_alias_and_crossed_uuid_are_rejected():
    config = load_evaluation_config()
    catalog = load_scenarios(config)
    material = catalog.materials[catalog.fixtures['standard'].material]
    for wrong in ['$concept', 'unknown-material', stable_id(material.id + 'concept')]:
        with pytest.raises(ValidationError):
            AgentCase.model_validate(sample(wrong), context={'config':config,'catalog':catalog})


def test_runtime_supplies_owned_concept_bindings_and_rejects_resource_as_concept():
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            dispatcher = Dispatcher(db, ToolContext(own.user.id, (own.resource.id,)))
            with pytest.raises(ToolError) as error:
                dispatcher.validate('get_concept', json.dumps({'concept_id':own.resource.id}))
            assert error.value.error_type == 'invalid_arguments'
            captured = []
            class Provider(ScriptedToolProvider):
                async def complete_tools(self, messages, *args, **kwargs):
                    captured.append(messages[0]['content'])
                    return await super().complete_tools(messages, *args, **kwargs)
            await run_agent(db, own.user.id, '查询资料', [own.resource.id], Provider(),
                Settings(_env_file=None, deepseek_api_key='', agent_enabled=True, agent_log_path=None),
                checkpointer=InMemorySaver())
            assert own.resource.id in captured[0] and own.concept.id in captured[0]
            assert other.resource.id not in captured[0] and other.concept.id not in captured[0]
    asyncio.run(scenario())
