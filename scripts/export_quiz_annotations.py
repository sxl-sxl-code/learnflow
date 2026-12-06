"""Export a blank answer-specific human annotation template; never auto-label support."""
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--input-dir", type=Path, default=Path("reports/evaluation/grounded_quiz"))
parser.add_argument("--output", type=Path, default=Path("reports/evaluation/grounded_quiz/annotation_template.json"))
args = parser.parse_args()
annotations = {}
for line in (args.input_dir / "cases.jsonl").read_text().splitlines():
    case = json.loads(line)
    for question in case["questions"]:
        annotations[question["annotation_id"]] = dict(answer_sha256=question["answer_sha256"],
            evidence_support=None, concept_covered=None, reviewer=None, notes="",
            question=question["prompt"], reference_answer=question["reference_answer"],
            gold_facts=case["gold_facts"], sources=question["sources"])
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(annotations, ensure_ascii=False, indent=2) + "\n")
print(f"Exported {len(annotations)} blank annotation records to {args.output}")
