"""RAG 参数集中在 JSON；此处只定义结构和约束，模型地址与 Key 仍读取项目 Settings。"""
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from app.evaluation.agent_config import ConfigModel, DatasetPaths, MetricConfig, ROOT

DEFAULT_RAG_CONFIG = ROOT / 'configs/evaluation/rag.json'
RAG_METRICS = {'faithfulness', 'answer_relevancy', 'contextual_relevancy', 'contextual_precision', 'contextual_recall'}


class RagBudgets(ConfigModel):
    """正式评测的调用/时间上限；请求次数是模型调用次数，不是题目数。"""
    answer_requests: int = Field(default=10, ge=1)
    judge_requests: int = Field(default=60, ge=1)
    seconds: float = Field(default=600, gt=0)


class QuestionCategory(ConfigModel):
    """题型规则；新增普通题型主要改 rag_categories.json，无需改生成循环。"""
    label: str
    instruction: str
    enabled: bool = True
    weight: float = Field(default=1, gt=0)
    expect_no_answer: bool = False
    require_canonical_query: bool = False


class QuestionCatalog(ConfigModel):
    categories: dict[str, QuestionCategory] = Field(min_length=1)

    @model_validator(mode='after')
    def has_enabled_category(self):
        if not any(c.enabled for c in self.categories.values()):
            raise ValueError('At least one RAG question category must be enabled')
        return self


class GenerationConfig(ConfigModel):
    """出题用的 Prompt、题型目录及轻量采样参数，与全文自动标注参数分开。"""
    prompt_file: str = 'prompts/rag_generate.txt'
    categories_file: str = 'rag_categories.json'
    position_bins: int = Field(default=3, ge=1, le=10)
    seed: int = 42
    min_chunk_chars: int = Field(default=40, ge=1)
    max_requests: int = Field(default=2, ge=1, le=3)


class AnnotationConfig(ConfigModel):
    """标注扫描全文时的窗口/批量大小及预算；重叠必须小于窗口以保证向前移动。"""
    prompt_file: str = 'prompts/rag_label.txt'
    batch_size: int = Field(default=16, ge=1, le=64)
    window_chars: int = Field(default=4000, ge=100)
    overlap_chars: int = Field(default=200, ge=0)
    max_batch_chars: int = Field(default=20000, ge=100)
    # null 表示不设整轮上限，遍历完待处理题目再结束；仍可填写数字限制开销。
    max_requests: int | None = Field(default=None, ge=1)
    seconds: float | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def valid_windows(self):
        if self.overlap_chars >= self.window_chars or self.window_chars > self.max_batch_chars:
            raise ValueError('Annotation windows must fit the batch and overlap must be smaller than the window')
        return self


class RagConfig(ConfigModel):
    datasets: DatasetPaths
    report_dir: str
    chunk_export: str
    top_k: Literal[5] = 5
    # 检索取前 10 条算覆盖率；回答仍使用 top_k=5，方便与旧回答质量比较。
    retrieval_top_k: int = Field(default=10, ge=10, le=50)
    max_chunk_chars: int = Field(default=2400, ge=100)
    max_generation_chunks: int = Field(default=8, ge=1, le=30)
    per_resource: int = Field(default=6, ge=1, le=10)
    budgets: RagBudgets
    metrics: dict[str, MetricConfig]
    answer_prompt_file: str
    annotation: AnnotationConfig = Field(default_factory=AnnotationConfig)
    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    review_bundle: str = 'data/evaluation/rag_review.html'

    @model_validator(mode='after')
    def valid_config(self):
        if self.metrics.keys() - RAG_METRICS:
            raise ValueError('Unknown RAG metric adapter')
        if self.project_path(self.datasets.pending).resolve() == self.project_path(self.datasets.approved).resolve():
            raise ValueError('RAG pending and approved files must differ')
        return self

    def project_path(self, value):
        path = Path(value)
        return path if path.is_absolute() else ROOT / path


def load_rag_config(path=None):
    """加载并校验配置，把 Prompt/题型目录路径相对于配置文件解析。"""
    path = Path(path or DEFAULT_RAG_CONFIG).resolve()
    data = json.loads(path.read_text(encoding='utf-8'))
    config = RagConfig.model_validate(data)
    # 数据集/报告通过 project_path 相对项目根目录解析；以下文件相对配置目录解析。
    for owner, field in ((config, 'answer_prompt_file'), (config.annotation, 'prompt_file'),
                         (config.generation, 'prompt_file'), (config.generation, 'categories_file')):
        prompt = Path(getattr(owner, field))
        setattr(owner, field, str(prompt if prompt.is_absolute() else path.parent / prompt))
    return config


def load_question_categories(config):
    return QuestionCatalog.model_validate_json(Path(config.generation.categories_file).read_text(encoding='utf-8')).categories
