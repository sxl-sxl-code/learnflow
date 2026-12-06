"""Aggregate planned runs without dropping failed or unexecuted denominators."""
from app.evaluation.agent_config import load_evaluation_config


def summarize(rows, config=None):
    config = config or load_evaluation_config()
    def group(items, category=None):
        metrics = {}
        for name in config.metrics:
            eligible = [r for r in items if config.policy(r['category']).metrics[name].enabled]
            if not eligible and category is not None and not config.policy(category).metrics[name].enabled:
                continue
            if not eligible and category is None and not any(config.policy(c).metrics[name].enabled for c in config.categories):
                continue
            measured = [r.get('evaluation', {}).get('metrics', {}).get(name, {}) for r in eligible]
            scores = [m['score'] for m in measured if m.get('score') is not None]
            metrics[name] = {'mean_score': sum(scores) / len(scores) if scores else None,
                             'measured': len(scores), 'planned': len(eligible),
                             'pass_rate': sum(bool(m.get('passed')) for m in measured) / len(eligible) if eligible else None}
        return {'planned': len(items), 'executed': sum(r['status'] == 'RUN' for r in items), 'metrics': metrics,
                'passed': sum(bool(r.get('evaluation', {}).get('passed')) for r in items),
                'pass_rate': sum(bool(r.get('evaluation', {}).get('passed')) for r in items) / len(items) if items else None,
                'metric_errors': sum(m.get('error') is not None for r in items for m in r.get('evaluation', {}).get('metrics', {}).values())}
    grouped = {category: group([r for r in rows if r['category'] == category], category) for category in config.categories}
    paired = []
    for row in rows:
        if row['variant'] == 'baseline' or not config.categories[row['category']].paired_prompts:
            continue
        baseline = next((b for b in rows if b['case_id'] == row['case_id'] and b['variant'] == 'baseline'), None)
        if baseline and baseline.get('evaluation', {}).get('passed'):
            paired.append(bool(row.get('evaluation', {}).get('passed')))
    return {'overall': group(rows), 'categories': grouped,
            'category_catalog': {name: {'label': rule.label or name, 'family': rule.family, 'description': rule.description}
                                 for name, rule in config.categories.items()},
            'families': {family: group([r for r in rows if config.categories[r['category']].family == family])
                         for family in sorted({rule.family for rule in config.categories.values()})},
            'variants': {v: group([r for r in rows if r['variant'] == v]) for v in sorted({r['variant'] for r in rows})},
            'robustness_retention': {'numerator': sum(paired), 'denominator': len(paired),
                                     'rate': sum(paired) / len(paired) if paired else None}}
