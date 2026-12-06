"""Re-embed stored text without downloading sources or changing content-unit IDs."""
from sqlalchemy import select

from app.models import ContentUnit, Resource, Domain
from app.retrieval.embedding import embedding_space


async def reindex_resource(db, resource, provider):
    units = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id).order_by(ContentUnit.id)))
    if not units:
        return 0
    # Finish all network/model work before mutating the resource's vectors.
    vectors = await provider.embed([unit.text for unit in units])
    if len(vectors) != len(units):
        raise ValueError('unexpected embedding count')
    for unit, vector in zip(units, vectors):
        unit.embedding = vector
        unit.unit_metadata = {**(unit.unit_metadata or {}), 'embedding_space': embedding_space(provider)}
    resource.resource_metadata = {**(resource.resource_metadata or {}), 'embedding_provider': embedding_space(provider)}
    db.flush()
    return len(units)


async def reindex(db, provider, *, resource_id=None, user_id=None):
    statement = select(Resource).order_by(Resource.id)
    if resource_id:
        statement = statement.where(Resource.id == resource_id)
    if user_id:
        statement = statement.where(Resource.user_id == user_id)
    resources = list(db.scalars(statement))
    counts = []
    for resource in resources:
        try:
            count = await reindex_resource(db, resource, provider)
            db.commit()
            counts.append({'resource_id': resource.id, 'units': count})
        except BaseException:
            db.rollback()
            raise
    return counts


async def reindex_existing_domains(db, provider):
    """Only rebuild already-present domain vectors; don't create unused historical data."""
    domains = list(db.scalars(select(Domain).where(Domain.centroid_embedding.is_not(None))))
    if not domains:
        return 0
    vectors = await provider.embed([f'{d.name} {d.description}'.strip() for d in domains])
    if len(vectors) != len(domains):
        raise ValueError('unexpected domain embedding count')
    for domain, vector in zip(domains, vectors):
        domain.centroid_embedding = vector
    db.commit()
    return len(domains)
