"""Validated, file-based settings shared by generation, review, fixtures and execution."""
from pathlib import Path
import json

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from app.evaluation.agent_matching import ArgumentMatching

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = ROOT / 'configs/evaluation/agent.json'


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class DatasetPaths(ConfigModel):
    pending: str
    approved: str


class GenerationConfig(ConfigModel):
    per_category: int = Field(default=2, ge=1, le=20)
    retries: int = Field(default=3, ge=1, le=5)
    instructions_file: str


class Budgets(ConfigModel):
    agent_requests: int = Field(default=60, ge=1)
    judge_requests: int = Field(default=100, ge=1)
    seconds: float = Field(default=600, gt=0)


class MetricConfig(ConfigModel):
    enabled: bool = True
    threshold: float = Field(default=.8, ge=0, le=1)


class PromptConfig(ConfigModel):
    system_file: str | None = None
    suffix_file: str | None = None


class CategoryConfig(ConfigModel):
    label: str = ''
    description: str = ''
    family: str = Field(default='functional', min_length=1)
    min_tools: int = Field(default=1, ge=0, le=8)
    max_tools: int = Field(default=8, ge=0, le=8)
    min_distinct_tools: int = Field(default=0, ge=0, le=8)
    require_semantic_group: bool = False
    require_missing_data: bool = False
    paired_prompts: bool = False
    generation_hint: str = ''
    metrics: dict[str, MetricConfig] = Field(default_factory=dict)
    checks: dict[str, bool] = Field(default_factory=dict)

    @model_validator(mode='after')
    def valid_limits(self):
        if self.min_tools > self.max_tools or self.min_distinct_tools > self.max_tools:
            raise ValueError('Inconsistent category tool limits')
        return self


class CategoryCatalog(ConfigModel):
    categories: dict[str, CategoryConfig] = Field(min_length=1)


class EvaluationPolicy(ConfigModel):
    metrics: dict[str, MetricConfig]
    checks: dict[str, bool]


class IndexRequirement(ConfigModel):
    model: str = 'BAAI/bge-m3'
    dimensions: int = Field(default=1024, ge=1)


class EvaluationConfig(ConfigModel):
    datasets: DatasetPaths
    report_dir: str
    fixtures_file: str
    generation: GenerationConfig
    budgets: Budgets
    metrics: dict[str, MetricConfig]
    checks: dict[str, bool]
    prompts: dict[str, PromptConfig]
    categories: dict[str, CategoryConfig]
    categories_file: str | None = None
    index_preflight: IndexRequirement = Field(default_factory=IndexRequirement)
    argument_matching: ArgumentMatching = Field(default_factory=ArgumentMatching)
    # 不配置时使用项目统一规则；特殊实验可以指定另一份文本，无需改评分代码。
    judge_rubric_file: str | None = None
    _path: Path = PrivateAttr(default=DEFAULT_CONFIG)

    @model_validator(mode='after')
    def validate_config(self):
        if self.datasets.pending == self.datasets.approved:
            raise ValueError('pending and approved datasets must be different files')
        if 'baseline' not in self.prompts or not self.categories:
            raise ValueError('At least one category and a baseline prompt are required')
        if not any(m.enabled for m in self.metrics.values()):
            raise ValueError('At least one evaluation metric must be enabled')
        for name, category in self.categories.items():
            if category.metrics.keys() - self.metrics.keys() or category.checks.keys() - self.checks.keys():
                raise ValueError(f'{name}: category overrides an unknown metric or check')
            if not any(m.enabled for m in self.policy(name).metrics.values()):
                raise ValueError(f'{name}: at least one metric must be enabled')
        return self

    def policy(self, category: str | None = None) -> EvaluationPolicy:
        rule = self.categories[category] if category is not None else None
        metrics = {name: spec.model_copy() for name, spec in self.metrics.items()}
        checks = dict(self.checks)
        if rule is not None:
            for name, override in rule.metrics.items():
                metrics[name] = metrics[name].model_copy(update=override.model_dump(exclude_unset=True))
            checks.update(rule.checks)
        return EvaluationPolicy(metrics=metrics, checks=checks)

    def relative_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self._path.parent / path

    def project_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else ROOT / path

    def dataset_path(self, kind: str) -> Path:
        return self.project_path(getattr(self.datasets, kind))

    def load_judge_rubric(self) -> str:
        path = (self.relative_path(self.judge_rubric_file) if self.judge_rubric_file
                else ROOT / 'configs/evaluation/prompts/agent_judge.txt')
        rubric = path.read_text(encoding='utf-8').strip()
        if not rubric:
            raise ValueError('Agent judge rubric must not be empty')
        return rubric

    def load_prompts(self, base: str) -> dict[str, str]:
        return {name: ((self.relative_path(spec.system_file).read_text(encoding='utf-8') if spec.system_file else base)
                       + ('\n' + self.relative_path(spec.suffix_file).read_text(encoding='utf-8') if spec.suffix_file else ''))
                for name, spec in self.prompts.items()}

    def variants(self, category: str, prompts: dict, override=None) -> list[str]:
        names = override if override is not None else (list(prompts) if self.categories[category].paired_prompts else ['baseline'])
        if not names or len(set(names)) != len(names) or set(names) - prompts.keys():
            raise ValueError(f'Unknown or duplicate prompt variants: {names}')
        return names


def load_evaluation_config(path=None) -> EvaluationConfig:
    path = Path(path or DEFAULT_CONFIG).resolve()
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('categories_file'):
        if data.get('categories'):
            raise ValueError('Define categories in categories_file or inline, not both')
        category_path = Path(data['categories_file'])
        if not category_path.is_absolute():
            category_path = path.parent / category_path
        # Keep explicit override fields: defaults must not re-enable inherited disabled metrics.
        catalog = CategoryCatalog.model_validate_json(category_path.read_text(encoding='utf-8'))
        data['categories'] = catalog.model_dump(exclude_unset=True)['categories']
    config = EvaluationConfig.model_validate(data)
    config._path = path
    if config.dataset_path('pending').resolve() == config.dataset_path('approved').resolve():
        raise ValueError('pending and approved datasets must be different files')
    return config
