import hashlib
import json
import re
import uuid
from contextlib import contextmanager
from unittest.mock import patch
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.base import Base
from app.ingestion.base import ParsedUnit
from app.ingestion.github import GitHubAdapter, GitHubFile, GitHubSnapshot
from app.ingestion.pdf import PDFAdapter
from app.ingestion.text import MarkdownAdapter
from app.ingestion.web import WebAdapter
from app.llm.provider import LLMError, llm_observation
from app.models import Concept, ContentUnit, ContentUnitConcept, LearningSession, Mastery, Memory, Resource, ResourceConcept, User
from app.retrieval.embedding import HashingEmbeddingProvider
from app.workflows.state import PROMPT_VERSION

ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def hashing_retrieval():
    """Existing ablations use fixed hashing fixtures, independent of deployment config."""
    with patch('app.retrieval.retriever.get_embedding_provider', return_value=HashingEmbeddingProvider()):
        yield


def stable_id(value):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "learnflow-evaluation-v1:" + value))


def isolated_db(path=None):
    engine = create_engine(f"sqlite+pysqlite:///{path}" if path else "sqlite+pysqlite:///:memory:")
    @event.listens_for(engine, "connect")
    def enforce_fks(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    return Session(engine, expire_on_commit=False)


class SnapshotClient:
    def __init__(self, snapshot): self.snapshot = snapshot
    async def fetch_snapshot(self, ref, mode):
        from app.ingestion.github import should_include_path
        return replace(self.snapshot, files=[f for f in self.snapshot.files if should_include_path(f.path, mode)])


def snapshot(files, commit="initial", mode="deep_dive"):
    values = [GitHubFile(path, hashlib.sha1(text.encode()).hexdigest(), len(text.encode()), text.encode())
              for path, text in sorted(files.items())]
    return GitHubSnapshot("fixture", "learning", "Fixture Learning", "Authored offline repository", "https://github.com/fixture/learning",
                          "main", "main", hashlib.sha1(commit.encode()).hexdigest(), sum(v.size for v in values), values)


async def parsed_case(case):
    text = case["text"]
    distractors = case.get("distractors", [])
    kind = case["source_type"]
    if kind == "markdown":
        return await MarkdownAdapter().parse(f"# {case['concept']}\n{text}\n\n" + "\n".join(f"# Other {i}\n{d}" for i, d in enumerate(distractors)))
    if kind == "pdf":
        import pymupdf
        doc = pymupdf.open()
        for block in [text, *distractors]:
            page = doc.new_page()
            page.insert_textbox((50, 50, 550, 750), block, fontsize=11)
        raw = doc.tobytes()
        doc.close()
        return await PDFAdapter().parse(raw)
    if kind == "web":
        from html import escape
        html = "<html><title>Authored offline tutorial</title><body><article>" + "".join(
            f"<h2>Section {i}</h2><p>{escape(block)}</p>" for i, block in enumerate([text, *distractors])) + "</article></body></html>"
        return await WebAdapter().parse(html)
    files = {"README.md": f"# {case['concept']}\n{text}", "src/helpers.py": 'def identity(value):\n    """Return the supplied value unchanged."""\n    return value\n'}
    files.update({f"docs/other{i}.md": f"# Other {i}\n{d}" for i, d in enumerate(distractors)})
    return (await GitHubAdapter(SnapshotClient(snapshot(files)), "deep_dive").load_document("https://github.com/fixture/learning")).units


async def seed_case(db, case=None, suffix=""):
    case = case or {"id": "default", "source_type": "markdown", "concept": "Cache", "text": "A cache stores reusable values. Eviction removes stored values when capacity is reached.",
                    "facts": ["A cache stores reusable values."], "distractors": ["A queue processes pending work in insertion order."]}
    prefix = case["id"] + suffix
    user = User(id=stable_id(prefix + "user"), display_name="Evaluation learner")
    db.add(user); db.flush()
    resource = Resource(id=stable_id(prefix + "resource"), user_id=user.id, source_type=case["source_type"], title=case["concept"],
                        content_hash=hashlib.sha256(case["text"].encode()).hexdigest())
    db.add(resource); db.flush()
    concept = Concept(id=stable_id(prefix + "concept"), user_id=user.id, name=case["concept"], normalized_name=case["concept"].casefold(),
                      description=case["text"][:160], importance=0.9)
    db.add(concept); db.flush()
    db.add(ResourceConcept(resource_id=resource.id, concept_id=concept.id))
    parsed = await parsed_case(case)
    vectors = await HashingEmbeddingProvider().embed([u.text for u in parsed])
    units, gold_ids = [], []
    for i, (parsed, vector) in enumerate(zip(parsed, vectors)):
        unit = ContentUnit(id=stable_id(prefix + f"unit{i}"), resource_id=resource.id, text=parsed.text, embedding=vector,
                           unit_metadata=parsed.metadata, hierarchy=parsed.hierarchy, unit_type=parsed.unit_type)
        db.add(unit); db.flush()
        if any(fact.casefold() in " ".join(unit.text.casefold().split()) for fact in case["facts"]):
            gold_ids.append(unit.id)
            db.add(ContentUnitConcept(content_unit_id=unit.id, concept_id=concept.id))
        units.append(unit)
    if not gold_ids:
        raise ValueError("independent gold facts missing from parsed fixture: " + case["id"])
    session = LearningSession(id=stable_id(prefix + "session"), user_id=user.id, resource_id=resource.id, input_text=case["text"])
    db.add(session)
    db.add(Mastery(user_id=user.id, concept_id=concept.id))
    db.add(Memory(user_id=user.id, concept_id=concept.id, scope_type="concept", summary="Authored evaluation profile", evidence={}))
    db.commit()
    return SimpleNamespace(user=user, resource=resource, concept=concept, session=session, units=units, gold_ids=gold_ids)


class OfflineProvider:
    """Deterministic prompt-only plumbing fixture. Never consumes dataset gold labels."""
    enabled = True
    def __init__(self, fault=None):
        self.calls, self.fault = 0, fault

    async def complete_json(self, system, prompt):
        self.calls += 1
        observation = llm_observation.get()
        if observation is not None:
            # Synthetic accounting, clearly separated from provider-measured live usage.
            observation.update(input_tokens=len(prompt.encode()) // 4, output_tokens=100)
        if self.calls == 1:
            if self.fault in {"timeout", "rate_limit", "http_5xx", "invalid_json"}:
                raise LLMError("injected failure", self.fault)
            if self.fault == "schema": return {"prompt": 42}
        qtype = re.search(r"题型：([^\n]+)", prompt).group(1)
        matches = re.findall(r"CONTENT_UNIT ([^\n]+)\n([^\n]+)", prompt)
        if matches:
            unit_id, text = matches[0]
        else:
            unit_id, text = "", prompt.split("材料：", 1)[-1].split("输出格式：", 1)[0].strip()
            text = re.sub(r"\[来源：[^\]]+\]\s*", "", text).strip().splitlines()[0]
        text = text[:350] or "Insufficient material"
        item = dict(question_type=qtype, prompt="请依据材料说明这个知识点的含义。", reference_answer=text,
                    explanation="请对照所给学习材料中的原文。", key_points=[text[:60]], difficulty=0.5)
        if matches:
            item["grounding_source_ids"] = ["injected-invalid-id" if self.calls == 1 and self.fault == "citation" else unit_id]
        return item


class DisabledProvider:
    enabled = False
