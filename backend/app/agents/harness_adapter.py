"""LearnFlow permissions and services are injected into the domain-free harness."""
import json
from app.agents.tools import REGISTRY
from app.harness.tools.registry import ToolRegistry, ToolSpec
from app.harness.tools.executor import ToolExecutor


class LocalToolAdapter:
    def __init__(self, dispatcher, name):
        self.dispatcher, self.name = dispatcher, name

    def validate(self, value):
        return self.dispatcher.validate(self.name, json.dumps(value))

    async def execute(self, value):
        return await self.dispatcher.execute(self.name, value)


class LearningExecutor(ToolExecutor):
    def __init__(self, dispatcher, settings, registry):
        super().__init__(registry, dispatcher.context, authorize=dispatcher.authorize,
                         verify_reference=dispatcher.verify_reference)
        self.local_dispatcher = dispatcher

    def owned(self, model, object_id):
        return self.local_dispatcher.owned(model, object_id)


def build_executor(dispatcher, settings, remote_registry=None, allowed_tools=None, personal_zotero=None):
    registry = ToolRegistry()
    for name, (model, description) in REGISTRY.items():
        if name in dispatcher.allowed:
            registry.register(ToolSpec(name, 'local', description, model.model_json_schema(),
                LocalToolAdapter(dispatcher, name), timeout_seconds=settings.agent_tool_timeout_seconds))
    # Never mutate the shared MCP registry or mix two libraries in one run.
    external = [spec for spec in remote_registry.tools.values()
                if not personal_zotero or spec.source != "zotero"] if remote_registry else []
    if personal_zotero:
        external.append(personal_zotero)
    for spec in external:
        if spec.owner_id == dispatcher.context.user_id and (allowed_tools is None or spec.name in allowed_tools):
            registry.register(spec)
    return LearningExecutor(dispatcher, settings, registry)
