"""A bounded live integration probe, separate from human-reviewed regression datasets."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from langgraph.checkpoint.memory import InMemorySaver
from app.agents.runner import run_agent
from app.config.settings import Settings
from app.evaluation.agent import RequestBudget
from app.evaluation.agent_dataset import save_json
from app.evaluation.agent_deepeval import measure
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.deepeval_judge import LearnFlowJudge
from app.evaluation.fixtures import ROOT, isolated_db
from app.llm.provider import DeepSeekProvider


async def main():
    settings = Settings(app_env='test', agent_enabled=True, workflow_checkpointer='memory', agent_max_llm_requests=4)
    agent = RequestBudget(DeepSeekProvider(settings), 4)
    judge = LearnFlowJudge(settings, max_requests=10)
    with isolated_db() as db:
        own, _ = await seed_agent(db)
        case = {'case_id': 'live-integration-probe', 'order_sensitive': False,
                'user_input': '只查询我的掌握度记录。告诉我已记录的掌握分数和答错次数，不需要查记忆、材料或复习任务。',
                'argument_criteria': 'Call get_mastery with default limit or a reasonable limit; do not invent a concept ID.',
                'expected_tools': [{'name': 'get_mastery', 'arguments': {}}],
                'expected_outcome': 'Report the stored mastery score 0.25 (25%) and incorrect_count 2 with a valid mastery evidence citation.',
                'expect_insufficient_evidence': False}
        async with asyncio.timeout(180):
            result = await run_agent(db, own.user.id, case['user_input'], [own.resource.id], agent, settings,
                                     checkpointer=InMemorySaver())
            evaluation = await measure(case, result, judge, .8)
        report = {'purpose': 'Live integration probe only; authored smoke case, not a human-reviewed regression result',
                  'model': settings.deepseek_model, 'agent_requests': agent.calls, 'judge_requests': judge.calls,
                  'evaluation': evaluation, 'trace': result['state']}
        output = ROOT / 'reports/evaluation/agent_deepeval_smoke.json'
        save_json(output, report)
        print(json.dumps({k: v for k, v in report.items() if k != 'trace'}, ensure_ascii=False, indent=2))
        return 0 if evaluation['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
