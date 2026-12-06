import time
import tracemalloc
from sqlalchemy import select
from app.config.settings import Settings
from app.evaluation.common import arguments, evaluation_settings, summarize, write_results
from app.evaluation.fixtures import SnapshotClient, isolated_db, snapshot
from app.ingestion.github import GitHubAdapter
from app.llm.provider import DeepSeekProvider
from app.models import ContentUnit
from app.retrieval.embedding import HashingEmbeddingProvider
from app.services.concepts import fallback_extract
from app.services.github_ingestion import create_or_get_github_resource, ingest_github_resource


class CountingEmbedding(HashingEmbeddingProvider):
    def __init__(self): super().__init__(); self.vectors = 0; self.ms = 0; self.batches = []
    async def embed(self, texts):
        start = time.perf_counter(); vectors = await super().embed(texts)
        self.vectors += len(texts); self.batches.append(len(texts)); self.ms += (time.perf_counter() - start)*1000
        return vectors


class ExtractionProvider:
    enabled = True
    def __init__(self, inner=None): self.inner = inner; self.calls = 0; self.ms = 0
    async def complete_json(self, system, prompt):
        self.calls += 1; start = time.perf_counter()
        try:
            if self.inner: return await self.inner.complete_json(system, prompt)
            return {"concepts": fallback_extract(prompt)} if "知识点提取器" in system else {"relations": []}
        finally: self.ms += (time.perf_counter() - start)*1000


class TimedAdapter(GitHubAdapter):
    def __init__(self, snap, mode): super().__init__(SnapshotClient(snap), mode); self.ms = 0
    async def load_document(self, url):
        start = time.perf_counter()
        try: return await super().load_document(url)
        finally: self.ms += (time.perf_counter() - start)*1000


async def evaluate():
    args = arguments("incremental_index", "datasets/evaluation/github_snapshots_v1.json")
    settings = evaluation_settings(args)
    if args.live_llm and not settings.llm_configured: raise SystemExit("live extraction requires configured LLM")
    cases = []
    initial = args.dataset_data["files"]
    for repeat in range(args.runs):
        for scenario in args.dataset_data["scenarios"]:
            target = {**initial, **scenario["updates"]}
            for removed in scenario["removed"]: target.pop(removed)
            initial_mode = scenario.get("initial_mode", "deep_dive")
            target_mode = scenario.get("target_mode", "deep_dive")
            old = snapshot(initial, "initial")
            new = snapshot(target, "initial" if scenario["id"] in {"unchanged", "mode_switch"} else scenario["id"])
            for group in ("Full", "Incremental"):
                with isolated_db() as db:
                    resource, _ = create_or_get_github_resource(db, "https://github.com/fixture/learning", None, "Benchmark", mode=initial_mode)
                    await ingest_github_resource(db, resource, TimedAdapter(old, initial_mode), ExtractionProvider(DeepSeekProvider(settings) if args.live_llm else None), CountingEmbedding())
                    old_units = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
                    old_ids = {u.id for u in old_units}
                    old_manifest = resource.resource_metadata["file_manifest"]
                    metadata = dict(resource.resource_metadata)
                    metadata.update(mode=target_mode, force_full_index=group == "Full" or initial_mode != target_mode)
                    resource.resource_metadata = metadata; db.commit()
                    adapter, embedder = TimedAdapter(new, target_mode), CountingEmbedding()
                    provider = ExtractionProvider(DeepSeekProvider(settings) if args.live_llm else None)
                    tracemalloc.start(); started = time.perf_counter()
                    await ingest_github_resource(db, resource, adapter, provider, embedder)
                    elapsed = (time.perf_counter() - started)*1000
                    _, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()
                    units = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
                    new_manifest = resource.resource_metadata["file_manifest"]
                    unchanged = {p for p in old_manifest.keys() & new_manifest.keys() if old_manifest[p] == new_manifest[p]}
                    unchanged_ids = {u.id for u in old_units if u.unit_metadata["path"] in unchanged}
                    current_ids = {u.id for u in units}
                    reindexed_paths = {u.unit_metadata["path"] for u in units if u.id not in old_ids}
                    cases.append(dict(config=group, scenario=scenario["id"], run=repeat, initial_mode=initial_mode, target_mode=target_mode,
                        initial_snapshot=old.commit_sha, target_snapshot=new.commit_sha, total_files=len(new_manifest),
                        changed_files=sum(old_manifest.get(p) != sha for p, sha in new_manifest.items()),
                        removed_files=len(old_manifest.keys() - new_manifest.keys()), reindexed_files=len(reindexed_paths),
                        rebuilt_units=len(current_ids-old_ids), embedding_calls=embedder.vectors,
                        embedding_batches=len(embedder.batches), content_embedding_vectors=embedder.batches[0] if embedder.batches else 0,
                        concept_embedding_vectors=sum(embedder.batches[1:]), llm_extraction_calls=provider.calls,
                        latency_ms=elapsed, parse_ms=adapter.ms, embedding_ms=embedder.ms, llm_extraction_ms=provider.ms,
                        file_download_ms=None, peak_python_bytes=peak,
                        id_preservation=len(unchanged_ids & current_ids)/len(unchanged_ids) if unchanged_ids else None,
                        unchanged_unit_denominator=len(unchanged_ids)))
    pairs = {}
    for row in cases: pairs.setdefault((row["scenario"], row["run"]), {})[row["config"]] = row
    for pair in pairs.values():
        full, inc = pair["Full"], pair["Incremental"]
        for key in ("embedding_calls", "rebuilt_units", "latency_ms"):
            inc[key + "_reduction"] = 1-inc[key]/full[key] if full[key] else None
    keys = ["total_files", "changed_files", "removed_files", "reindexed_files", "rebuilt_units", "embedding_calls", "content_embedding_vectors",
            "concept_embedding_vectors", "llm_extraction_calls", "latency_ms", "parse_ms", "embedding_ms", "llm_extraction_ms", "file_download_ms", "peak_python_bytes", "id_preservation",
            "embedding_calls_reduction", "rebuilt_units_reduction", "latency_ms_reduction"]
    write_results(args, "incremental_index", cases, summarize(cases, keys), {
        "embedding_calls": "number of recomputed vectors, including content-unit and concept vectors; batches recorded separately",
        "rebuilt_units": "target ContentUnit IDs absent from identical initial state",
        "id_preservation": "unchanged initial ContentUnit IDs retained / unchanged initial ContentUnits by blob manifest",
        "changed_files": "target manifest paths with new/different hash; removed files separate; mode switch can force rebuilding unchanged files",
        "file_download_ms": "N/A; fixed local snapshot, no HTTP downloads measured",
        "parse_ms": "adapter wall time loading/filtering fixed in-memory snapshot and parsing all included files",
        "llm_extraction_ms": "concept/relation provider call time, mock unless --live-llm; actual service calls counted",
        "reductions": "1 - incremental/full within the same scenario and repetition, then macro averaged",
        "peak_python_bytes": "tracemalloc peak allocations during target indexing, not process RSS",
    }, ["Eight fixed snapshot scenarios; every Full/Incremental pair builds a separate identical initial index; fixture setup excluded from target timings.",
        "Hashing embeddings and mock concept extraction measure computation counts and local costs, not transformer inference speedup.",
        "Current GitHub adapter fetches/parses a full snapshot before commit/manifest reuse; incremental indexing does not currently eliminate file download/parsing work.",
        "Mode switching intentionally forces full indexing; unchanged unit IDs are not preserved in that scenario.",
        "Final concept descriptions/relations may differ after incremental extraction over changed files; this benchmark measures index operations, not knowledge-graph semantic equivalence."])
