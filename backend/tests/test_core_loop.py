import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import pymupdf
import httpx


from sqlalchemy import select  # noqa: E402

from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.ingestion.text import adapter_for  # noqa: E402
from app.llm.provider import DeepSeekProvider  # noqa: E402
from app.config.settings import Settings  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Concept, ConceptRelation, ContentUnit, ContentUnitConcept, LearningActivity, Mastery, Memory, Quiz,
    ResourceConcept, ReviewTask,
)
from app.schemas.api import AnswerInput, LearningSessionCreate, QuizSubmit  # noqa: E402
from app.services.learning import create_learning_session  # noqa: E402
from app.services.concepts import normalize_concept_name  # noqa: E402
from app.services.quiz import generate_quiz, submit_quiz  # noqa: E402
from app.ingestion.pdf import PDFAdapter, PDFParseError  # noqa: E402
from app.services.pdf_ingestion import (  # noqa: E402
    create_learning_session_for_resource, create_pending_pdf_resource, ingest_pdf_resource,
)
from app.retrieval.retriever import retrieve_resource_units  # noqa: E402
from app.retrieval.embedding import HashingEmbeddingProvider  # noqa: E402
from app.retrieval.evaluation import RetrievalCase, evaluate_retrieval  # noqa: E402
from app.services.concept_graph import build_concept_graph  # noqa: E402
from app.ingestion.base import ParsedUnit  # noqa: E402
from app.ingestion.router import SourceRouter  # noqa: E402
from app.ingestion.web import FetchedPage, WebAdapter, WebDocument, WebIngestionError, validate_public_url  # noqa: E402
from app.services.web_ingestion import create_or_get_web_resource, ingest_web_resource, process_web_resource_async  # noqa: E402
from app.ingestion.github import (  # noqa: E402
    GitHubAdapter, GitHubFile, GitHubSnapshot, artifact_type, parse_github_repository_url, should_include_path,
)
from app.services.github_ingestion import create_or_get_github_resource, ingest_github_resource  # noqa: E402
from app.storage.provider import LocalObjectStorage  # noqa: E402


class CoreLoopTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(bind=engine)

    @classmethod
    def tearDownClass(cls) -> None:
        engine.dispose()

    async def asyncSetUp(self) -> None:
        self.db = SessionLocal()
        self.provider = DeepSeekProvider()

    async def asyncTearDown(self) -> None:
        self.db.close()

    async def test_complete_learning_loop(self) -> None:
        session, concepts = await create_learning_session(self.db, LearningSessionCreate(
            display_name="Test Learner",
            title="RAG 学习记录",
            source_type="markdown",
            content="# RAG\n今天学习了 Retriever 和 Reranker。Retriever 负责召回候选文档，Reranker 对候选结果重新排序。",
        ), self.provider)
        self.assertGreaterEqual(len(concepts), 2)

        quiz, questions = await generate_quiz(self.db, session.user_id, session.id, 3, self.provider)
        self.assertEqual(len(questions), 3)
        answers = [AnswerInput(
            question_id=question.id,
            answer="Retriever 负责召回相关候选文档；Reranker 再根据相关性重排候选结果。二者组合改善检索覆盖与排序质量。",
        ) for question in questions]
        evaluations, review_count = await submit_quiz(
            self.db, quiz, QuizSubmit(user_id=session.user_id, answers=answers), self.provider
        )

        self.assertEqual(len(evaluations), 3)
        self.assertTrue(all(row["reference_answer"] for row in evaluations))
        self.assertGreaterEqual(review_count, 1)
        self.assertEqual(self.db.get(Quiz, quiz.id).status, "completed")
        masteries = list(self.db.scalars(select(Mastery).where(Mastery.user_id == session.user_id)))
        memories = list(self.db.scalars(select(Memory).where(Memory.user_id == session.user_id)))
        reviews = list(self.db.scalars(select(ReviewTask).where(ReviewTask.user_id == session.user_id)))
        self.assertTrue(any(item.last_reviewed_at for item in masteries))
        self.assertTrue(any("最近回答得分" in item.summary for item in memories))
        self.assertGreaterEqual(len(reviews), 1)

    async def test_pdf_adapter_requires_binary_pdf(self) -> None:
        adapter = adapter_for("pdf")
        self.assertIsInstance(adapter, PDFAdapter)
        with self.assertRaises(PDFParseError):
            await adapter.parse("placeholder payload")

    @staticmethod
    def _pdf_bytes() -> bytes:
        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((72, 72), "Dense Retrieval", fontsize=20)
        page.insert_text(
            (72, 110),
            "Dense Retrieval maps queries and documents into vector embeddings. "
            "Cosine similarity retrieves semantically relevant passages.",
            fontsize=11,
        )
        page = document.new_page()
        page.insert_text((72, 72), "Reranking", fontsize=20)
        page.insert_text(
            (72, 110),
            "Reranking requires Dense Retrieval and scores retrieved candidates more precisely "
            "after initial retrieval.",
            fontsize=11,
        )
        raw = document.tobytes()
        document.close()
        return raw

    async def test_pdf_ingestion_retrieval_and_grounded_quiz(self) -> None:
        raw = self._pdf_bytes()
        parsed = await PDFAdapter().parse(raw)
        self.assertGreaterEqual(len(parsed), 2)
        self.assertEqual(parsed[0].metadata["page"], 1)
        self.assertIn("Dense Retrieval", parsed[0].hierarchy)

        resource = create_pending_pdf_resource(
            self.db, raw, "retrieval.pdf", "Retrieval handbook", None, "PDF Learner",
        )
        await ingest_pdf_resource(self.db, resource, raw, self.provider)
        self.assertEqual(resource.ingestion_status, "completed")
        units = list(self.db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
        self.assertTrue(all(unit.embedding is not None for unit in units))
        self.assertIsNotNone(self.db.scalar(select(ContentUnitConcept).where(
            ContentUnitConcept.content_unit_id.in_([unit.id for unit in units])
        )))

        hits = await retrieve_resource_units(self.db, resource.id, "vector cosine retrieval", 2)
        self.assertTrue(hits)
        self.assertEqual(hits[0].unit.unit_metadata["page"], 1)

        session, concepts = create_learning_session_for_resource(self.db, resource, resource.user_id)
        self.assertTrue(concepts)
        quiz, questions = await generate_quiz(self.db, resource.user_id, session.id, 3, self.provider)
        self.assertTrue(any(question.grounding_sources for question in questions))
        evaluations, _ = await submit_quiz(self.db, quiz, QuizSubmit(
            user_id=resource.user_id,
            answers=[AnswerInput(question_id=question.id, answer="Vector embeddings and cosine similarity retrieve passages.") for question in questions],
        ), self.provider)
        self.assertTrue(all("explanation" in row and "sources" in row for row in evaluations))

    async def test_retrieval_recall_at_k_mrr_and_quiz_grounding_acceptance(self) -> None:
        raw = self._pdf_bytes()
        resource = create_pending_pdf_resource(
            self.db, raw, "retrieval-acceptance.pdf", "Retrieval acceptance set", None, "RAG Evaluator",
        )
        embedder = HashingEmbeddingProvider()
        await ingest_pdf_resource(self.db, resource, raw, self.provider, embedder)
        units = list(self.db.scalars(
            select(ContentUnit).where(ContentUnit.resource_id == resource.id).order_by(ContentUnit.id)
        ))
        page_one = {unit.id for unit in units if unit.unit_metadata.get("page") == 1}
        page_two = {unit.id for unit in units if unit.unit_metadata.get("page") == 2}
        self.assertTrue(page_one and page_two)

        metrics = await evaluate_retrieval(self.db, resource.id, [
            RetrievalCase("vector embeddings cosine similarity", page_one),
            RetrievalCase("reranking retrieved candidates", page_two),
        ], k=2, provider=embedder)
        self.assertEqual(metrics.case_count, 2)
        self.assertGreaterEqual(metrics.recall_at_k, 1.0)
        self.assertGreaterEqual(metrics.mrr, 1.0)

        session, _ = create_learning_session_for_resource(self.db, resource, resource.user_id)
        _, questions = await generate_quiz(self.db, resource.user_id, session.id, 3, self.provider)
        valid_unit_ids = {unit.id for unit in units}
        self.assertTrue(all(question.grounding_sources for question in questions))
        self.assertTrue(all(
            source["resource_id"] == resource.id and source["content_unit_id"] in valid_unit_ids
            for question in questions for source in question.grounding_sources
        ))

    async def test_graph_lite_extraction_api_shape_and_prerequisite_planning(self) -> None:
        raw = self._pdf_bytes()
        resource = create_pending_pdf_resource(
            self.db, raw, "graph-lite.pdf", "Graph-lite handbook", None, "Graph Learner",
        )
        await ingest_pdf_resource(self.db, resource, raw, self.provider)
        concepts = list(self.db.scalars(
            select(Concept).join(ResourceConcept).where(ResourceConcept.resource_id == resource.id)
        ))
        dense = next(concept for concept in concepts if concept.normalized_name == "dense retrieval")
        reranking = next(concept for concept in concepts if concept.normalized_name == "reranking")
        relation = self.db.scalar(select(ConceptRelation).where(
            ConceptRelation.source_concept_id == dense.id,
            ConceptRelation.target_concept_id == reranking.id,
            ConceptRelation.relation_type == "prerequisite_of",
        ))
        self.assertIsNotNone(relation)
        self.assertEqual(relation.evidence_resource_id, resource.id)
        self.assertIsNotNone(self.db.get(ContentUnit, relation.evidence_content_unit_id))
        self.assertGreaterEqual(relation.confidence, 0.5)

        session, _ = create_learning_session_for_resource(self.db, resource, resource.user_id)
        dense_mastery = self.db.scalar(select(Mastery).where(
            Mastery.user_id == resource.user_id, Mastery.concept_id == dense.id,
        ))
        reranking_mastery = self.db.scalar(select(Mastery).where(
            Mastery.user_id == resource.user_id, Mastery.concept_id == reranking.id,
        ))
        dense_mastery.mastery_score = 0.1
        reranking_mastery.mastery_score = 0.8
        self.db.commit()

        graph = build_concept_graph(self.db, resource.user_id)
        reranking_node = next(node for node in graph["nodes"] if node["id"] == reranking.id)
        self.assertTrue(reranking_node["weakness"])
        self.assertTrue(any(item["concept_id"] == dense.id for item in reranking_node["prerequisites"]))
        self.assertTrue(reranking_node["source_evidence"])
        edge = next(item for item in graph["edges"] if item["id"] == relation.id)
        self.assertEqual(edge["evidence"]["resource_id"], resource.id)

        quiz, questions = await generate_quiz(self.db, resource.user_id, session.id, 3, self.provider)
        self.assertEqual(questions[0].concept_id, dense.id)
        await submit_quiz(self.db, quiz, QuizSubmit(
            user_id=resource.user_id,
            answers=[AnswerInput(question_id=question.id, answer="不确定") for question in questions],
        ), self.provider)
        prerequisite_review = self.db.scalar(select(ReviewTask).where(
            ReviewTask.user_id == resource.user_id, ReviewTask.concept_id == dense.id,
        ))
        self.assertIsNotNone(prerequisite_review)
        self.assertIn("前置", prerequisite_review.reason)

    async def test_web_adapter_static_structure_and_browser_fallback(self) -> None:
        static_html = """
        <html><head><title>Async Python Guide</title></head><body>
          <nav>Navigation noise</nav><main><h1>Async Python</h1>
          <p>Async IO lets a program make progress while network operations are waiting.</p>
          <h2>Task Groups</h2><p>Task groups provide structured concurrency for related tasks.</p>
          <pre><code>async with TaskGroup() as group:\n    group.create_task(work())</code></pre>
          </main><footer>Footer noise</footer>
        </body></html>
        """

        class StaticFetcher:
            async def fetch(self, url: str) -> FetchedPage:
                return FetchedPage(static_html, "https://example.com/async-python")

        class UnexpectedRenderer:
            async def render(self, url: str) -> FetchedPage:
                raise AssertionError("static article should not use browser rendering")

        document = await WebAdapter(StaticFetcher(), UnexpectedRenderer()).load_document(
            "https://example.com/async-python#intro"
        )
        self.assertEqual(document.title, "Async Python Guide")
        self.assertFalse(document.rendered)
        self.assertTrue(any(unit.hierarchy == ["Async Python", "Task Groups"] for unit in document.units))
        self.assertTrue(any(unit.unit_type == "code" and "create_task" in unit.text for unit in document.units))
        self.assertTrue(all(unit.metadata["source_url"] == document.source_url for unit in document.units))

        class ShellFetcher:
            async def fetch(self, url: str) -> FetchedPage:
                return FetchedPage('<html><body><div id="root"></div><script src="app.js"></script></body></html>', url)

        class BrowserRenderer:
            async def render(self, url: str) -> FetchedPage:
                return FetchedPage(
                    "<html><head><title>Rendered Lesson</title></head><body><article><h1>Signals</h1>"
                    "<p>Signals propagate state changes through a reactive dependency graph.</p></article></body></html>",
                    url,
                )

        rendered = await WebAdapter(ShellFetcher(), BrowserRenderer()).load_document("https://example.com/app")
        self.assertTrue(rendered.rendered)
        self.assertEqual(rendered.title, "Rendered Lesson")
        self.assertIn("reactive dependency graph", rendered.units[0].text)
        self.assertIsInstance(SourceRouter().adapter_for_url("https://github.com/openai/example"), GitHubAdapter)

    async def test_github_adapter_modes_structure_and_limits(self) -> None:
        ref = parse_github_repository_url("https://github.com/OpenAI/example.git#readme")
        self.assertEqual(ref.owner, "OpenAI")
        self.assertEqual(ref.name, "example")
        self.assertEqual(ref.canonical_url, "https://github.com/OpenAI/example")
        self.assertEqual(artifact_type("README.md"), "readme")
        self.assertEqual(artifact_type("docs/setup.md"), "docs")
        self.assertEqual(artifact_type("examples/demo.py"), "examples")
        self.assertEqual(artifact_type("src/client.py"), "source")
        self.assertEqual(artifact_type("tests/test_client.py"), "tests")
        self.assertEqual(artifact_type("guide.ipynb"), "notebook")
        self.assertTrue(should_include_path("README.md", "tutorial"))
        self.assertFalse(should_include_path("src/client.py", "tutorial"))
        self.assertTrue(should_include_path("src/client.py", "deep_dive"))
        self.assertFalse(should_include_path("node_modules/pkg/index.js", "deep_dive"))
        self.assertFalse(should_include_path("dist/app.min.js", "deep_dive"))

        snapshot = GitHubSnapshot(
            owner="acme", name="learnkit", title="acme/learnkit", description="Learning toolkit",
            html_url="https://github.com/acme/learnkit", default_branch="main", branch="main",
            commit_sha="a" * 40, repository_size_bytes=2048,
            files=[
                GitHubFile("README.md", "r1", 100, b"# LearnKit\nOverview.\n\n## Retrieval\nUse vector search."),
                GitHubFile("src/client.py", "s1", 160, b"class Client:\n    def search(self, query):\n        return query\n\ndef build_client():\n    return Client()\n"),
            ],
        )

        class FakeClient:
            async def fetch_snapshot(self, ref, mode):
                return snapshot

        document = await GitHubAdapter(FakeClient(), mode="deep_dive").load_document(ref.canonical_url)
        markdown = [unit for unit in document.units if unit.metadata["path"] == "README.md"]
        code = [unit for unit in document.units if unit.metadata["path"] == "src/client.py"]
        self.assertTrue(any(unit.hierarchy[-1] == "Retrieval" for unit in markdown))
        self.assertTrue(any(unit.metadata.get("symbol") == "Client.search" for unit in code))
        self.assertTrue(all(unit.metadata["commit_sha"] == "a" * 40 for unit in document.units))
        self.assertTrue(all(unit.metadata.get("line_start") and unit.metadata.get("line_end") for unit in document.units))

    async def test_github_incremental_index_and_grounded_quiz_loop(self) -> None:
        resource, should_process = create_or_get_github_resource(
            self.db, "https://github.com/acme/incremental-learning", None, "GitHub Learner",
            mode="deep_dive",
        )
        self.assertTrue(should_process)

        def snapshot(commit: str, source_sha: str, source_text: bytes) -> GitHubSnapshot:
            return GitHubSnapshot(
                owner="acme", name="incremental-learning", title="acme/incremental-learning",
                description="RAG learning repository", html_url="https://github.com/acme/incremental-learning",
                default_branch="main", branch="main", commit_sha=commit, repository_size_bytes=4096,
                files=[
                    GitHubFile("README.md", "readme-v1", 180, b"# Retrieval\nDense Retrieval uses embeddings.\n\n## Reranking\nReranking scores candidates."),
                    GitHubFile("src/retriever.py", source_sha, len(source_text), source_text),
                ],
            )

        class FakeClient:
            def __init__(self, value):
                self.value = value

            async def fetch_snapshot(self, ref, mode):
                return self.value

        first = snapshot("a" * 40, "source-v1", b"def retrieve(query):\n    return embed(query)\n")
        await ingest_github_resource(
            self.db, resource, GitHubAdapter(FakeClient(first), "deep_dive"), self.provider,
        )
        self.assertEqual(resource.ingestion_status, "completed")
        self.assertEqual(resource.resource_metadata["branch"], "main")
        initial_units = list(self.db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
        initial_ids = {unit.id for unit in initial_units}
        readme_ids = {unit.id for unit in initial_units if unit.unit_metadata["path"] == "README.md"}

        await ingest_github_resource(
            self.db, resource, GitHubAdapter(FakeClient(first), "deep_dive"), self.provider,
        )
        unchanged_ids = set(self.db.scalars(select(ContentUnit.id).where(ContentUnit.resource_id == resource.id)))
        self.assertEqual(unchanged_ids, initial_ids)
        self.assertEqual(resource.resource_metadata["incremental_status"], "unchanged")

        second = snapshot("b" * 40, "source-v2", b"class Retriever:\n    def search(self, query):\n        return rank(embed(query))\n")
        await ingest_github_resource(
            self.db, resource, GitHubAdapter(FakeClient(second), "deep_dive"), self.provider,
        )
        updated_units = list(self.db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
        self.assertEqual({unit.id for unit in updated_units if unit.unit_metadata["path"] == "README.md"}, readme_ids)
        self.assertFalse(initial_ids.issuperset({unit.id for unit in updated_units}))
        self.assertEqual(resource.resource_metadata["changed_files"], ["src/retriever.py"])

        session, concepts = create_learning_session_for_resource(self.db, resource, resource.user_id)
        self.assertTrue(concepts)
        quiz, questions = await generate_quiz(self.db, resource.user_id, session.id, 3, self.provider)
        evaluations, _ = await submit_quiz(self.db, quiz, QuizSubmit(
            user_id=resource.user_id,
            answers=[AnswerInput(question_id=question.id, answer="Dense retrieval embeds a query and reranking scores candidates.") for question in questions],
        ), self.provider)
        citations = [source for row in evaluations for source in row["sources"]]
        self.assertTrue(citations)
        self.assertTrue(all(source["repo"] == "acme/incremental-learning" for source in citations))
        self.assertTrue(all(source["path"] and source["commit_sha"] == "b" * 40 for source in citations))

    async def test_authenticated_multi_user_isolation_across_all_surfaces(self) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            first_auth = await client.post("/api/v1/auth/register", json={
                "email": "isolation-a@example.com", "password": "strong-password-a", "display_name": "Tenant A",
            })
            second_auth = await client.post("/api/v1/auth/register", json={
                "email": "isolation-b@example.com", "password": "strong-password-b", "display_name": "Tenant B",
            })
            self.assertEqual(first_auth.status_code, 201, first_auth.text)
            self.assertEqual(second_auth.status_code, 201, second_auth.text)
            first_identity, second_identity = first_auth.json(), second_auth.json()
            first_headers = {"Authorization": f"Bearer {first_identity['access_token']}"}
            second_headers = {"Authorization": f"Bearer {second_identity['access_token']}"}

            common = "Tenant Isolation Retrieval uses embeddings. Reranking requires Retrieval and scores candidates."
            first_session_response = await client.post("/api/v1/learning/sessions", headers=first_headers, json={
                "user_id": first_identity["user_id"], "title": "Private A", "content": common + " AlphaSecret.",
                "source_type": "text",
            })
            second_session_response = await client.post("/api/v1/learning/sessions", headers=second_headers, json={
                "user_id": second_identity["user_id"], "title": "Private B", "content": common + " BetaSecret.",
                "source_type": "text",
            })
            self.assertEqual(first_session_response.status_code, 201, first_session_response.text)
            self.assertEqual(second_session_response.status_code, 201, second_session_response.text)
            first_session, second_session = first_session_response.json(), second_session_response.json()

            # Resource lookup is owner-scoped and deliberately returns 404 to avoid ID enumeration.
            own_resource = await client.get(f"/api/v1/resources/{first_session['resource_id']}", headers=first_headers)
            cross_resource = await client.get(f"/api/v1/resources/{first_session['resource_id']}", headers=second_headers)
            self.assertEqual(own_resource.status_code, 200)
            self.assertEqual(cross_resource.status_code, 404)

            # User-scoped list/graph endpoints reject a subject/query mismatch before querying.
            for path in ("mastery", "memory", "concept-graph"):
                cross = await client.get(
                    f"/api/v1/{path}?user_id={first_identity['user_id']}", headers=second_headers,
                )
                self.assertEqual(cross.status_code, 403, f"{path}: {cross.text}")
            self.assertEqual((await client.get(
                f"/api/v1/mastery?user_id={first_identity['user_id']}", headers=first_headers,
            )).status_code, 200)
            first_graph = (await client.get(
                f"/api/v1/concept-graph?user_id={first_identity['user_id']}", headers=first_headers,
            )).json()
            self.assertNotIn("BetaSecret", " ".join(node["name"] for node in first_graph["nodes"]))

            cross_retrieval = await client.post("/api/v1/retrieval/search", headers=second_headers, json={
                "user_id": second_identity["user_id"], "session_id": first_session["id"],
                "query": "AlphaSecret", "top_k": 5,
            })
            self.assertEqual(cross_retrieval.status_code, 404)
            own_retrieval = await client.post("/api/v1/retrieval/search", headers=first_headers, json={
                "user_id": first_identity["user_id"], "session_id": first_session["id"],
                "query": "AlphaSecret", "top_k": 5,
            })
            self.assertEqual(own_retrieval.status_code, 200, own_retrieval.text)

            first_quiz = await client.post("/api/v1/quiz/generate", headers=first_headers, json={
                "user_id": first_identity["user_id"], "session_id": first_session["id"], "question_count": 3,
            })
            self.assertEqual(first_quiz.status_code, 201, first_quiz.text)
            cross_generate = await client.post("/api/v1/quiz/generate", headers=second_headers, json={
                "user_id": second_identity["user_id"], "session_id": first_session["id"], "question_count": 3,
            })
            self.assertEqual(cross_generate.status_code, 404)
            quiz = first_quiz.json()
            cross_submit = await client.post(f"/api/v1/quiz/{quiz['id']}/submit", headers=second_headers, json={
                "user_id": second_identity["user_id"],
                "answers": [{"question_id": question["id"], "answer": "attempted cross-tenant answer"}
                            for question in quiz["questions"]],
            })
            self.assertEqual(cross_submit.status_code, 404)

        tenant_concepts = list(self.db.scalars(select(Concept).where(
            Concept.normalized_name == "tenant isolation retrieval",
        )))
        self.assertEqual({concept.user_id for concept in tenant_concepts}, {
            first_identity["user_id"], second_identity["user_id"],
        })

    async def test_redis_rate_limit_and_object_storage_contract(self) -> None:
        class FakePipeline:
            count = 0

            def incr(self, key):
                return self

            def expire(self, key, seconds):
                return self

            def execute(self):
                type(self).count += 1
                return [type(self).count, True]

        class FakeRedis:
            def pipeline(self):
                return FakePipeline()

        limited = Settings(
            rate_limit_enabled=True, rate_limit_requests=1, rate_limit_window_seconds=60,
            rate_limit_fail_open=False,
        )
        transport = httpx.ASGITransport(app=app)
        with patch("app.middleware.production.get_settings", return_value=limited), patch(
            "app.middleware.production._redis_client", return_value=FakeRedis(),
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                first = await client.get("/api/v1/auth/me")
                second = await client.get("/api/v1/auth/me")
        self.assertEqual(first.status_code, 401)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(second.headers["retry-after"], "60")

        with tempfile.TemporaryDirectory(prefix="learnflow-objects-") as root:
            storage = LocalObjectStorage(root)
            storage.put("users/a/resources/r/source.pdf", b"%PDF-test", "application/pdf")
            self.assertEqual(storage.get("users/a/resources/r/source.pdf"), b"%PDF-test")
            self.assertTrue(storage.healthcheck())
            with self.assertRaises(ValueError):
                storage.put("../escape", b"blocked")
            storage.delete("users/a/resources/r/source.pdf")
            with self.assertRaises(FileNotFoundError):
                storage.get("users/a/resources/r/source.pdf")

    async def test_trusted_proxy_fake_ip_requires_exact_host_allowlist(self) -> None:
        fake_dns = [(None, None, None, None, ("198.18.12.34", 0))]
        with patch("app.ingestion.web.asyncio.to_thread", new=AsyncMock(return_value=fake_dns)):
            with patch("app.ingestion.web.get_settings", return_value=Settings(web_ssrf_allowed_hosts=[])):
                with self.assertRaises(WebIngestionError) as blocked:
                    await validate_public_url("https://labuladong.online/article")
                self.assertIn("198.18.12.34", str(blocked.exception))
            with patch(
                "app.ingestion.web.get_settings",
                return_value=Settings(web_ssrf_allowed_hosts=["labuladong.online"]),
            ):
                allowed = await validate_public_url("https://labuladong.online/article")
                self.assertEqual(allowed, "https://labuladong.online/article")
            with patch(
                "app.ingestion.web.get_settings",
                return_value=Settings(web_ssrf_allowed_hosts=["labuladong.online"]),
            ):
                with self.assertRaises(WebIngestionError):
                    await validate_public_url("https://evil.example/article")

    async def test_url_dedup_retry_and_grounded_learning_loop(self) -> None:
        resource, should_process = create_or_get_web_resource(
            self.db, "HTTPS://Example.com:443/vector-guide#overview", None, "URL Learner",
        )
        self.assertTrue(should_process)
        duplicate, duplicate_should_process = create_or_get_web_resource(
            self.db, "https://example.com/vector-guide", resource.user_id, "URL Learner",
        )
        self.assertEqual(duplicate.id, resource.id)
        self.assertFalse(duplicate_should_process)

        class FakeRouter:
            async def load(self, url: str) -> WebDocument:
                return WebDocument(
                    title="Vector Search Architecture",
                    source_url="https://example.com/vector-guide",
                    units=[
                        ParsedUnit(
                            "Dense Retrieval uses vector embeddings and cosine similarity to retrieve candidates.",
                            "paragraph", ["Vector Search", "Dense Retrieval"],
                            {"source_url": "https://example.com/vector-guide", "section": "Vector Search > Dense Retrieval"},
                        ),
                        ParsedUnit(
                            "Reranking requires Dense Retrieval and then scores the retrieved candidates more precisely.",
                            "paragraph", ["Vector Search", "Reranking"],
                            {"source_url": "https://example.com/vector-guide", "section": "Vector Search > Reranking"},
                        ),
                    ],
                )

        original_hash = resource.content_hash
        await ingest_web_resource(self.db, resource, router=FakeRouter(), llm_provider=self.provider)
        self.assertEqual(resource.ingestion_status, "completed")
        self.assertEqual(resource.ingestion_attempts, 1)
        self.assertNotEqual(resource.content_hash, original_hash)
        self.assertEqual(resource.title, "Vector Search Architecture")
        units = list(self.db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
        self.assertTrue(units and all(unit.embedding is not None for unit in units))

        session, concepts = create_learning_session_for_resource(self.db, resource, resource.user_id)
        self.assertTrue(concepts)
        activity = self.db.scalar(select(LearningActivity).where(LearningActivity.session_id == session.id))
        self.assertEqual(activity.activity_metadata["source_type"], "web")
        quiz, questions = await generate_quiz(self.db, resource.user_id, session.id, 3, self.provider)
        self.assertTrue(all(question.grounding_sources for question in questions))
        self.assertTrue(all(
            source["source_url"] == "https://example.com/vector-guide"
            for question in questions for source in question.grounding_sources
        ))
        evaluations, _ = await submit_quiz(self.db, quiz, QuizSubmit(
            user_id=resource.user_id,
            answers=[AnswerInput(
                question_id=question.id,
                answer="Dense Retrieval uses embeddings and cosine similarity; Reranking then scores candidates.",
            ) for question in questions],
        ), self.provider)
        self.assertTrue(all(row["sources"] and row["sources"][0]["source_url"] for row in evaluations))

        retry_resource, _ = create_or_get_web_resource(
            self.db, "https://example.com/retry-lesson", resource.user_id, "URL Learner",
        )

        class RetryRouter:
            attempts = 0

            async def load(self, url: str) -> WebDocument:
                type(self).attempts += 1
                if type(self).attempts == 1:
                    raise WebIngestionError("temporary upstream failure", retryable=True)
                return WebDocument(
                    "Retry Lesson", url,
                    [ParsedUnit("Retry Policy uses exponential backoff for transient failures.", hierarchy=["Retry Policy"], metadata={"source_url": url})],
                )

        retry_settings = Settings(web_max_retries=2, web_retry_backoff_seconds=0)
        with patch("app.services.web_ingestion.get_settings", return_value=retry_settings):
            await process_web_resource_async(retry_resource.id, router_factory=RetryRouter)
        self.db.expire_all()
        retried = self.db.get(type(retry_resource), retry_resource.id)
        self.assertEqual(retried.ingestion_status, "completed")
        self.assertEqual(retried.ingestion_attempts, 2)

    def test_api_contract_is_exposed(self) -> None:
        paths = app.openapi()["paths"]
        expected = {
            "/api/v1/learning/sessions", "/api/v1/quiz/generate",
            "/api/v1/quiz/{quiz_id}/submit", "/api/v1/mastery",
            "/api/v1/memory", "/api/v1/review/today",
            "/api/v1/resources/pdf", "/api/v1/retrieval/search",
            "/api/v1/concept-graph",
            "/api/v1/resources/url", "/api/v1/resources/{resource_id}/retry",
        }
        self.assertTrue(expected.issubset(paths))

    def test_concept_display_alias_is_normalized(self) -> None:
        self.assertEqual(normalize_concept_name("RAG（检索增强生成）"), "rag")
        self.assertEqual(normalize_concept_name("Dependency Injection"), "dependency injection")

    def test_browser_cors_is_configured(self) -> None:
        cors = next(item for item in app.user_middleware if item.cls.__name__ == "CORSMiddleware")
        self.assertIn("http://localhost:3000", cors.kwargs["allow_origins"])
        self.assertIn("POST", cors.kwargs["allow_methods"])

    async def test_deepseek_json_request_contract(self) -> None:
        captured = {}

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"choices": [{"message": {"content": '{"concepts": []}'}}]}

        class FakeClient:
            def __init__(self, **kwargs) -> None:
                captured["timeout"] = kwargs["timeout"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args) -> None:
                return None

            async def post(self, url, headers, json):
                captured.update(url=url, headers=headers, payload=json)
                return FakeResponse()

        provider = DeepSeekProvider(Settings(deepseek_api_key="test-key"))
        with patch("app.llm.provider.httpx.AsyncClient", FakeClient):
            result = await provider.complete_json("system", "user")
        self.assertEqual(result, {"concepts": []})
        self.assertEqual(captured["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(captured["payload"]["model"], "deepseek-v4-flash")
        self.assertEqual(captured["payload"]["thinking"], {"type": "disabled"})
        self.assertEqual(captured["payload"]["response_format"], {"type": "json_object"})


if __name__ == "__main__":
    unittest.main()
