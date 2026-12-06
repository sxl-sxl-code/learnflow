"""Score independent labels against immutable saved answers, without rerunning an LLM."""
import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.evaluation.grounded import aggregate_metrics


def apply_annotations(cases, labels):
    known = set()
    for case in cases:
        support, coverage = [], []
        for question in case["questions"]:
            ident = question["annotation_id"]; known.add(ident)
            label = labels.get(ident, {})
            if label and label.get("answer_sha256") != question["answer_sha256"]:
                raise ValueError("annotation answer hash mismatch: " + ident)
            for key, values in (("evidence_support", support), ("concept_covered", coverage)):
                value = label.get(key)
                if value is not None and type(value) is not bool:
                    raise ValueError("labels must be boolean or null")
                if value is not None and not label.get("reviewer"):
                    raise ValueError("independent labels require a reviewer identifier")
                question[key] = value
                if value is not None: values.append(int(value))
        case.update(annotated_question_count=len(support), supported_question_count=sum(support),
            evidence_support=sum(support)/len(support) if support else None,
            coverage_annotation_count=len(coverage), covered_question_count=sum(coverage),
            actual_concept_coverage=sum(coverage)/len(coverage) if coverage else None)
    if set(labels)-known: raise ValueError("annotations reference unknown saved answers")
    return cases


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--input-dir",type=Path,default=Path("reports/evaluation/grounded_quiz"))
    parser.add_argument("--annotations",type=Path,required=True)
    parser.add_argument("--output-dir",type=Path,required=True)
    args=parser.parse_args()
    if args.input_dir.resolve()==args.output_dir.resolve(): parser.error("use a separate output directory to preserve original run artifacts")
    result=json.loads((args.input_dir/"results.json").read_text())
    cases=[json.loads(line) for line in (args.input_dir/"cases.jsonl").read_text().splitlines()]
    apply_annotations(cases,json.loads(args.annotations.read_text()))
    result["metrics"]=aggregate_metrics(cases)
    result["annotation_metadata"]={"timestamp":datetime.now(timezone.utc).isoformat(),
        "annotation_sha256":hashlib.sha256(args.annotations.read_bytes()).hexdigest(),"method":"independent human labels on saved answers; no regeneration"}
    args.output_dir.mkdir(parents=True,exist_ok=True)
    (args.output_dir/"results.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    (args.output_dir/"cases.jsonl").write_text(''.join(json.dumps(c,ensure_ascii=False)+'\n' for c in cases))
    with (args.output_dir/"metrics.csv").open('w',newline='') as out:
        writer=csv.DictWriter(out,fieldnames=list(result["metrics"][0]));writer.writeheader();writer.writerows(result["metrics"])
    lines=["# Independent annotation results", "", "Original execution artifacts were preserved; labels apply only to their saved answer hashes.", "",
           "| Config | Evidence support | Annotated questions | Actual concept coverage |", "|---|---|---|---|"]
    for row in result["metrics"]:
        lines.append(f"| {row['config']} | {row['evidence_support']} | {row['evidence_support_denominator']} | {row['actual_concept_coverage']} |")
    (args.output_dir/"report.md").write_text('\n'.join(lines)+'\n')
    print(args.output_dir)


if __name__=="__main__":main()
