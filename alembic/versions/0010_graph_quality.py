"""Add concept aliases and independently traceable relation evidence.

Exact duplicate relations are consolidated; concept IDs and learning records are untouched.
"""
from datetime import datetime
import uuid

from alembic import op
import sqlalchemy as sa

revision = '0010_graph_quality'
down_revision = '0009_flexible_embeddings'
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    schema = bind.scalar(sa.text('SELECT current_schema()')) if bind.dialect.name == 'postgresql' else None
    columns = {c['name'] for c in sa.inspect(bind).get_columns('concepts')}
    for name, kind, default in [('aliases', sa.JSON(), '[]'), ('category', sa.String(100), None),
                                ('concept_type', sa.String(50), None)]:
        if name not in columns:
            op.add_column('concepts', sa.Column(name, kind, nullable=default is None, server_default=default))
    columns = {c['name'] for c in sa.inspect(bind).get_columns('concept_relations')}
    for name, kind, default in [('extraction_method', sa.String(30), 'legacy'),
                                ('reliability_score', sa.Float(), '0'),
                                ('verification_status', sa.String(30), 'legacy_unverified')]:
        if name not in columns:
            op.add_column('concept_relations', sa.Column(name, kind, nullable=False, server_default=default))
    if 'concept_aliases' not in sa.inspect(bind).get_table_names(schema=schema):
        op.create_table('concept_aliases',
            sa.Column('id', sa.String(36), primary_key=True),
            sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('concept_id', sa.String(36), sa.ForeignKey('concepts.id', ondelete='CASCADE'), nullable=False),
            sa.Column('normalized_alias', sa.String(200), nullable=False),
            sa.UniqueConstraint('concept_id', 'normalized_alias', name='uq_concept_alias'))
        for key in ('user_id', 'concept_id', 'normalized_alias'):
            op.create_index(f'ix_concept_aliases_{key}', 'concept_aliases', [key])
    if 'concept_relation_evidence' not in sa.inspect(bind).get_table_names(schema=schema):
        op.create_table('concept_relation_evidence',
            sa.Column('id', sa.String(36), primary_key=True),
            sa.Column('relation_id', sa.String(36), sa.ForeignKey('concept_relations.id', ondelete='CASCADE'), nullable=False),
            sa.Column('resource_id', sa.String(36), sa.ForeignKey('resources.id', ondelete='CASCADE'), nullable=False),
            sa.Column('content_unit_id', sa.String(36), sa.ForeignKey('content_units.id', ondelete='CASCADE'), nullable=False),
            sa.Column('evidence_text', sa.Text(), nullable=False),
            sa.Column('extraction_method', sa.String(30), nullable=False),
            sa.Column('model_confidence', sa.Float(), nullable=True),
            sa.Column('semantic_support', sa.String(30), nullable=False),
            sa.Column('extraction_version', sa.String(50), nullable=False),
            sa.Column('fallback_reason', sa.String(80), nullable=True),
            sa.Column('legacy_relation_id', sa.String(36), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint('relation_id', 'content_unit_id', name='uq_relation_chunk_evidence'))
        for key in ('relation_id', 'resource_id', 'content_unit_id'):
            op.create_index(f'ix_concept_relation_evidence_{key}', 'concept_relation_evidence', [key])

    constraints = {c['name'] for c in sa.inspect(bind).get_unique_constraints('concept_relations')}
    # A fresh 0001 uses current metadata and already has the final constraints.
    if 'uq_concept_relation_evidence' in constraints:
        op.drop_constraint('uq_concept_relation_evidence', 'concept_relations', type_='unique')
    checks = {c['name'] for c in sa.inspect(bind).get_check_constraints('concept_relations')}
    if 'ck_concept_relation_type' in checks:
        op.drop_constraint('ck_concept_relation_type', 'concept_relations', type_='check')
    op.create_check_constraint('ck_concept_relation_type', 'concept_relations',
        "relation_type IN ('prerequisite_of','part_of','is_a','applies_to','related_to','similar_to')")
    for fk in sa.inspect(bind).get_foreign_keys('concept_relations'):
        key = fk['constrained_columns'][0]
        if key in ('evidence_resource_id', 'evidence_content_unit_id'):
            if fk['options'].get('ondelete') != 'SET NULL':
                op.drop_constraint(fk['name'], 'concept_relations', type_='foreignkey')
                op.create_foreign_key(fk['name'], 'concept_relations', fk['referred_table'], [key],
                                      fk['referred_columns'], ondelete='SET NULL')
    for key in ('evidence_resource_id', 'evidence_content_unit_id'):
        op.alter_column('concept_relations', key, existing_type=sa.String(36), nullable=True)

    metadata = sa.MetaData()
    relations = sa.Table('concept_relations', metadata, autoload_with=bind)
    evidence = sa.Table('concept_relation_evidence', metadata, autoload_with=bind)
    rows = bind.execute(sa.select(relations).order_by(relations.c.created_at, relations.c.id)).mappings().all()
    canonical, seen_evidence = {}, set()
    for row in rows:
        source, target = row['source_concept_id'], row['target_concept_id']
        if row['relation_type'] in ('related_to', 'similar_to'):
            source, target = sorted((source, target))
        key = (source, target, row['relation_type'])
        keeper = canonical.setdefault(key, row['id'])
        valid = bind.execute(sa.text(
            'SELECT cu.text FROM content_units cu JOIN resources r ON r.id=cu.resource_id '
            'JOIN concepts s ON s.id=:source JOIN concepts t ON t.id=:target '
            'WHERE cu.id=:unit AND r.id=:resource AND s.user_id=t.user_id AND s.user_id=r.user_id'),
            {'source': source, 'target': target, 'unit': row['evidence_content_unit_id'],
             'resource': row['evidence_resource_id']}).first()
        pair = (keeper, row['evidence_content_unit_id'])
        if valid and pair not in seen_evidence:
            exists = bind.scalar(sa.select(evidence.c.id).where(evidence.c.relation_id == keeper,
                                  evidence.c.content_unit_id == row['evidence_content_unit_id']))
            if not exists:
                bind.execute(evidence.insert().values(id=str(uuid.uuid4()), relation_id=keeper,
                    resource_id=row['evidence_resource_id'], content_unit_id=row['evidence_content_unit_id'],
                    evidence_text=valid[0][:360], extraction_method='legacy', model_confidence=row['confidence'],
                    semantic_support='not_assessed', extraction_version='legacy-backfill',
                    legacy_relation_id=row['id'], created_at=row['created_at'] or datetime.utcnow()))
            seen_evidence.add(pair)
        if keeper != row['id']:
            bind.execute(relations.delete().where(relations.c.id == row['id']))
        else:
            bind.execute(relations.update().where(relations.c.id == keeper).values(
                source_concept_id=source, target_concept_id=target))
    if 'uq_concept_relation_pair' not in constraints:
        op.create_unique_constraint('uq_concept_relation_pair', 'concept_relations',
                                    ['source_concept_id', 'target_concept_id', 'relation_type'])


def downgrade():
    raise RuntimeError('Graph evidence can have multiple sources. Restore a pre-migration backup rather than discard evidence or learning history.')
