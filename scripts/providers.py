"""Opt-in live acceptance. Emit only selected metrics and public source titles."""

import json
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

env = dotenv_values(".env")
url = "https://modelcontextprotocol.io/specification/2025-11-25/server/tools"
results = {}


def probe(name, key, target, body=None):
    info = results[name] = {}
    started = time.monotonic()
    try:
        if not env.get(key):
            info["error"] = "missing " + key
            return
        headers = {"Accept": "application/json", "Authorization": "Bearer " + env[key]}
        if name == "Exa":
            headers = {"x-api-key": env[key]}
        with httpx.Client(timeout=35) as client:
            response = (
                client.post(target, json=body, headers=headers)
                if body
                else client.get(target, headers=headers)
            )
            info["http"] = response.status_code
            if not response.is_success:
                info["error"] = response.reason_phrase
                return
            if body and body.get("stream"):
                chunks = [
                    json.loads(line[6:])
                    for line in response.iter_lines()
                    if line.startswith("data: ") and line != "data: [DONE]"
                ]
                deltas = [
                    choice["delta"] for chunk in chunks for choice in chunk.get("choices", [])
                ]
                info.update(
                    chunks=len(deltas),
                    text_chars=sum(len(d.get("content") or "") for d in deltas),
                    tools=[
                        t["function"]["name"]
                        for d in deltas
                        for t in d.get("tool_calls", [])
                        if t.get("function", {}).get("name")
                    ],
                )
                data = next((x for x in reversed(chunks) if x.get("usage")), {})
            else:
                data = response.json()
                if name == "Exa":
                    info["sources"] = [x["url"].split("?")[0] for x in data["results"]]
                elif name in ("Jina", "Firecrawl"):
                    doc = data["data"]
                    info.update(
                        chars=len(doc.get("markdown") or doc.get("content", "")),
                        title=doc.get("title") or doc.get("metadata", {}).get("title"),
                    )
                elif name == "auth":
                    info["authenticated"] = bool(data["data"])
                elif name == "models":
                    info["models"] = {
                        x["id"]: dict(
                            parameters=x.get("supported_parameters"),
                            pricing={k: x["pricing"][k] for k in ("prompt", "completion")},
                        )
                        for x in data["data"]
                        if x["id"] in [env["AI_DEFAULT_MODEL"], env["DECISION_DEFAULT_MODEL"]]
                    }
                else:
                    info["text_chars"] = len(data["choices"][0]["message"]["content"] or "")
            if data.get("usage"):
                info["usage"] = {
                    k: data["usage"].get(k) for k in ("prompt_tokens", "completion_tokens", "cost")
                }
    except Exception as exc:
        info["error"] = type(exc).__name__
    finally:
        info["ms"] = round((time.monotonic() - started) * 1000)
        print(name, info, flush=True)
        Path("build/providers.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    Path("build").mkdir(exist_ok=True)
    base = "https://openrouter.ai/api/v1"
    probe("auth", "AI_API_KEY", base + "/key")
    probe("models", "AI_API_KEY", base + "/models")
    for name in ("AI", "stream", "tools", "DECISION"):
        prefix = "DECISION" if name == "DECISION" else "AI"
        payload = {
            "model": env[prefix + "_DEFAULT_MODEL"],
            "max_tokens": 160,
            "messages": [
                {
                    "role": "user",
                    "content": "Call get_time now."
                    if name == "tools"
                    else "Reply with only the word ready.",
                }
            ],
        }
        if name in ("stream", "tools"):
            payload.update(stream=True, stream_options={"include_usage": True})
        if name == "tools":
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": "get_time",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ]
        probe(name, prefix + "_API_KEY", base + "/chat/completions", payload)
    probe(
        "Exa",
        "EXA_API_KEY",
        "https://api.exa.ai/search",
        {
            "query": "Model Context Protocol official tools documentation",
            "numResults": 2,
            "contents": {"text": {"maxCharacters": 500}},
        },
    )
    probe(
        "Firecrawl",
        "FIRECRAWL_API_KEY",
        "https://api.firecrawl.dev/v2/scrape",
        {"url": url, "formats": ["markdown"], "onlyMainContent": True},
    )
    probe("Jina", "JINA_API_KEY", "https://r.jina.ai/" + url)
