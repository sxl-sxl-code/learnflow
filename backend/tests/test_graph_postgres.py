"""Requires an explicitly selected disposable database; never reads DATABASE_URL."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import os
from pathlib import Path
import threading
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.models import Concept, ConceptAlias, ConceptRelation, ConceptRelationEvidence, ContentUnit, Resource, User
from app.retrieval.embedding import HashingEmbeddingProvider
from app.services.concept_normalization import resolve_concepts
from app.services.concept_graph import build_concept_graph
from app.services.relations import extract_and_store_concept_relations

URL = os.environ.get('LEARNFLOW_TEST_POSTGRES_URL')
pytestmark = pytest.mark.skipif(not URL, reason='requires dedicated LEARNFLOW_TEST_POSTGRES_URL')


def engine():
    assert URL.rsplit('/', 1)[-1].split('?', 1)[0].startswith('learnflow_eval')
    return create_engine(URL)


class Disabled:
    enabled = False


def test_existing_v0009_graph_upgrades_without_losing_evidence_or_learning_state():
    db_engine = engine()
    schema = 'graph_migration_' + uuid.uuid4().hex
    with db_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA {schema}'))
        conn.execute(text(f'SET LOCAL search_path TO {schema}'))
        conn.execute(text('''
            CREATE TABLE users (id varchar(36) PRIMARY KEY);
            CREATE TABLE concepts (id varchar(36) PRIMARY KEY, user_id varchar(36) NOT NULL REFERENCES users(id),
                name varchar(200) NOT NULL, normalized_name varchar(200) NOT NULL,
                description text NOT NULL DEFAULT '', importance float NOT NULL DEFAULT 1,
                domain_hint varchar(100), created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
                CONSTRAINT uq_concept_user_normalized_name UNIQUE(user_id,normalized_name));
            CREATE TABLE resources (id varchar(36) PRIMARY KEY, user_id varchar(36) NOT NULL REFERENCES users(id));
            CREATE TABLE content_units (id varchar(36) PRIMARY KEY, resource_id varchar(36) NOT NULL REFERENCES resources(id) ON DELETE CASCADE, text text NOT NULL);
            CREATE TABLE concept_relations (id varchar(36) PRIMARY KEY,
                source_concept_id varchar(36) NOT NULL REFERENCES concepts(id), target_concept_id varchar(36) NOT NULL REFERENCES concepts(id),
                relation_type varchar(30) NOT NULL, confidence float NOT NULL,
                evidence_resource_id varchar(36) NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
                evidence_content_unit_id varchar(36) NOT NULL REFERENCES content_units(id) ON DELETE CASCADE,
                created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
                CONSTRAINT uq_concept_relation_evidence UNIQUE(source_concept_id,target_concept_id,relation_type,evidence_resource_id),
                CONSTRAINT ck_concept_relation_type CHECK(relation_type IN ('prerequisite_of','part_of','related_to','similar_to')),
                CONSTRAINT ck_concept_relation_distinct CHECK(source_concept_id <> target_concept_id),
                CONSTRAINT ck_concept_relation_confidence CHECK(confidence >= 0 AND confidence <= 1));
            CREATE TABLE mastery (id varchar(36) PRIMARY KEY, concept_id varchar(36), score float, correct_count integer);
            CREATE TABLE memories (id varchar(36) PRIMARY KEY, concept_id varchar(36), summary text);
            INSERT INTO users VALUES ('owner');
            INSERT INTO concepts(id,user_id,name,normalized_name) VALUES ('a','owner','BFS','bfs'),('b','owner','DFS','dfs');
            INSERT INTO resources VALUES ('doc1','owner'),('doc2','owner');
            INSERT INTO content_units VALUES ('chunk1','doc1','BFS and DFS.'),('chunk2','doc2','DFS and BFS.');
            INSERT INTO concept_relations(id,source_concept_id,target_concept_id,relation_type,confidence,evidence_resource_id,evidence_content_unit_id)
                VALUES ('rel1','a','b','related_to',0.8,'doc1','chunk1'),('rel2','b','a','related_to',0.9,'doc2','chunk2');
            INSERT INTO mastery VALUES ('mastery-a','a',0.82,7);
            INSERT INTO memories VALUES ('memory-a','a','Keep original learning state');
        '''))
        module_path = Path(__file__).resolve().parents[2] / 'alembic/versions/0010_graph_quality.py'
        spec = importlib.util.spec_from_file_location('graph_migration', module_path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        assert conn.scalar(text('SELECT count(*) FROM concept_relations')) == 1
        assert conn.scalar(text('SELECT count(*) FROM concept_relation_evidence')) == 2
        assert set(conn.execute(text('SELECT legacy_relation_id FROM concept_relation_evidence')).scalars()) == {'rel1', 'rel2'}
        assert conn.execute(text('SELECT score,correct_count FROM mastery')).one() == (.82, 7)
        assert conn.scalar(text('SELECT summary FROM memories')) == 'Keep original learning state'
        assert set(conn.execute(text('SELECT id FROM concepts')).scalars()) == {'a', 'b'}
        conn.execute(text("DELETE FROM content_units WHERE id='chunk1'"))
        assert conn.scalar(text('SELECT count(*) FROM concept_relations')) == 1
        assert conn.scalar(text('SELECT count(*) FROM concept_relation_evidence')) == 1
        assert conn.scalar(text('SELECT evidence_content_unit_id FROM concept_relations')) is None
        # Remove only this test-created schema and its synthetic data.
        conn.execute(text('SET LOCAL search_path TO public'))
        conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))
    db_engine.dispose()


def test_concurrent_alias_import_and_relation_evidence_are_unique():
    db_engine = engine()
    with Session(db_engine) as db:
        owner = User(display_name='Concurrent graph fixture')
        db.add(owner); db.flush()
        resource = Resource(user_id=owner.id, source_type='text', title='Concurrent fixture', content_hash='concurrent-' + uuid.uuid4().hex)
        db.add(resource); db.flush()
        unit = ContentUnit(resource_id=resource.id, text='BFS and DFS are searches.')
        db.add(unit); db.commit()
        uid, rid, unit_id = owner.id, resource.id, unit.id
    barrier = threading.Barrier(2)
    def import_alias(name):
        with Session(db_engine) as db:
            barrier.wait(timeout=10)
            result = asyncio.run(resolve_concepts(db, uid, [{'name': name, 'category':'算法'}], 'BFS 即广度优先搜索。', Disabled(), HashingEmbeddingProvider()))
            ident = result[0].id
            db.commit()
            return ident
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(import_alias, ['BFS', '广度优先搜索']))
    assert ids[0] == ids[1]
    with Session(db_engine) as db:
        assert db.scalar(select(func.count(Concept.id)).where(Concept.user_id == uid)) == 1
        assert db.scalar(select(func.count(ConceptAlias.id)).where(ConceptAlias.user_id == uid)) >= 3
        asyncio.run(resolve_concepts(db, uid, [{'name':'DFS', 'category':'算法'}], 'DFS', Disabled(), HashingEmbeddingProvider()))
        db.commit()
    barrier.reset()
    def import_relation(_):
        with Session(db_engine) as db:
            barrier.wait(timeout=10)
            resource, unit = db.get(Resource, rid), db.get(ContentUnit, unit_id)
            concepts = list(db.scalars(select(Concept).where(Concept.user_id == uid)))
            rows = asyncio.run(extract_and_store_concept_relations(db, resource, concepts, [unit], Disabled()))
            db.commit()
            return rows[0].id
    with ThreadPoolExecutor(max_workers=2) as pool:
        relations = list(pool.map(import_relation, [0, 1]))
    assert relations[0] == relations[1]
    with Session(db_engine) as db:
        assert db.scalar(select(func.count(ConceptRelationEvidence.id)).where(ConceptRelationEvidence.relation_id == relations[0])) == 1
        from app.models import ResourceConcept
        for concept in db.scalars(select(Concept).where(Concept.user_id == uid)):
            db.add(ResourceConcept(resource_id=rid, concept_id=concept.id))
        db.flush()
        assert len(build_concept_graph(db, uid)['edges']) == 1
        db.delete(db.get(User, uid)); db.commit()
    db_engine.dispose()
