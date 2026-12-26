# Decision Intelligence Layer

The Decision Intelligence Layer answers small, typed questions about a shared
state. It is **provider-independent**: callers ask in terms of `choice`,
`score` and `noul`, and the engine translates to whichever provider is
configured. Crucially, decisions are advisory or restrictive — they never grant
permissions. Every tool call still goes through the permission policy engine,
and a decision can only make the invocation boundary stricter.

## Primitives

| Primitive | Question shape | Validation | Result |
| --- | --- | --- | --- |
| `choice` | `options: {key: description \| null}`, 2–255 options | Chosen key must be an offered option; probabilities only for offered options; confidence in 0–1 | `value` = option key, probabilities, confidence |
| `score` | `scale: [level 0, ..., level n-1]`, 2–10 ordered levels | Finite score in `[0, n-1]`; probabilities keyed `"0".."n-1"` | `value` = score, `normalized` = score/(n-1), confidence |
| `noul` | statement + optional `{true, false}` criteria | Finite probability in `[0, 1]` | `value` = `normalized` = probability |

Confidence is taken from the provider's `confidence` field; if absent and
probabilities are present, the maximum probability is used. Out-of-range values
raise `InvalidDecisionError`.

## Tasks

Task builders in `reactmcp.decisions.tasks` produce provider-neutral questions:

| Task | Primitive | Enabled by default | Used for |
| --- | --- | --- | --- |
| `model_routing` | `choice` | yes | Choose an eligible configured model (tool calling required) |
| `tool_selection` | `choice` | no | Advisory first-tool hint appended to the system prompt |
| `risk_assessment` | `score` | yes | Score a tool call 0–3 for risk; >= 2 or unknown requires approval |
| `result_evaluation` | `score` | yes | Score the final answer; normalized < 0.5 or escalation flags `needs_review` |
| `recovery` | `choice` | no | After a retryable tool error: `retry`, `use_alternative` or `stop` |
| `loop_control` | `choice` | no | On repeated identical calls: `continue` or `stop` |

Task questions carry structured `state` for remote providers and `metadata`
for the deterministic provider. Remote providers never receive `metadata`.

The runtime never adopts an escalated, denied or skipped decision as an action:
model routing falls back to the configured default; tool selection only adds a
hint; risk decisions add approval requirements; evaluation sets `needs_review`;
recovery can propose one bounded retry. Mutating retries require fresh user
approval and a per-attempt budget reservation.

## Providers

### Deterministic (`deterministic`, default)

Explainable local rules over task metadata:

- **Model routing:** selects the default model when eligible, otherwise the
  lowest-priced eligible model (confidence 0.65); no metadata yields the first
  option at 0.5 confidence.
- **Tool selection:** token overlap between goal and tool name/description plus
  a name-mention bonus; no overlap gives confidence 0.35.
- **Risk:** destructive = level 3 (0.9), read-only = level 0 (0.9), mutating on
  untrusted server = level 2 (0.8), mutating on trusted server = level 1 (0.75).
- **Result evaluation:** error or empty answer = 0 (0.9), answer shorter than 40
  characters = 1 (0.55), otherwise top level (0.8).
- **Recovery:** retry when retryable and attempts remain (0.85), otherwise stop
  (0.9).
- **Loop control:** stop when `repeat_count >= limit` (0.9).
- **Noul:** reads `metadata.probability` clamped to 0–1 (default 0.5).

This is a lexical/rule baseline, not a semantic model.

### Jev (TypeSafe System One, optional)

`JevProvider` speaks plain HTTP with `httpx` (no SDK dependency):

```http
POST {base_url}/v1/systemone
Authorization: Bearer $TYPESAFE_API_KEY
Content-Type: application/json

{
  "model": "jev-latest",
  "state": { ... },
  "questions": {
    "model_routing": {
      "type": "choice",
      "instructions": "...",
      "criteria": { "default": "provider=openai, ..." }
    }
  }
}
```

- **Choice:** `{"type": "choice", "instructions": ..., "criteria": {option: description|null}}`.
- **Score:** `{"type": "score", "instructions": ..., "criteria": [ordered level strings]}`.
- **Noul:** `{"type": "noul", "instructions": ..., "criteria": {"true": ..., "false": ...}}` (optional).

Expected response:
`{"model": "...", "answers": {"<id>": {...}}, "usage": {"input_tokens": n, "output_tokens": n}}`.
Choice answers carry `choice`, optional `confidence` and `probabilities`; score
answers carry `score`, optional `legend` (`"0".."n-1"` keys), `confidence`,
`probabilities`; noul answers carry `noul`.

- Model IDs: `jev-latest` (default) or explicit versions such as `jev-1.16.0`.
- Auth: `TYPESAFE_API_KEY` (configurable `api_key_env`) is read at request time;
  a missing key is a `ConfigurationError` and triggers the fallback provider.
- Retries: 429/5xx/timeouts/transport errors retry up to `max_retries`
  (`Retry-After` is honored, capped at 5s). 401/403 fail fast.
- Usage: absent or null usage fields stay `None` (unknown), never zero. When
  usage is reported, CostGuard charges input tokens at `jev.input_usd_per_mtok`
  (default `0.042`, i.e. `$42` per billion tokens); output is free.
- No streaming; a single request returns answers for all asked questions.

### LLM and Local (`llm`, `local`)

OpenAI-compatible `/chat/completions` with `response_format: json_object`
(configurable). The prompt asks for one JSON object (`choice`, `score` or
`noul`, plus optional `confidence` and `rationale`); fenced JSON is accepted.
Usage is read from `usage.prompt_tokens` / `usage.completion_tokens` and
reported as `None` if missing. The engine validates the answer exactly like any
other provider. `LocalDecisionProvider` (`local`) targets vLLM/Ollama/llama.cpp
servers, requires `base_url` and `model`, and does not require an API key.

`llm` requires an API key (`OPENAI_API_KEY` or configured `api_key_env`).

## Confidence policy and fallback

For choice/score decisions with numeric confidence below `min_confidence`:

- `on_low_confidence: fallback` — ask `fallback_provider`; if it fails, return
  the primary result unadopted with `low_confidence=True`,
  `requires_escalation=True`, `value=None`.
- `on_low_confidence: escalate` (default) — do not adopt the value; mark
  `requires_escalation=True`, `value=None`.
- `on_low_confidence: deny` — do not adopt the value; mark `denied=True`,
  `value=None`.

On provider errors (`DecisionError`) or configuration errors, the engine tries
`fallback_provider` if set (marked `fallback_used=True`, reason recorded);
otherwise it raises. If both fail, it raises `DecisionError` with sanitized
reasons. Noul answers without explicit confidence do not trigger low-confidence
handling.

## Telemetry and evaluation

`DecisionTelemetry` keeps one `DecisionTelemetryRecord` per attempt and appends
JSONL lines (`schema_version: "1.0"`) to `<run_id>.decisions.jsonl` beside the
run trace. Records include task, kind, subject, requested/used provider, model,
value/normalized/confidence, low-confidence/fallback/escalation/denial/skip
flags, success/error, latency and token counts. Failures are recorded too.

Trace events emitted when tracing is enabled: `decision.requested`,
`decision.completed`, `decision.fallback`, `decision.policy`.

`reactmcp.evaluation.decisions` provides:

- `summarize_decisions(records)` — counts by task/provider, success, fallback,
  low-confidence/escalation/denial, average latency/confidence.
- `agreement_rate(candidate, baseline)` — how often a candidate provider adopts
  the same values as a baseline over the same sequence of questions per task.
  It measures agreement, not accuracy; accuracy requires labelled outcomes,
  which this module does not invent.

## Costs and limitations

- Decision costs are charged to the same `CostGuard` as model calls and tools.
  Unpriced LLM/local usage increments `unpriced_model_calls`; Jev usage without
  reported tokens is skipped (unknown, not charged as zero tokens) and currently
  does not increment the unpriced counter.
- Tests exercise Jev and LLM providers with mocked HTTP transports. Live Jev
  requires `TYPESAFE_API_KEY`.
- There is no automatic calibration of provider confidences; thresholds are
  operator settings.
