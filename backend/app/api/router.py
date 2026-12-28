from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import redis
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, Request, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.integrations import router as integrations_router
from app.api.research import folders, router as research_router
from app.services.integrations import model_settings
from app.services.paper_attachment import attach
from app.services.concept_normalization import lock_owner
from app.config.settings import get_settings
from app.db.session import get_db
from app.llm.provider import DeepSeekProvider
from app.models import Concept, LearningSession, Mastery, Memory, Quiz, Resource, ReviewTask
from app.schemas.api import (
    AuthLogin, AuthRegister, AuthTokenView, AuthUserView, EvaluationView, HealthView, LearningSessionCreate, LearningSessionView, MasteryView,
    MemoryView, QuizGenerate, QuizResultView, QuizSubmit, QuizView, ResourceCreate,
    ConceptGraphView, ResourceLearningSessionCreate, ResourceView, RetrievalHitView, RetrievalSearch, ReviewView,
    URLResourceCreate,
)
from app.services.learning import create_learning_session, create_resource
from app.services.pdf_ingestion import (
    create_learning_session_for_resource, create_pending_pdf_resource, process_pdf_resource,
)
from app.services.quiz import generate_quiz, submit_quiz
from app.retrieval.retriever import citation_for, retrieve_resource_units
from app.services.concept_graph import build_concept_graph
from app.services.web_ingestion import create_or_get_web_resource, process_web_resource
from app.ingestion.web import WebIngestionError
from app.ingestion.github import GitHubIngestionError, parse_github_repository_url
from app.services.github_ingestion import create_or_get_github_resource, process_github_resource
from app.models import User
from app.services.learning_queries import mastery_rows, memory_rows, review_rows
from app.security.auth import (
    DUMMY_PASSWORD_HASH, create_access_token, enforce_user_id, get_current_user, hash_password, verify_password,
)
from app.storage import get_object_storage
from app.jobs import enqueue_ingestion


router = APIRouter()
router.include_router(research_router)
router.include_router(integrations_router)


def _schedule_ingestion(
    background_tasks: BackgroundTasks, db: Session, resource: Resource, raw: bytes | None = None,
) -> None:
    source_type, resource_id = resource.source_type, resource.id
    if get_settings().job_backend == "redis":
        try:
            enqueue_ingestion(source_type, resource_id)
        except redis.RedisError as exc:
            resource.ingestion_status = "failed"
            resource.last_ingestion_error = "ingestion queue is unavailable"
            db.commit()
            raise HTTPException(status_code=503, detail="ingestion queue is unavailable") from exc
        return
    handlers = {"pdf": process_pdf_resource, "web": process_web_resource, "github": process_github_resource}
    if source_type == "pdf":
        background_tasks.add_task(handlers[source_type], resource_id, raw)
    else:
        background_tasks.add_task(handlers[source_type], resource_id)


@router.get("/health", response_model=HealthView, tags=["system"])
async def health(db: Session = Depends(get_db)) -> HealthView:
    settings = get_settings()
    database = "ok"
    redis_status = "ok"
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        database = "unavailable"
    try:
        redis.from_url(settings.redis_url, socket_connect_timeout=0.25).ping()
    except Exception:
        redis_status = "unavailable"
    storage_status = "ok"
    try:
        if not get_object_storage().healthcheck():
            storage_status = "unavailable"
    except Exception:
        storage_status = "unavailable"
    return HealthView(
        status="ok" if database == redis_status == storage_status == "ok" else "degraded",
        database=database,
        redis=redis_status,
        object_storage=storage_status,
        environment=settings.app_env,
        version="0.3.5",
        llm_provider=settings.llm_provider,
        llm_configured=settings.llm_configured,
    )


@router.get("/health/live", tags=["system"])
async def health_live() -> dict:
    return {"status": "ok"}


@router.get("/health/ready", response_model=HealthView, tags=["system"])
async def health_ready(db: Session = Depends(get_db)) -> HealthView:
    result = await health(db)
    if result.status != "ok":
        raise HTTPException(status_code=503, detail="service is not ready")
    return result


def _normalized_email(value: str) -> str:
    email = value.strip().casefold()
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        raise HTTPException(status_code=422, detail="invalid email address")
    return email


@router.post("/auth/register", response_model=AuthTokenView, status_code=201, tags=["auth"])
async def register(payload: AuthRegister, db: Session = Depends(get_db)) -> AuthTokenView:
    email = _normalized_email(payload.email)
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise HTTPException(status_code=409, detail="email is already registered")
    user = User(email=email, password_hash=hash_password(payload.password), display_name=payload.display_name.strip())
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="email is already registered") from exc
    db.refresh(user)
    token, expires_in = create_access_token(user)
    return AuthTokenView(access_token=token, expires_in=expires_in, user_id=user.id, email=email, display_name=user.display_name)


@router.post("/auth/login", response_model=AuthTokenView, tags=["auth"])
async def login(payload: AuthLogin, db: Session = Depends(get_db)) -> AuthTokenView:
    email = _normalized_email(payload.email)
    user = db.scalar(select(User).where(User.email == email))
    password_valid = verify_password(payload.password, user.password_hash if user else DUMMY_PASSWORD_HASH)
    if user is None or not user.is_active or not password_valid:
        raise HTTPException(status_code=401, detail="invalid email or password")
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    token, expires_in = create_access_token(user)
    return AuthTokenView(access_token=token, expires_in=expires_in, user_id=user.id, email=email, display_name=user.display_name)


@router.get("/auth/me", response_model=AuthUserView, tags=["auth"])
async def auth_me(current_user: User = Depends(get_current_user)) -> AuthUserView:
    return AuthUserView(user_id=current_user.id, email=current_user.email or "", display_name=current_user.display_name)


@router.get("/resources", response_model=list[ResourceView], tags=["resources"])
async def list_resources(
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    completed_only: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[Resource]:
    query = select(Resource).where(Resource.user_id == current_user.id)
    if completed_only:
        query = query.where(Resource.ingestion_status == "completed")
    return list(db.scalars(query.order_by(Resource.created_at.desc(), Resource.id).offset(offset).limit(limit)))


@router.post("/resources", response_model=ResourceView, status_code=201, tags=["resources"])
async def post_resource(
    payload: ResourceCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> Resource:
    payload = payload.model_copy(update={"user_id": enforce_user_id(payload.user_id, current_user)})
    try:
        resource = await create_resource(db, payload)
        db.commit()
        db.refresh(resource)
        return resource
    except NotImplementedError as exc:
        db.rollback()
        raise HTTPException(status_code=501, detail=str(exc)) from exc


@router.post("/resources/pdf", response_model=ResourceView, status_code=202, tags=["resources"])
async def post_pdf_resource(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user_id: str | None = Form(default=None),
    display_name: str = Form(default="Learner"),
    title: str | None = Form(default=None),
    folder: str = Form(default="", max_length=60),
    paper_id: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Resource:
    settings = get_settings()
    filename = file.filename or "upload.pdf"
    if not filename.casefold().endswith(".pdf"):
        raise HTTPException(status_code=415, detail="only PDF files are supported")
    limit = settings.max_pdf_size_mb * 1024 * 1024
    raw = await file.read(limit + 1)
    if len(raw) > limit:
        raise HTTPException(status_code=413, detail=f"PDF exceeds {settings.max_pdf_size_mb} MB")
    if not raw.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="invalid PDF file")
    owner_id = enforce_user_id(user_id, current_user)
    if paper_id:
        paper_query = select(Resource).where(Resource.id == paper_id, Resource.user_id == owner_id,
                                             Resource.source_type == "paper")
        paper = db.scalar(paper_query)
        if not paper:
            raise HTTPException(404, "未找到要关联的论文。")
        folder = paper.resource_metadata.get("folder", "")
    if folder and folder not in folders(db, owner_id):
        raise HTTPException(422, "文件夹不存在。")
    resource = create_pending_pdf_resource(db, raw, filename, title, owner_id, current_user.display_name)
    if paper_id:
        lock_owner(db, owner_id)
        paper = db.scalar(paper_query.with_for_update().execution_options(populate_existing=True))
        if not paper:
            raise HTTPException(404, "未找到要关联的论文。")
        db.refresh(resource)
        attach(paper, resource)
    if folder and (not paper_id or resource.ingestion_status != "completed"):
        resource.resource_metadata = {**resource.resource_metadata, "folder": folder}
    if resource.ingestion_status == 'completed':
        db.commit()
        return resource
    object_key = f"users/{owner_id}/resources/{resource.id}/source.pdf"
    try:
        get_object_storage().put(object_key, raw, "application/pdf")
    except Exception as exc:
        resource.ingestion_status = "failed"
        resource.last_ingestion_error = "object storage write failed"
        db.commit()
        raise HTTPException(status_code=503, detail="object storage is unavailable") from exc
    metadata = dict(resource.resource_metadata or {})
    metadata["object_key"] = object_key
    resource.resource_metadata = metadata
    db.commit()
    _schedule_ingestion(background_tasks, db, resource, raw)
    return resource


@router.post("/resources/url", response_model=ResourceView, status_code=202, tags=["resources"])
async def post_url_resource(
    payload: URLResourceCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Resource:
    owner_id = enforce_user_id(payload.user_id, current_user)
    try:
        if (urlsplit(payload.url.strip()).hostname or "").casefold() == "github.com":
            parse_github_repository_url(payload.url)
            is_github = True
        else:
            is_github = False
        if is_github:
            resource, should_process = create_or_get_github_resource(
                db, payload.url, owner_id, current_user.display_name, payload.title, payload.mode,
            )
        else:
            resource, should_process = create_or_get_web_resource(
                db, payload.url, owner_id, current_user.display_name, payload.title,
            )
    except (WebIngestionError, GitHubIngestionError) as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if should_process:
        _schedule_ingestion(background_tasks, db, resource)
    return resource


@router.post("/resources/{resource_id}/retry", response_model=ResourceView, status_code=202, tags=["resources"])
async def retry_url_resource(
    resource_id: str,
    payload: ResourceLearningSessionCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Resource:
    owner_id = enforce_user_id(payload.user_id, current_user)
    resource = db.scalar(select(Resource).where(Resource.id == resource_id, Resource.user_id == owner_id))
    if resource is None or resource.source_type not in {"pdf", "web", "github"}:
        raise HTTPException(status_code=404, detail="ingestion resource not found")
    if resource.ingestion_status == "completed":
        raise HTTPException(status_code=409, detail="resource ingestion is already completed")
    if resource.ingestion_status == "processing":
        return resource
    resource.ingestion_status = "processing"
    resource.last_ingestion_error = None
    db.commit()
    _schedule_ingestion(background_tasks, db, resource)
    return resource


@router.post(
    "/resources/{resource_id}/learning-session",
    response_model=LearningSessionView,
    status_code=201,
    tags=["learning"],
)
async def post_resource_learning_session(
    resource_id: str, payload: ResourceLearningSessionCreate, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LearningSessionView:
    owner_id = enforce_user_id(payload.user_id, current_user)
    resource = db.scalar(select(Resource).where(Resource.id == resource_id, Resource.user_id == owner_id))
    if resource is None:
        raise HTTPException(status_code=404, detail="resource not found")
    try:
        session, concepts = create_learning_session_for_resource(db, resource, owner_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return LearningSessionView(
        id=session.id, user_id=session.user_id, resource_id=session.resource_id,
        status=session.status, clarification_question=session.clarification_question,
        concepts=concepts,
    )


@router.post("/retrieval/search", response_model=list[RetrievalHitView], tags=["resources"])
async def post_retrieval_search(
    payload: RetrievalSearch, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> list[dict]:
    owner_id = enforce_user_id(payload.user_id, current_user)
    session = db.scalar(select(LearningSession).where(
        LearningSession.id == payload.session_id, LearningSession.user_id == owner_id,
    ))
    if session is None:
        raise HTTPException(status_code=404, detail="learning session not found")
    hits = await retrieve_resource_units(db, session.resource_id, payload.query, payload.top_k, user_id=owner_id)
    return [{**citation_for(hit), "score": hit.score} for hit in hits]


@router.get("/concept-graph", response_model=ConceptGraphView, tags=["graph"])
async def get_concept_graph(
    user_id: str = Query(...), db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
    min_reliability: float = Query(0, ge=0, le=1),
) -> dict:
    return build_concept_graph(db, enforce_user_id(user_id, current_user), min_reliability)


@router.get("/resources/{resource_id}", response_model=ResourceView, tags=["resources"])
async def get_resource(
    resource_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> Resource:
    resource = db.scalar(select(Resource).where(Resource.id == resource_id, Resource.user_id == current_user.id))
    if resource is None:
        raise HTTPException(status_code=404, detail="resource not found")
    return resource


@router.post("/learning/sessions", response_model=LearningSessionView, status_code=201, tags=["learning"])
async def post_learning_session(
    payload: LearningSessionCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> LearningSessionView:
    payload = payload.model_copy(update={
        "user_id": enforce_user_id(payload.user_id, current_user), "display_name": current_user.display_name,
    })
    try:
        session, concepts = await create_learning_session(db, payload, DeepSeekProvider(model_settings(db, current_user.id)))
    except NotImplementedError as exc:
        db.rollback()
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    return LearningSessionView(
        id=session.id, user_id=session.user_id, resource_id=session.resource_id,
        status=session.status, clarification_question=session.clarification_question,
        concepts=concepts,
    )


@router.post("/quiz/generate", response_model=QuizView, status_code=201, tags=["quiz"])
async def post_generate_quiz(
    payload: QuizGenerate, request: Request, response: Response, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> QuizView:
    owner_id = enforce_user_id(payload.user_id, current_user)
    try:
        quiz, questions = await generate_quiz(
            db, owner_id, payload.session_id, payload.question_count, DeepSeekProvider(model_settings(db, current_user.id)),
            request_id=request.headers.get("Idempotency-Key"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    from app.models import WorkflowRun
    run = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == owner_id, WorkflowRun.quiz_id == quiz.id))
    if run:
        response.headers["X-Workflow-Thread"] = run.thread_id
        response.headers["X-Trace-ID"] = run.trace_id
    return QuizView(id=quiz.id, session_id=quiz.session_id, status=quiz.status, questions=questions)


@router.get("/quiz/workflows", tags=["quiz"])
async def list_quiz_workflows(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.models import WorkflowRun
    runs = db.scalars(select(WorkflowRun).where(WorkflowRun.user_id == current_user.id,
        WorkflowRun.expires_at > datetime.utcnow()).order_by(WorkflowRun.created_at.desc()).limit(50))
    return [{"thread_id": r.thread_id, "session_id": r.session_id, "status": r.status, "quiz_id": r.quiz_id} for r in runs]


@router.get("/quiz/workflows/{thread_id}", tags=["quiz"])
async def get_quiz_workflow(thread_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.workflows.runner import owned_run
    try:
        run = owned_run(db, current_user.id, thread_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="workflow not found or expired") from exc
    return {"thread_id": run.thread_id, "trace_id": run.trace_id, "status": run.status,
            "error_code": run.error_code, "quiz_id": run.quiz_id, "telemetry": run.telemetry}


@router.post("/quiz/workflows/{thread_id}/resume", response_model=QuizView, tags=["quiz"])
async def resume_quiz_workflow(thread_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.workflows.runner import owned_run, run_quiz_workflow
    try:
        run = owned_run(db, current_user.id, thread_id)
        quiz, questions = await run_quiz_workflow(db, current_user.id, run.session_id, run.question_count,
                                                  DeepSeekProvider(model_settings(db, current_user.id)), thread_id=thread_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="workflow not found or expired") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return QuizView(id=quiz.id, session_id=quiz.session_id, status=quiz.status, questions=questions)


@router.post("/quiz/{quiz_id}/submit", response_model=QuizResultView, tags=["quiz"])
async def post_submit_quiz(
    quiz_id: str, payload: QuizSubmit, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> QuizResultView:
    owner_id = enforce_user_id(payload.user_id, current_user)
    quiz = db.scalar(select(Quiz).where(Quiz.id == quiz_id, Quiz.user_id == owner_id))
    if quiz is None:
        raise HTTPException(status_code=404, detail="quiz not found")
    try:
        evaluations, review_count = await submit_quiz(db, quiz, payload, DeepSeekProvider(model_settings(db, current_user.id)))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    average = sum(row["score"] for row in evaluations) / len(evaluations)
    return QuizResultView(
        quiz_id=quiz.id,
        average_score=round(average, 4),
        evaluations=[EvaluationView(**row) for row in evaluations],
        review_tasks_created=review_count,
    )


@router.get("/mastery", response_model=list[MasteryView], tags=["memory"])
async def get_mastery(
    user_id: str = Query(...), db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> list[MasteryView]:
    user_id = enforce_user_id(user_id, current_user)
    rows = mastery_rows(db, user_id)
    return [MasteryView(
        concept_id=concept.id, concept_name=concept.name, mastery_score=mastery.mastery_score,
        level=mastery.level, confidence=mastery.confidence, correct_count=mastery.correct_count,
        incorrect_count=mastery.incorrect_count, misconceptions=mastery.misconceptions,
        last_reviewed_at=mastery.last_reviewed_at,
    ) for mastery, concept in rows]


@router.get("/memory", response_model=list[MemoryView], tags=["memory"])
async def get_memory(
    user_id: str = Query(...), db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> list[MemoryView]:
    user_id = enforce_user_id(user_id, current_user)
    rows = memory_rows(db, user_id)
    return [MemoryView(
        id=memory.id, scope_type=memory.scope_type, concept_id=memory.concept_id,
        concept_name=concept.name if concept else None, summary=memory.summary,
        evidence=memory.evidence, updated_at=memory.updated_at,
    ) for memory, concept in rows]


@router.get("/review/today", response_model=list[ReviewView], tags=["review"])
async def get_review_today(
    user_id: str = Query(...), include_upcoming_days: int = Query(default=1, ge=0, le=30),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ReviewView]:
    user_id = enforce_user_id(user_id, current_user)
    rows = review_rows(db, user_id, include_upcoming_days)
    return [ReviewView(
        id=task.id, concept_id=concept.id, concept_name=concept.name, due_at=task.due_at,
        priority=task.priority, reason=task.reason, status=task.status,
    ) for task, concept in rows]
