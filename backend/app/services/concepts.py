from __future__ import annotations

import re

from app.llm.provider import DeepSeekProvider, LLMError


STOP_WORDS = {"今天", "主要", "学习", "了解", "掌握", "内容", "方面", "以及", "然后", "一个", "the", "and", "with"}


def _clean(name: str) -> str:
    return re.sub(r"^[\s#>*`'\"，。；：、]+|[\s#>*`'\"，。；：、]+$", "", name).strip()


def normalize_concept_name(name: str) -> str:
    """Collapse display-only trailing aliases such as `RAG（检索增强生成）`."""
    without_alias = re.sub(r"\s*[（(][^）)]{1,80}[）)]\s*$", "", name.strip())
    return re.sub(r"\s+", " ", without_alias).casefold()


def fallback_extract(text: str, limit: int = 8) -> list[dict]:
    candidates: list[str] = []
    candidates.extend(re.findall(r"`([^`]{2,60})`", text))
    candidates.extend(re.findall(r"\b[A-Z][A-Za-z0-9+.#-]*(?:\s+[A-Z][A-Za-z0-9+.#-]*){0,2}\b", text))
    for match in re.findall(r"(?:学了|学习了|包括|涉及|理解了|掌握了)[：:]?([^。！？\n]+)", text):
        candidates.extend(re.split(r"、|，|,|和|与|以及|/", match))
    candidates.extend(re.findall(r"^#{1,6}\s+(.+)$", text, re.MULTILINE))
    result: list[dict] = []
    seen: set[str] = set()
    for raw in candidates:
        name = _clean(re.split(r"(?:的区别|的原理|是什么|如何)", raw)[0])
        normalized = normalize_concept_name(name)
        if not (2 <= len(name) <= 80) or normalized in STOP_WORDS or normalized in seen:
            continue
        seen.add(normalized)
        result.append({"name": name, "description": f"从本次学习内容中识别出的知识点：{name}", "importance": 1.0})
        if len(result) >= limit:
            break
    if not result:
        first = _clean(re.split(r"[。！？\n]", text)[0])[:60]
        result.append({"name": first or "本次学习主题", "description": text[:240], "importance": 1.0})
    return result


async def extract_concepts(text: str, provider: DeepSeekProvider) -> list[dict]:
    if provider.enabled:
        try:
            data = await provider.complete_json(
                "你是学习内容知识点提取器。提取2到8个可独立复习的概念，避免宽泛主题。输出 json。",
                '输出格式：{"concepts":[{"name":"...","description":"...","importance":1.0}]}\n学习内容：\n' + text,
            )
            concepts = data.get("concepts", [])
            valid = [c for c in concepts if isinstance(c, dict) and c.get("name")]
            if valid:
                return valid[:8]
        except LLMError:
            pass
    return fallback_extract(text)
