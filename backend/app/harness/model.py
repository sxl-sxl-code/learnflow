from typing import Protocol


class ModelAdapter(Protocol):
    """DeepSeekProvider and mock models already implement this native-tool interface."""
    async def complete_tools(self, messages: list[dict], tools: list[dict], *,
                             max_tokens: int, temperature: float = 0) -> dict: ...
