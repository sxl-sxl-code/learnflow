"""Allow real model dimensions without dropping existing embeddings."""
from alembic import op
import sqlalchemy as sa

revision = '0009_flexible_embeddings'
down_revision = '0008_agent_runs'
branch_labels = depends_on = None

# Versioned migration constants must not depend on a mutable runtime configuration.
INDEX_DIMENSIONS = (512, 768, 1024, 1536)


def upgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    op.execute('DROP INDEX IF EXISTS ix_content_units_embedding_hnsw')
    op.execute('ALTER TABLE content_units ALTER COLUMN embedding TYPE vector USING embedding::vector')
    op.execute('ALTER TABLE domains ALTER COLUMN centroid_embedding TYPE vector USING centroid_embedding::vector')
    for dimensions in INDEX_DIMENSIONS:
        op.execute(f'CREATE INDEX IF NOT EXISTS ix_content_units_embedding_hnsw_{dimensions} '
                   f'ON content_units USING hnsw ((embedding::vector({dimensions})) vector_cosine_ops) '
                   f'WHERE vector_dims(embedding) = {dimensions}')


def downgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    for table, column in (('content_units', 'embedding'), ('domains', 'centroid_embedding')):
        if op.get_bind().scalar(sa.text(f'SELECT count(*) FROM {table} WHERE {column} IS NOT NULL AND vector_dims({column}) <> 1536')):
            raise RuntimeError('Reindex all non-null vectors to 1536 dimensions before downgrading; no vectors were deleted')
    for dimensions in INDEX_DIMENSIONS:
        op.execute(f'DROP INDEX IF EXISTS ix_content_units_embedding_hnsw_{dimensions}')
    op.execute('ALTER TABLE content_units ALTER COLUMN embedding TYPE vector(1536) USING embedding::vector(1536)')
    op.execute('ALTER TABLE domains ALTER COLUMN centroid_embedding TYPE vector(1536) USING centroid_embedding::vector(1536)')
    op.execute('CREATE INDEX ix_content_units_embedding_hnsw ON content_units USING hnsw (embedding vector_cosine_ops)')
