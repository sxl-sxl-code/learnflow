from __future__ import annotations

import logging
from pathlib import Path
import re

from pydantic import ValidationError
from app.config.settings import get_settings
from app.llm.provider import DeepSeekProvider, LLMError
from app.services.graph_quality import ConceptExtraction, entity_valid, known_aliases, normalize_name

logger = logging.getLogger(__name__)
STOP_WORDS = {'今天', '主要', '学习', '了解', '掌握', '内容', '方面', '以及', '然后', '一个', 'the', 'and', 'with'}
PROMPT = (Path(__file__).resolve().parents[1] / 'agents/prompts/concept_extraction.txt').read_text()


def _clean(name: str) -> str:
    return re.sub(r'^[\s#>*`\'"，。；：、]+|[\s#>*`\'"，。；：、]+$', '', name).strip()


def normalize_concept_name(name: str) -> str:
    return normalize_name(name)


def fallback_extract(text: str, limit: int = 8) -> list[dict]:
    prose = re.sub(r'```[\s\S]*?```', '', text)
    candidates = re.findall(r'`([^`\n]{1,80})`', prose)
    candidates += re.findall(r'\b[A-Z][A-Za-z0-9+.#-]*(?:\s+[A-Z][A-Za-z0-9+.#-]*){0,2}\b', prose)
    for match in re.findall(r'(?:学了|学习了|包括|涉及|理解了|掌握了)[：:]?([^。！？\n]+)', prose):
        candidates += re.split(r'、|，|,|和|与|以及|/', match)
    candidates += re.findall(r'^#{1,6}\s+(.+)$', prose, re.MULTILINE)
    result, seen = [], set()
    for raw in candidates:
        name = _clean(re.split(r'(?:的区别|的原理|是什么|如何)', raw)[0])
        normalized = normalize_name(name)
        if normalized in STOP_WORDS or normalized in seen or not entity_valid(name, text):
            continue
        seen.add(normalized)
        sentences = [line.strip() for line in prose.splitlines() if name.casefold() in line.casefold()]
        result.append({'name': name, 'description': (sentences[0] if sentences else '')[:500],
                       'importance': 1.0, 'aliases': known_aliases(name), 'category': None,
                       'concept_type': None, 'extraction_method': 'rule_based'})
        if len(result) >= limit:
            break
    return result


async def extract_concepts(text: str, provider: DeepSeekProvider) -> list[dict]:
    cfg = get_settings()
    reason = 'provider_disabled'
    if provider.enabled:
        for _ in range(cfg.graph_extraction_attempts):
            try:
                output = ConceptExtraction.model_validate(await provider.complete_json(PROMPT, text[:50000]))
                # A valid empty response means insufficient material, not an extraction failure.
                return [dict(item.model_dump(), extraction_method='llm_extracted')
                        for item in output.concepts[:cfg.graph_max_concepts] if entity_valid(item.name, text)]
            except (LLMError, ValidationError, ValueError, TypeError):
                reason = 'invalid_output_or_provider_failure'
    logger.info('graph_concept_fallback', extra={'fallback_reason': reason})
    return [dict(item, fallback_reason=reason) for item in fallback_extract(text, cfg.graph_max_concepts)]
