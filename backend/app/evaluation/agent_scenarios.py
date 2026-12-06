"""Declarative scenario data is shared by the generator, human reviewers and runner."""
from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import delete

from app.evaluation.agent_config import ConfigModel, load_evaluation_config
from app.evaluation.fixtures import seed_case
from app.models import Mastery, Memory, ReviewTask
from app.retrieval.reindex import reindex_resource


class Material(ConfigModel):
    id: str
    source_type: Literal['markdown', 'pdf', 'web', 'github'] = 'markdown'
    concept: str
    text: str
    facts: list[str] = Field(min_length=1)
    distractors: list[str] = Field(default_factory=list)


class MasteryData(ConfigModel):
    mastery_score: float = Field(default=0, ge=0, le=1)
    confidence: float = Field(default=.2, ge=0, le=1)
    correct_count: int = Field(default=0, ge=0)
    incorrect_count: int = Field(default=0, ge=0)
    misconceptions: list[str] = Field(default_factory=list)


class ReviewData(ConfigModel):
    due_in_days: float = 0
    priority: float = Field(default=.8, ge=0, le=1)
    reason: str


class Profile(ConfigModel):
    mastery: MasteryData | None = None
    memory: str | None = None
    reviews: list[ReviewData] = Field(default_factory=list)


class Scenario(ConfigModel):
    material: str
    profile: str | None = None
    searchable: bool = True
    # 不设置时保留资料摘要；空字符串用于“概念存在但没有可用正文”的负例。
    concept_description: str | None = Field(default=None, max_length=2000)


class ScenarioCatalog(ConfigModel):
    materials: dict[str, Material]
    profiles: dict[str, Profile]
    fixtures: dict[str, Scenario]

    @model_validator(mode='after')
    def validate_references(self):
        for name, scenario in self.fixtures.items():
            if scenario.material not in self.materials or (scenario.profile and scenario.profile not in self.profiles):
                raise ValueError(f'{name}: unknown material or profile')
        return self

    def has_missing_data(self, name):
        fixture = self.fixtures[name]
        return not fixture.searchable or fixture.profile is None


def load_scenarios(config=None):
    config = config or load_evaluation_config()
    return ScenarioCatalog.model_validate_json(config.relative_path(config.fixtures_file).read_text(encoding='utf-8'))


async def seed_scenario(db, name, catalog, embedder=None):
    scenario = catalog.fixtures[name]
    own = await seed_case(db, catalog.materials[scenario.material].model_dump())
    # 只在测试命名空间里保存材料代号，旧审核题运行时才能绑定到真实资源 UUID。
    own.material_id = catalog.materials[scenario.material].id
    if scenario.concept_description is not None:
        own.concept.description = scenario.concept_description
    for model in (Mastery, Memory, ReviewTask):
        db.execute(delete(model).where(model.user_id == own.user.id))
    if scenario.profile is not None:
        profile = catalog.profiles[scenario.profile]
        if profile.mastery is not None:
            db.add(Mastery(user_id=own.user.id, concept_id=own.concept.id, **profile.mastery.model_dump()))
        if profile.memory is not None:
            db.add(Memory(user_id=own.user.id, concept_id=own.concept.id, scope_type='concept', summary=profile.memory, evidence={}))
        for review in profile.reviews:
            db.add(ReviewTask(user_id=own.user.id, concept_id=own.concept.id,
                              due_at=datetime.utcnow() + timedelta(days=review.due_in_days),
                              priority=review.priority, reason=review.reason))
    if not scenario.searchable:
        for unit in own.units:
            unit.embedding = None
    elif embedder is not None:
        await reindex_resource(db, own.resource, embedder)
    db.commit()
    return own
