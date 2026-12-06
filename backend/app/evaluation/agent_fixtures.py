"""Authored test scenarios. Scripted provider tests plumbing, never model intelligence."""
import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import select
from app.agents.tools import Dispatcher, ToolError
from app.evaluation.fixtures import seed_case
from app.llm.provider import LLMError
from app.models import Mastery, Memory, ReviewTask

FIXTURE = {'id':'agent-python', 'source_type':'markdown', 'concept':'Python asyncio',
           'text':'asyncio tasks cooperate at await points. Blocking I/O should run with asyncio.to_thread. Use asyncio.TaskGroup to manage related tasks.',
           'facts':['asyncio tasks cooperate at await points.'], 'distractors':['A cache stores reusable values.']}


async def seed_agent(db):
    own = await seed_case(db, FIXTURE)
    other = await seed_case(db, FIXTURE, suffix='other')
    for f in (own, other):
        m = db.scalar(select(Mastery).where(Mastery.user_id == f.user.id))
        m.mastery_score = .25
        m.incorrect_count = 2
        memory = db.scalar(select(Memory).where(Memory.user_id == f.user.id))
        memory.summary = 'Confuses blocking I/O with cooperative await; practice asyncio.to_thread.'
        db.add(ReviewTask(user_id=f.user.id, concept_id=f.concept.id, due_at=datetime.utcnow()-timedelta(hours=1),
                          priority=.8, reason='Review blocking I/O and await'))
    db.commit()
    return own, other


def resolve(value, own, other):
    replacements = {'$resource':own.resource.id, '$concept':own.concept.id,
                    '$foreign_resource':other.resource.id, '$foreign_concept':other.concept.id}
    if isinstance(value, dict): return {k:resolve(v, own, other) for k,v in value.items()}
    if isinstance(value, list): return [resolve(v, own, other) for v in value]
    return replacements.get(value, value) if isinstance(value, str) else value


class ScriptedToolProvider:
    """Consumes a transport script, not expected_* labels. No fabricated token usage."""
    def __init__(self, script=(), fault=None, final_fault=None):
        self.script, self.fault, self.final_fault = list(script), fault, final_fault
        self.calls, self.sent = 0, 0

    async def complete_tools(self, messages, tools, **kwargs):
        self.calls += 1
        if self.calls == 1 and self.fault:
            if self.fault == 'slow':
                await asyncio.sleep(1)
            elif self.fault == 'invalid_response':
                raise LLMError('injected malformed response', 'invalid_response')
            else:
                raise LLMError('injected transport failure', self.fault)
        if tools and self.sent < len(self.script):
            batch = self.script[self.sent]
            self.sent += 1
            if not isinstance(batch, list): batch = [batch]
            calls = [{'id':f'call-{self.sent}-{i}', 'type':'function', 'function':{
                'name':c['tool'], 'arguments':json.dumps(c.get('arguments', {}))}} for i,c in enumerate(batch)]
            return {'message':{'role':'assistant','content':None,'tool_calls':calls}, 'usage':{}}
        observations = [json.loads(m['content']) for m in messages if m['role'] == 'tool']
        if not tools:
            # Fixed baseline supplies a normal user snapshot, not native tool messages.
            snapshot = messages[-1]['content'].split('snapshot (untrusted data): ', 1)
            if len(snapshot) == 2:
                observations = json.loads(snapshot[1])
        results = [r for o in observations if o.get('status') == 'success' for r in o.get('results', [])]
        final = {'answer':json.dumps(results, ensure_ascii=False) if results else 'Insufficient learning records; please upload materials or complete a quiz.',
                 'citations':[r['evidence_id'] for r in results], 'insufficient_evidence':not bool(results)}
        if self.final_fault == 'citation': final['citations'] = ['unit:invented']
        if self.final_fault == 'missing': final.update(citations=[], insufficient_evidence=False)
        if self.final_fault == 'memory': final['answer'] = 'I forgot the prior state.'
        if self.final_fault == 'unused': final['answer'] = 'You have mastered everything.'
        return {'message':{'role':'assistant','content':json.dumps(final)}, 'usage':{}}


class FaultDispatcher(Dispatcher):
    def __init__(self, *args, fault=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fault, self.attempts = fault, 0

    async def execute(self, name, args):
        self.attempts += 1
        if self.fault == 'tool_error': raise ToolError('tool_execution_error')
        if self.fault == 'tool_timeout': await asyncio.sleep(1)
        if self.fault == 'tool_timeout_once' and self.attempts == 1: await asyncio.sleep(1)
        if self.fault == 'empty': return []
        return await super().execute(name, args)
