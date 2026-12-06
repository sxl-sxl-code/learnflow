import random
import time
from types import SimpleNamespace
from app.evaluation.common import arguments, summarize, write_results
from app.services.planning import rank_concepts


async def evaluate():
    args = arguments("adaptive_planning", "datasets/evaluation/adaptive_profiles_v1.json")
    if args.live_llm: raise SystemExit("Planning has no LLM calls; use --offline for synthetic profiles")
    data, cases = args.dataset_data, []
    concepts = [SimpleNamespace(**c) for c in data["concepts"]]
    prerequisites = {a for a, _ in data["edges"]}
    k, rounds = args.config_data.get("k", 3), args.config_data.get("rounds", 4)
    if not 1 <= k <= len(concepts) or rounds < 1: raise ValueError("invalid k/rounds")
    for repeat in range(args.runs):
        for profile in data["profiles"]:
            for strategy in ("fixed", "random", "mastery", "graph"):
                mastery = dict(profile["mastery"]); seen = set()
                rng = random.Random(args.seed + repeat)
                for round_id in range(rounds):
                    weak = {c.id for c in concepts if mastery[c.id] < .5}
                    important = {c.id for c in concepts if c.importance >= .8 and c.id in weak}
                    weak_prereqs = weak & prerequisites
                    start = time.perf_counter()
                    if strategy == "random":
                        chosen = rng.sample(concepts, k)
                    else:
                        chosen = rank_concepts(concepts, mastery, prerequisites, strategy)[:k]
                    elapsed = (time.perf_counter() - start)*1000
                    ids = {c.id for c in chosen}
                    # Independent, predeclared target dependencies. Selection is only a plan, not proof of mastery.
                    goals = data["goals"]
                    complete = sum(all(mastery[source] >= .5 or source in ids for source, target in data["edges"] if target == goal) for goal in goals)
                    cases.append(dict(config=strategy, profile_id=profile["id"], run=repeat, round=round_id,
                        selected=sorted(ids), mastery_before=mastery.copy(), weak_hit_at_k=len(ids & weak)/k,
                        important_weak_coverage=len(ids & important)/len(important) if important else None,
                        prerequisite_coverage=len(ids & weak_prereqs)/len(weak_prereqs) if weak_prereqs else None,
                        diversity=len(ids - seen)/k, repeated_concept_rate=len(ids & seen)/k if round_id else None,
                        dependency_plan_completion=complete/len(goals), latency_ms=elapsed))
                    seen |= ids
                    for ident in ids: mastery[ident] = min(1, mastery[ident] + .15)
    write_results(args, "adaptive_planning", cases, summarize(cases, ["weak_hit_at_k", "important_weak_coverage", "prerequisite_coverage", "diversity", "repeated_concept_rate", "dependency_plan_completion", "latency_ms"]), {
        "weak_hit_at_k": "selected concepts with mastery < 0.5 / K",
        "important_weak_coverage": "selected important weak concepts / all important weak concepts; importance >= 0.8; N/A when empty",
        "prerequisite_coverage": "selected weak prerequisite source concepts / all weak prerequisite source concepts",
        "diversity": "previously unseen selected concepts / K; rounds share a synthetic profile",
        "repeated_concept_rate": "previously selected concepts selected again / K; first round excluded",
        "dependency_plan_completion": "predeclared goals whose immediate prerequisites are mastered or in this selection / all predeclared goals",
        "latency_ms": "selection policy computation only, not DB/LLM latency",
    }, ["Six manually designed profiles on the same concept graph; weak and importance metrics are aligned with the strategy by construction.",
        "Projected dependency plan completion is an independent teaching objective; selected concepts are not assumed to have been learned.",
        "Multi-round mastery increment (+0.15) is synthetic and identical across policies. It does not model human learning or retention.",
        "No longitudinal user study or claim of real learning efficiency improvement."])
