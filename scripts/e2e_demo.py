"""Run a Core MVP round trip against a running LearnFlow API."""

import json
import os
import uuid

import httpx


base_url = os.getenv("LEARNFLOW_URL", "http://127.0.0.1:8010/api/v1")
with httpx.Client(base_url=base_url, timeout=120) as client:
    auth = client.post("/auth/register", json={
        "email": f"smoke-{uuid.uuid4().hex}@example.com",
        "password": "learnflow-smoke-password",
        "display_name": "Smoke Learner",
    }).raise_for_status().json()
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    session = client.post("/learning/sessions", json={
        "user_id": auth["user_id"],
        "title": "RAG 学习记录",
        "source_type": "markdown",
        "content": "# RAG\n今天学习了 Retriever 和 Reranker。Retriever 召回候选文档，Reranker 对候选结果重新排序。",
    }, headers=headers).raise_for_status().json()
    quiz = client.post("/quiz/generate", json={
        "user_id": session["user_id"], "session_id": session["id"], "question_count": 3,
    }, headers=headers).raise_for_status().json()
    answers = [{
        "question_id": question["id"],
        "answer": "Retriever 负责高召回地获取候选文档，Reranker 再做更精细的相关性排序，两者兼顾效率和质量。",
    } for question in quiz["questions"]]
    result = client.post(f"/quiz/{quiz['id']}/submit", json={
        "user_id": session["user_id"], "answers": answers,
    }, headers=headers).raise_for_status().json()
    mastery = client.get("/mastery", params={"user_id": session["user_id"]}, headers=headers).raise_for_status().json()
    review = client.get("/review/today", params={"user_id": session["user_id"]}, headers=headers).raise_for_status().json()

print(json.dumps({"session": session, "quiz": quiz, "result": result, "mastery": mastery, "review": review}, ensure_ascii=False, indent=2))
