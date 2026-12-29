"""Shared by both host timers. Only generation can fail over, never persistence."""
import http.client
import json
from pathlib import Path
import urllib.error
import urllib.request

PRIMARY = "opendesign-deepseek-flash"
BACKUP = "deepseek-direct-flash"
SOURCES = {
    PRIMARY: ("opendesign", "https://amr-link.open-design.ai/v1"),
    BACKUP: ("deepseek", "https://api.deepseek.com/v1"),
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Unavailable(Exception):
    pass


def route(config, name):
    source, endpoint = SOURCES[name]
    provider = next((p for p in config["provider"] if p.get("id") == name), {})
    entry = next((s for s in config["provider_sources"] if s.get("id") == source), {})
    if not provider.get("enable") or not entry.get("enable", True):
        raise Unavailable("inactive route")
    base = str(entry.get("api_base", "")).rstrip("/")
    if name == BACKUP and base == "https://api.deepseek.com":
        base += "/v1"
    if base != endpoint or provider.get("provider_source_id") != source:
        raise ValueError("unexpected route")
    keys = entry.get("key")
    key = keys[0] if isinstance(keys, list) and keys else keys
    if not isinstance(key, str) or not key.strip() or not provider.get("model"):
        raise Unavailable("incomplete route")
    return endpoint + "/chat/completions", provider["model"], key


def _generate(config, name, messages, limit):
    url, model, key = route(config, name)
    body = dict(model=model, messages=messages, max_tokens=limit, thinking={"type": "disabled"})
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=90) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        with error:
            if error.code not in (401, 402, 408, 429) and not 500 <= error.code < 600:
                raise
            reason = error.read(8192).lower()
            if any(word in reason for word in (b"content_filter", b"content_policy", b"moderation", b"safety")):
                raise
        raise Unavailable("upstream unavailable") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException,
            json.JSONDecodeError, UnicodeDecodeError):
        raise Unavailable("transport or response failure") from None
    choices = data.get("choices") or []
    if not choices:
        raise Unavailable("no choice")
    choice = choices[0]
    message = choice.get("message") or {}
    if choice.get("finish_reason") == "content_filter" or message.get("refusal"):
        raise ValueError("model declined")
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        raise Unavailable("empty text")
    return text.strip()


def complete(path, system, prompt, limit, log):
    config = json.loads(Path(path).read_bytes())
    model = config["agent_runner"]["config"]["model"]
    if model.get("provider_id") != PRIMARY:
        raise ValueError("unexpected primary")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    try:
        text = _generate(config, PRIMARY, messages, limit)
    except Unavailable:
        if (model.get("fallback_provider_ids") or [])[:1] != [BACKUP]:
            raise
        log("[scheduled-model] fallback=deepseek")
        text = _generate(config, BACKUP, messages, limit)
        log("[scheduled-model] completed=deepseek")
    else:
        log("[scheduled-model] completed=opendesign")
    return text
