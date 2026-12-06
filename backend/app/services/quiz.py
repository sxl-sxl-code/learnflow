from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm.provider import DeepSeekProvider, LLMError
from app.models import (
    Concept, ConceptRelation, ContentUnit, LearningSession, Mastery, Memory, Quiz, QuizAttempt,
    QuizQuestion, Resource, ResourceConcept, ReviewTask,
)
from app.schemas.api import QuizSubmit
from app.retrieval.retriever import citation_for, retrieve_resource_units


QUESTION_TYPES = ("recall", "understanding", "application", "contrast", "reasoning")


def _tokens(text: str) -> set[str]:
    latin = re.findall(r"[a-zA-Z][a-zA-Z0-9+#.-]{1,}", text.casefold())
    chinese = re.findall(r"[\u4e00-\u9fff]{2,6}", text)
    return set(latin + chinese)


def _fallback_question(concept: Concept, qtype: str, context: str) -> dict:
    prompts = {
        "recall": f"请用自己的话定义「{concept.name}」，并说明它解决什么问题。",
        "understanding": f"请解释「{concept.name}」的核心原理，并给出一个关键细节。",
        "application": f"请举例说明你会在什么场景应用「{concept.name}」，以及如何应用。",
        "contrast": f"「{concept.name}」容易与什么相关概念混淆？请说明区别。",
        "reasoning": f"如果「{concept.name}」没有达到预期效果，你会如何分析原因？",
    }
    context_excerpt = context[:600]
    key_points = sorted(_tokens(concept.name + " " + concept.description + " " + context_excerpt))[:8]
    return {
        "question_type": qtype,
        "prompt": prompts[qtype],
        "reference_answer": concept.description or context_excerpt or concept.name,
        "explanation": f"参考答案概括了「{concept.name}」在本次学习材料中的定义与关键作用。",
        "key_points": key_points or [concept.name.casefold()],
        "difficulty": {"recall": 0.3, "understanding": 0.5, "application": 0.7, "contrast": 0.7, "reasoning": 0.8}[qtype],
    }


async def _llm_question(provider: DeepSeekProvider, concept: Concept, qtype: str, context: str) -> dict | None:
    if not provider.enabled:
        return None
    try:
        data = await provider.complete_json(
            "你是自适应学习出题器。题目必须基于材料、可评估、避免泄漏答案。输出 json。",
            f'''概念：{concept.name}\n题型：{qtype}\n材料：{context[:3000]}\n输出格式：
{{"question_type":"{qtype}","prompt":"...","reference_answer":"...","explanation":"说明答案如何由材料得出","key_points":["..."],"difficulty":0.5}}''',
        )
        if data.get("prompt") and data.get("reference_answer") and data.get("key_points"):
            return data
    except LLMError:
        return None
    return None


async def generate_quiz_legacy(
    db: Session, user_id: str, session_id: str, count: int, provider: DeepSeekProvider, request_id: str | None = None
) -> tuple[Quiz, list[QuizQuestion]]:
    learning_session = db.get(LearningSession, session_id)
    if learning_session is None or learning_session.user_id != user_id:
        raise LookupError("learning session not found")
    resource = db.get(Resource, learning_session.resource_id)
    if resource is None or resource.user_id != user_id:
        raise LookupError("learning session not found")
    from app.services.planning import select_resource_concepts
    concepts = select_resource_concepts(db, user_id, learning_session.resource_id)
    if not concepts:
        raise ValueError("session has no concepts")
    fallback_context = "\n".join(db.scalars(
        select(ContentUnit.text).where(ContentUnit.resource_id == learning_session.resource_id)
    ))
    quiz = Quiz(user_id=user_id, session_id=session_id, generation_request_id=request_id)
    db.add(quiz)
    db.flush()
    questions: list[QuizQuestion] = []
    for index in range(count):
        concept = concepts[index % len(concepts)]
        qtype = QUESTION_TYPES[index % len(QUESTION_TYPES)]
        hits = await retrieve_resource_units(
            db, learning_session.resource_id, f"{concept.name} {concept.description}",
            top_k=4, concept_id=concept.id, user_id=user_id,
        )
        sources = [citation_for(hit) for hit in hits]
        if hits:
            context = "\n\n".join(
                f"[来源：{hit.resource.title}；页码：{hit.unit.unit_metadata.get('page', '未知')}；"
                f"章节：{hit.unit.unit_metadata.get('section') or ' > '.join(hit.unit.hierarchy) or '未标注'}；"
                f"仓库：{hit.unit.unit_metadata.get('repo', '无')}；"
                f"路径：{hit.unit.unit_metadata.get('path', '无')}；"
                f"符号：{hit.unit.unit_metadata.get('symbol', '无')}]\n{hit.unit.text}"
                for hit in hits
            )
        else:
            context = fallback_context
        generated = await _llm_question(provider, concept, qtype, context)
        item = generated or _fallback_question(concept, qtype, context)
        question = QuizQuestion(
            quiz_id=quiz.id,
            concept_id=concept.id,
            question_type=str(item.get("question_type", qtype)),
            prompt=str(item["prompt"]),
            reference_answer=str(item["reference_answer"]),
            explanation=str(item.get("explanation") or f"该答案依据本次学习材料中「{concept.name}」的相关内容。"),
            grounding_sources=sources,
            key_points=[str(point) for point in item["key_points"]][:12],
            difficulty=min(1.0, max(0.0, float(item.get("difficulty", 0.5)))),
        )
        db.add(question)
        questions.append(question)
    learning_session.status = "quiz_generated"
    db.commit()
    for question in questions:
        db.refresh(question)
    return quiz, questions


async def generate_quiz(db, user_id, session_id, count, provider, request_id=None):
    from app.workflows.runner import run_quiz_workflow
    return await run_quiz_workflow(db, user_id, session_id, count, provider, request_id=request_id)


def _fallback_evaluate(question: QuizQuestion, answer: str) -> dict:
    answer_tokens = _tokens(answer)
    points = [str(p) for p in question.key_points]
    covered = [p for p in points if p.casefold() in answer.casefold() or bool(_tokens(p) & answer_tokens)]
    missing = [p for p in points if p not in covered]
    coverage = len(covered) / max(1, len(points))
    substance = min(1.0, len(answer.strip()) / 100)
    correctness = round(min(1.0, coverage * 0.75 + substance * 0.25), 4)
    completeness = round(min(1.0, coverage * 0.85 + substance * 0.15), 4)
    reasoning = round(min(1.0, substance * (0.7 if question.question_type == "recall" else 1.0)), 4)
    return {
        "correctness": correctness,
        "completeness": completeness,
        "reasoning_quality": reasoning,
        "covered_points": covered,
        "missing_points": missing,
        "misconceptions": [] if correctness >= 0.5 else [f"对关键点掌握不足：{', '.join(missing[:3])}"],
        "recommended_mastery_delta": round((correctness - 0.5) * 0.3, 4),
    }


async def _evaluate(provider: DeepSeekProvider, question: QuizQuestion, answer: str) -> dict:
    if provider.enabled:
        try:
            data = await provider.complete_json(
                "你是严格但建设性的学习回答评估器。所有分数为0到1。只依据参考答案和关键点。输出 json。",
                f'''题目：{question.prompt}\n参考答案：{question.reference_answer}\n关键点：{question.key_points}\n用户回答：{answer}\n输出格式：
{{"correctness":0.0,"completeness":0.0,"reasoning_quality":0.0,"covered_points":[],"missing_points":[],"misconceptions":[],"recommended_mastery_delta":0.0}}''',
            )
            required = {"correctness", "completeness", "reasoning_quality", "covered_points", "missing_points", "misconceptions"}
            if required.issubset(data):
                for key in ("correctness", "completeness", "reasoning_quality"):
                    data[key] = min(1.0, max(0.0, float(data[key])))
                return data
        except (LLMError, TypeError, ValueError):
            pass
    return _fallback_evaluate(question, answer)


def _level(score: float) -> int:
    return min(5, max(0, int(math.floor(score * 5.999))))


def _upsert_review(db: Session, user_id: str, concept: Concept, mastery: Mastery, quiz_score: float) -> ReviewTask:
    interval = 1 if mastery.mastery_score < 0.4 else 3 if mastery.mastery_score < 0.7 else 7
    due_at = datetime.utcnow() + timedelta(days=interval)
    priority = round(concept.importance * (1 - mastery.mastery_score) * max(0.2, 1 - quiz_score), 4)
    task = db.scalar(select(ReviewTask).where(
        ReviewTask.user_id == user_id, ReviewTask.concept_id == concept.id, ReviewTask.status == "pending"
    ))
    if task is None:
        task = ReviewTask(user_id=user_id, concept_id=concept.id, due_at=due_at, priority=priority, reason="基于掌握度与本次回答安排复习")
        db.add(task)
    else:
        task.due_at = due_at
        task.priority = priority
        task.reason = "基于最新掌握度与回答重新安排复习"
    return task


def _upsert_prerequisite_reviews(
    db: Session, user_id: str, target: Concept, quiz_score: float,
) -> list[str]:
    from app.services.relations import reliable_prerequisite_sources
    sources = reliable_prerequisite_sources(db, user_id, {target.id})
    ids = {relation.source_concept_id for relation, _ in sources}
    prerequisites = {c.id: c for c in db.scalars(select(Concept).where(Concept.id.in_(ids), Concept.user_id == user_id))}
    mastery_rows = {m.concept_id: m for m in db.scalars(select(Mastery).where(Mastery.user_id == user_id, Mastery.concept_id.in_(ids)))}
    rows = [(relation, prerequisites[relation.source_concept_id], mastery_rows.get(relation.source_concept_id), score)
            for relation, score in sources if relation.source_concept_id in prerequisites]
    scheduled: list[str] = []
    for relation, prerequisite, mastery, relation_score in rows:
        score = mastery.mastery_score if mastery else 0.1
        if score >= 0.5:
            continue
        priority = round(max(0.55, relation_score * (1 - score) * max(0.5, 1 - quiz_score)), 4)
        task = db.scalar(select(ReviewTask).where(
            ReviewTask.user_id == user_id,
            ReviewTask.concept_id == prerequisite.id,
            ReviewTask.status == "pending",
        ))
        reason = f"「{prerequisite.name}」是「{target.name}」的薄弱前置知识，建议先复习"
        if task is None:
            db.add(ReviewTask(
                user_id=user_id, concept_id=prerequisite.id,
                due_at=datetime.utcnow() + timedelta(days=1),
                priority=priority, reason=reason,
            ))
        else:
            task.priority = max(task.priority, priority)
            task.due_at = datetime.utcnow() + timedelta(days=1)
            task.reason = reason
        scheduled.append(prerequisite.id)
    return scheduled


async def submit_quiz(
    db: Session, quiz: Quiz, payload: QuizSubmit, provider: DeepSeekProvider
) -> tuple[list[dict], int]:
    if quiz.user_id != payload.user_id:
        raise LookupError("quiz not found")
    if quiz.status != "open":
        raise ValueError("quiz has already been submitted")
    questions = {q.id: q for q in db.scalars(select(QuizQuestion).where(QuizQuestion.quiz_id == quiz.id))}
    answer_ids = [a.question_id for a in payload.answers]
    if len(answer_ids) != len(set(answer_ids)) or set(answer_ids) != set(questions):
        raise ValueError("answers must contain every quiz question exactly once")
    results: list[dict] = []
    touched: set[str] = set()
    now = datetime.utcnow()
    for answer_input in payload.answers:
        question = questions[answer_input.question_id]
        data = await _evaluate(provider, question, answer_input.answer)
        score = 0.5 * data["correctness"] + 0.3 * data["completeness"] + 0.2 * data["reasoning_quality"]
        mastery = db.scalar(select(Mastery).where(
            Mastery.user_id == payload.user_id, Mastery.concept_id == question.concept_id
        ))
        if mastery is None:
            mastery = Mastery(user_id=payload.user_id, concept_id=question.concept_id)
            db.add(mastery)
            db.flush()
        old = mastery.mastery_score
        mastery.mastery_score = round(old * 0.7 + score * 0.3, 4)
        mastery.level = _level(mastery.mastery_score)
        mastery.confidence = round(min(1.0, mastery.confidence + 0.15), 4)
        mastery.last_reviewed_at = now
        if score >= 0.6:
            mastery.correct_count += 1
        else:
            mastery.incorrect_count += 1
        mastery.misconceptions = list(dict.fromkeys((mastery.misconceptions or []) + data["misconceptions"]))[-20:]
        attempt = QuizAttempt(
            quiz_id=quiz.id, question_id=question.id, user_id=payload.user_id, answer=answer_input.answer,
            correctness=data["correctness"], completeness=data["completeness"], reasoning_quality=data["reasoning_quality"],
            covered_points=data["covered_points"], missing_points=data["missing_points"],
            misconceptions=data["misconceptions"], recommended_mastery_delta=float(data.get("recommended_mastery_delta", 0)),
        )
        db.add(attempt)
        db.flush()
        memory = db.scalar(select(Memory).where(
            Memory.user_id == payload.user_id, Memory.concept_id == question.concept_id, Memory.scope_type == "concept"
        ))
        concept = db.get(Concept, question.concept_id)
        if concept is None or concept.user_id != payload.user_id:
            raise LookupError("quiz concept not found")
        if memory:
            memory.summary = f"「{concept.name}」当前掌握度 {mastery.mastery_score:.2f}；最近回答得分 {score:.2f}。"
            evidence = dict(memory.evidence or {})
            evidence["quiz_attempt_ids"] = (evidence.get("quiz_attempt_ids", []) + [attempt.id])[-20:]
            evidence["last_missing_points"] = data["missing_points"]
            memory.evidence = evidence
        _upsert_review(db, payload.user_id, concept, mastery, score)
        touched.add(question.concept_id)
        touched.update(_upsert_prerequisite_reviews(db, payload.user_id, concept, score))
        results.append({
            "question_id": question.id,
            "reference_answer": question.reference_answer,
            "explanation": question.explanation,
            "sources": question.grounding_sources,
            **data,
            "score": score,
            "old_mastery": old,
            "new_mastery": mastery.mastery_score,
        })
    quiz.status = "completed"
    learning_session = db.get(LearningSession, quiz.session_id)
    learning_session.status = "completed"
    db.commit()
    return results, len(touched)
