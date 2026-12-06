"""Set isolated test defaults before application modules cache settings or engines."""
import os
from pathlib import Path
import tempfile

_test_directory = tempfile.TemporaryDirectory(prefix='learnflow-tests-')
os.environ.update({
    'DATABASE_URL': f'sqlite+pysqlite:///{Path(_test_directory.name) / "test.db"}',
    'REDIS_URL': 'redis://localhost:6399/0',
    'DEEPSEEK_API_KEY': '',
    'AUTO_CREATE_TABLES': 'true',
    'RATE_LIMIT_ENABLED': 'false',
    'EMBEDDING_PROFILE': 'hashing',
})


def pytest_sessionfinish(session, exitstatus):
    from app.db.session import engine
    engine.dispose()
    _test_directory.cleanup()
