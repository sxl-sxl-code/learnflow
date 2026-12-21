"""Read-only, user-bound Zotero Web API search for the research assistant."""
import json

import httpx

from app.harness.exceptions import ToolError
from app.harness.tools.mcp.schema import SUSPICIOUS, validate_arguments
from app.harness.tools.registry import ToolSpec, fingerprint
from app.services.integrations import decrypt

SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string", "maxLength": 200,
                             "description": "Title, author or year. Leave empty for recent items."}},
    "additionalProperties": False,
}


async def items(client, library_id, secret, query="", limit=5):
    response = await client.get(
        f"https://api.zotero.org/users/{library_id}/items/top",
        headers={"Zotero-API-Version": "3", "Zotero-API-Key": secret},
        params={"limit": limit, "sort": "dateAdded", "direction": "desc", "q": query},
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, list):
        raise ValueError
    return result


class ZoteroSearch:
    def __init__(self, library_id, secret):
        self.library_id = library_id
        self.secret = secret

    def validate(self, value):
        return validate_arguments(SCHEMA, value)

    async def execute(self, value):
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                results = await items(client, self.library_id, self.secret, value.get("query", ""))
            rows = []
            for item in results[:5]:
                data = item["data"]
                if not data.get("title") or data.get("itemType") in {"note", "attachment", "annotation"}:
                    continue
                details = {field: str(data.get(field) or "")[:size] for field, size in (
                    ("title", 300), ("date", 60), ("publicationTitle", 150), ("DOI", 150),
                    ("abstractNote", 1200),
                )}
                details["author"] = str(item.get("meta", {}).get("creatorSummary") or "")[:200]
                content = json.dumps(details, ensure_ascii=False)
                rows.append(dict(
                    title=details["title"], source_type="zotero", content=content,
                    request_locator={"item_key": item["key"]}, untrusted=True,
                    suspicious_instructions=bool(SUSPICIOUS.search(content)), evidence_kind="tool_return",
                ))
            return rows
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            code = {401: "mcp_auth_failed", 403: "mcp_auth_failed", 429: "mcp_rate_limit"}
            raise ToolError(code.get(status, "mcp_tool_error")) from None
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            raise ToolError("mcp_tool_error") from None


def search_tool(row):
    return ToolSpec(
        "zotero__zotero_search_items", "zotero",
        "Search the user's personal Zotero library for metadata and abstracts. Never returns full text.",
        SCHEMA, ZoteroSearch(row.library_id, decrypt(row)), owner_id=row.user_id,
        server_id="zotero", version=fingerprint(row.ciphertext),
    )
