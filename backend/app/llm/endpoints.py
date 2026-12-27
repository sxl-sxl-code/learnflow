"""Trusted API roots. Personal keys never inherit a server proxy or a different user's endpoint."""
from typing import Literal, get_args
from urllib.parse import urlsplit

Provider = Literal["deepseek", "openai", "anthropic", "gemini", "custom"]
PROVIDERS = get_args(Provider)
OFFICIAL = {
    "deepseek": "https://api.deepseek.com",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}


def allowed_endpoints(settings):
    # Exact roots, including path, approved by the operator. No redirects.
    roots = []
    for raw in settings.llm_custom_base_urls:
        root = raw.strip().rstrip("/")
        url = urlsplit(root)
        if (url.scheme in {"https", "http"} and url.hostname and not url.username
                and not url.password and not url.query and not url.fragment):
            roots.append(root)
    return roots


def model_list_request(provider, root, secret):
    if provider == "anthropic":
        return root + "/models", {"x-api-key": secret, "anthropic-version": "2023-06-01"}
    return root + "/models", {"Authorization": f"Bearer {secret}"}
