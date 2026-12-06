from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any

import httpx

from app.config.settings import Settings, get_settings
from app.llm.diagnostics import response_diagnostics


class LLMError(RuntimeError):
    def __init__(self, message: str, error_type: str = "llm_error", diagnostics: dict | None = None):
        super().__init__(message)
        self.error_type = error_type
        self.diagnostics = diagnostics or {}


# Runtime-only carriers. Only validated numeric usage is copied to telemetry/logs.
llm_observation: ContextVar[dict | None] = ContextVar("llm_observation", default=None)
llm_options: ContextVar[dict | None] = ContextVar("llm_options", default=None)


def http_error_type(status_code: int) -> str:
    if status_code == 402:
        return 'payment_required'
    if status_code == 429:
        return 'rate_limit'
    return 'http_5xx' if status_code >= 500 else 'http_error'


class DeepSeekProvider:
    """Small DeepSeek client using its OpenAI-compatible chat API."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def enabled(self) -> bool:
        return self.settings.llm_configured

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        if not self.settings.deepseek_api_key:
            raise LLMError("DEEPSEEK_API_KEY is not configured")
        options = llm_options.get() or {}
        observation = llm_observation.get()
        payload = {
            "model": self.settings.deepseek_model,
            "messages": [
                {"role": "system", "content": f"{system_prompt}\nReturn valid json only."},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": options.get("max_tokens", 4096),
            "stream": False,
        }
        if "temperature" in options:
            payload["temperature"] = options["temperature"]
        headers = {"Authorization": f"Bearer {self.settings.deepseek_api_key}"}
        url = f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=payload)
                response.raise_for_status()
            response_data = response.json()
            if not isinstance(response_data, dict):
                raise LLMError('DeepSeek response is not an object', 'invalid_json')
            if observation is not None:
                usage = response_data.get("usage") or {}
                usage = usage if isinstance(usage, dict) else {}
                observation.update(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"))
            content = response_data["choices"][0]["message"]["content"]
            if not content:
                raise LLMError("DeepSeek returned empty content")
            data = json.loads(content)
            if not isinstance(data, dict):
                raise LLMError("DeepSeek returned a non-object", "invalid_json")
            return data
        except httpx.TimeoutException as exc:
            raise LLMError("DeepSeek request timed out", "timeout") from exc
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise LLMError("DeepSeek HTTP request failed", http_error_type(code), {'http_status': code}) from None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise LLMError("DeepSeek response failed validation", "invalid_json" if isinstance(exc, json.JSONDecodeError) else "llm_error") from exc

    async def complete_tools(self, messages: list[dict], tools: list[dict], *, max_tokens: int,
                             temperature: float = 0) -> dict:
        """Native function calling. Never falls back to local content or executes tools."""
        if not self.enabled:
            raise LLMError('Agent requires a configured DeepSeek provider', 'provider_not_configured')
        # Empty optional tool_calls on a historical final assistant message is rejected by
        # DeepSeek (HTTP 400), whereas omitting it is valid multi-round chat history.
        wire_messages = [{k:v for k,v in m.items() if not (k == 'tool_calls' and not v)} for m in messages]
        payload = dict(model=self.settings.deepseek_model, messages=wire_messages, tools=tools,
                       tool_choice='auto', thinking={'type': 'disabled'}, max_tokens=max_tokens,
                       temperature=temperature, stream=False)
        if self.settings.agent_json_mode:
            payload['response_format'] = {'type': 'json_object'}
            # JSON Mode 仍要求上下文明确提到 JSON；原生工具调用继续走 tool_calls。
            format_note = ('When responding with assistant text instead of native tool calls, '
                           'return one valid JSON object without markdown fences or surrounding commentary. '
                           'Use native tool_calls when calling tools.')
            if wire_messages and wire_messages[0].get('role') == 'system':
                wire_messages[0]['content'] += '\n' + format_note
            else:
                wire_messages.insert(0, {'role': 'system', 'content': format_note})
        if not tools:
            payload.pop('tools')
            payload.pop('tool_choice')
        stage = 'request'
        content = None
        try:
            async with httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client:
                response = await client.post(f'{self.settings.deepseek_base_url.rstrip("/")}/chat/completions',
                    headers={'Authorization': f'Bearer {self.settings.deepseek_api_key}'}, json=payload)
                response.raise_for_status()
            stage = 'response_json'
            data = response.json()
            if not isinstance(data, dict):
                raise LLMError('Invalid agent model response', 'invalid_response', {'response_stage':stage})
            usage = data.get('usage') or {}
            usage = usage if isinstance(usage, dict) else {}
            observation = llm_observation.get()
            if observation is not None:
                observation.update(input_tokens=usage.get('prompt_tokens'), output_tokens=usage.get('completion_tokens'))
            stage = 'finish_reason'
            content = data['choices'][0].get('message', {}).get('content')
            if data['choices'][0].get('finish_reason') not in {'stop', 'tool_calls'}:
                reason = data['choices'][0].get('finish_reason')
                raise LLMError('Incomplete agent response', 'invalid_response',
                    response_diagnostics(stage, content, finish_reason=reason if reason in {'length','content_filter','insufficient_system_resource'} else 'other'))
            from app.harness.contracts import AssistantMessage
            from pydantic import ValidationError
            stage = 'assistant_schema'
            try:
                raw = dict(data['choices'][0]['message'])
                if raw.get('tool_calls') is None:
                    raw.pop('tool_calls', None)
                elif isinstance(raw.get('tool_calls'), list):
                    # DeepSeek can include a transport position even in non-streaming responses.
                    raw['tool_calls'] = [{k:v for k,v in call.items() if k != 'index'}
                                         if isinstance(call, dict) else call for call in raw['tool_calls']]
                message = AssistantMessage.model_validate(raw)
            except ValidationError as exc:
                # Paths/types only; never provider text, input values, or exception repr.
                raise LLMError('Invalid agent response schema', 'invalid_response',
                    response_diagnostics(stage, content, exc)) from None
            if not message.tool_calls and not (message.content or '').strip():
                raise LLMError('Empty agent final content', 'invalid_response',
                    response_diagnostics('final_content', content or '', validation_error_types=['empty_content']))
            counts = [usage.get('prompt_tokens'), usage.get('completion_tokens')]
            if any(type(v) is not int or v < 0 for v in counts):
                usage = {}
            return {'message': message.model_dump(exclude_none=True), 'usage': {
                'input_tokens': usage.get('prompt_tokens'), 'output_tokens': usage.get('completion_tokens')}}
        except httpx.TimeoutException:
            raise LLMError('Agent model request timed out', 'timeout') from None
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise LLMError('Agent model HTTP failure', http_error_type(code), {'http_status':code}) from None
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError('Invalid agent model response', 'invalid_response',
                response_diagnostics(stage, content, exc)) from None
