"""一次评分使用一份规则；ContextVar 避免 Agent 规则串到并发的 RAG 评分。"""
from contextlib import contextmanager
from contextvars import ContextVar


current_judge_rubric = ContextVar('current_judge_rubric', default='')


@contextmanager
def use_judge_rubric(text):
    token = current_judge_rubric.set(text)
    try:
        yield
    finally:
        current_judge_rubric.reset(token)
