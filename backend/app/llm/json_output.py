"""只兼容包住整个响应的 JSON 代码围栏；内部 JSON 与业务字段仍由调用方校验。"""
import re


_JSON_FENCE = re.compile(r'```(?:json)?[ \t]*\r?\n(?P<body>[\s\S]*?)\r?\n```[ \t]*', re.IGNORECASE)


def unwrap_json_fence(content: str) -> tuple[str, bool]:
    """允许 json/JSON 或无语言标记的完整围栏，不从解释文字中抽取 JSON。"""
    match = _JSON_FENCE.fullmatch(content.strip())
    return (match['body'].strip(), True) if match else (content, False)
