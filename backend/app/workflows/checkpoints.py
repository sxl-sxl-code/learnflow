from contextlib import asynccontextmanager
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

# State contains JSON primitives only. No pickle fallback or arbitrary class loading.
memory_saver = InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=[]))


@asynccontextmanager
async def open_checkpointer(settings, *, setup=False):
    if settings.workflow_checkpointer == "memory":
        yield memory_saver
        return
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    url = settings.workflow_checkpoint_url or settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("Postgres checkpoint URL required")
    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        saver.serde = JsonPlusSerializer(allowed_msgpack_modules=[])
        if setup:
            await saver.setup()
        yield saver
