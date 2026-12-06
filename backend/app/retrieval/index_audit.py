"""检查全部历史向量的模型空间、维度和数值，供重建任务与正式评测共用。"""
import hashlib
import json
import math

from sqlalchemy import select, func

from app.models import ContentUnit, Resource, Domain
from app.retrieval.embedding import embedding_space


def audit_index(db, provider):
    """返回统计和 ready 标志；检查的是全库，不只检查本次评测所选的资源。"""
    space = embedding_space(provider)
    dimensions = provider.dimensions
    report = dict(expected_space=space, expected_dimensions=dimensions, chunks=0, vector_count=0,
                  missing_vectors=0, wrong_dimensions=0, wrong_spaces=0, invalid_vectors=0,
                  domain_vectors=0, invalid_domain_vectors=0, dimensions={}, invalid_chunk_ids=[],
                  resources=db.scalar(select(func.count(Resource.id))))
    report['expected_model'] = getattr(getattr(provider, 'settings', None), 'embedding_model', 'hashing')
    report['model_revision'] = getattr(getattr(provider, 'settings', None), 'embedding_revision', None)
    digest = hashlib.sha256()
    # 分批读取减少内存占用；语料指纹绑定 ID、原文和空间标记，不是向量数值的哈希。
    statement = select(ContentUnit).order_by(ContentUnit.id).execution_options(yield_per=128)
    for chunk in db.scalars(statement):
        report['chunks'] += 1
        metadata = chunk.unit_metadata or {}
        digest.update(json.dumps([chunk.id, chunk.resource_id, hashlib.sha256(chunk.text.encode()).hexdigest(),
                                  metadata.get('embedding_space')], ensure_ascii=False).encode())
        bad = False
        if chunk.embedding is None:
            report['missing_vectors'] += 1
            bad = True
        else:
            report['vector_count'] += 1
            values = list(chunk.embedding)
            size = str(len(values))
            report['dimensions'][size] = report['dimensions'].get(size, 0) + 1
            if len(values) != dimensions:
                report['wrong_dimensions'] += 1
                bad = True
            # 同样是 1024 维也可能来自不同模型，仅核对维度不足以保证可比较。
            if metadata.get('embedding_space') != space:
                report['wrong_spaces'] += 1
                bad = True
            norm = math.sqrt(sum(float(v) ** 2 for v in values))
            if not math.isfinite(norm) or abs(norm - 1) > 1e-3:
                report['invalid_vectors'] += 1
                bad = True
        if bad and len(report['invalid_chunk_ids']) < 20:
            report['invalid_chunk_ids'].append(chunk.id)
    for values in db.scalars(select(Domain.centroid_embedding).where(Domain.centroid_embedding.is_not(None))):
        report['domain_vectors'] += 1
        norm = math.sqrt(sum(float(v) ** 2 for v in values))
        if len(values) != dimensions or not math.isfinite(norm) or abs(norm-1) > 1e-3:
            report['invalid_domain_vectors'] += 1
    report['corpus_sha256'] = digest.hexdigest()
    report['ready'] = bool(report['chunks']) and not any(report[key] for key in (
        'missing_vectors', 'wrong_dimensions', 'wrong_spaces', 'invalid_vectors', 'invalid_domain_vectors'))
    return report


def require_ready_index(db, provider, *, model='BAAI/bge-m3', dimensions=1024):
    """正式调用前的门槛：必须是指定 BGE-M3 配置，且完整历史索引通过检查。"""
    settings = getattr(provider, 'settings', None)
    if (getattr(settings, 'embedding_model', None) != model or provider.dimensions != dimensions
            or getattr(settings, 'embedding_provider', None) != 'sentence-transformers'):
        raise ValueError(f'Formal evaluation requires {model} ({dimensions} dimensions); configure EMBEDDING_PROFILE=bge-m3')
    report = audit_index(db, provider)
    if not report['ready']:
        raise ValueError('History index is incomplete or mixed. Run python -m scripts.reindex_embeddings before formal evaluation. '
                         + json.dumps({k: report[k] for k in ('chunks', 'missing_vectors', 'wrong_dimensions', 'wrong_spaces', 'invalid_vectors', 'invalid_domain_vectors')}))
    return report
