"""Score independently reviewed saved runs; never alters raw traces or dataset gold."""
import argparse
import json
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.evaluation.agent import summarize


def apply_annotations(rows, annotations):
    indexed={(r['case_id'],r.get('run_id')):r for r in rows if r.get('run_id')}
    seen=set()
    for annotation in annotations:
        key=(annotation['case_id'],annotation['run_id'])
        if key in seen or key not in indexed:
            raise ValueError('duplicate or unknown run-linked annotation')
        seen.add(key)
        supplied=[annotation.get(k) for k in ('task_success','human_grounding_support')]
        if any(v is not None and type(v) is not bool for v in supplied):
            raise ValueError('labels must be boolean or null')
        if any(v is not None for v in supplied):
            if not isinstance(annotation.get('reviewer'),str) or not annotation['reviewer'].strip():
                raise ValueError('independent reviewer identity is required')
        for field,value in zip(('task_success','human_grounding_support'),supplied):
            indexed[key]['scores'][field]=value
    return rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--results-dir',type=Path,required=True)
    p.add_argument('--annotations',type=Path,required=True)
    p.add_argument('--output-dir',type=Path,required=True)
    args=p.parse_args()
    if args.output_dir.resolve()==args.results_dir.resolve(): p.error('use a separate output directory')
    result=json.loads((args.results_dir/'summary.json').read_text())
    rows=[json.loads(line) for line in (args.results_dir/'cases.jsonl').read_text().splitlines()]
    labels=[json.loads(line) for line in args.annotations.read_text().splitlines() if line.strip()]
    rows=apply_annotations(rows,labels)
    prices=result['metadata']['prices']
    result['metrics']=summarize(rows,result['metadata']['mode'],(prices['input_per_million'],prices['output_per_million']))
    result['metadata']['annotation_count']=sum(any(a.get(k) is not None for k in ('task_success','human_grounding_support')) for a in labels)
    args.output_dir.mkdir(parents=True,exist_ok=True);os.chmod(args.output_dir,0o700)
    for name,content in [('summary.json',json.dumps(result,ensure_ascii=False,indent=2)+'\n'),
                         ('cases.jsonl',''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))]:
        path=args.output_dir/name;path.write_text(content);os.chmod(path,0o600)
    print(json.dumps({'metrics':result['metrics'],'annotation_count':result['metadata']['annotation_count']},indent=2))

if __name__=='__main__': main()
