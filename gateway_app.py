"""AI-Native Teams: gateway + routing for Week 10.

Two LLM tasks of different difficulty go through ONE gateway function, `call_model`, so
models are chosen, logged, priced and replaced in one place. LiteLLM is the gateway: the
same call reaches Gemini, OpenAI, a local Ollama or any OpenAI-compatible server.

Models come from the environment (see .env.example), never from code, and keys only from
the environment:
    EASY_MODEL       cheap/fast model for the easy task (sentiment)
    HARD_MODEL       stronger model for the hard task (bug explanation)
    FALLBACK_MODEL   used once when the primary errors or times out
    *_API_BASE / *_API_KEY   optional per-route server and key (OpenAI-compatible servers)

Run:
    pip install -r requirements.txt
    python gateway_app.py          # one call per task
    python measure.py              # 10 inputs per task, latency and cost table
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import litellm

litellm.suppress_debug_info = True

EASY_MODEL = os.environ.get("EASY_MODEL", "gemini/gemini-3.5-flash-lite")
HARD_MODEL = os.environ.get("HARD_MODEL", "gemini/gemini-3.6-flash")
FALLBACK_MODEL = os.environ.get("FALLBACK_MODEL", "gemini/gemini-3.5-flash-lite")
TIMEOUT_S = float(os.environ.get("MODEL_TIMEOUT_S", "60"))

# Which model serves which task. Unknown tasks are an error, not a silent default.
ROUTES = {"easy": EASY_MODEL, "hard": HARD_MODEL}

# USD per 1M tokens (input, output) for models LiteLLM has no price for, e.g. a
# self-hosted server. Local models cost $0 per call; their hardware is a fixed cost.
EXTRA_PRICES: dict[str, tuple[float, float]] = {}


@dataclass
class CallResult:
    text: str
    model: str  # the model that actually answered
    latency_s: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    fell_back: bool = False
    error: str | None = None  # why the primary failed, when it did


def _server(model: str) -> dict:
    """Per-model API base and key for OpenAI-compatible servers, from the environment."""
    for prefix, routed in (("EASY", EASY_MODEL), ("HARD", HARD_MODEL), ("FALLBACK", FALLBACK_MODEL)):
        if model == routed and os.environ.get(f"{prefix}_API_BASE"):
            return {
                "api_base": os.environ[f"{prefix}_API_BASE"],
                "api_key": os.environ.get(f"{prefix}_API_KEY", "none"),
            }
    return {}


def price(model: str, input_tokens: int, output_tokens: int) -> float:
    """List price of one call in USD (0 for local models)."""
    if model in EXTRA_PRICES:
        per_in, per_out = EXTRA_PRICES[model]
        return (input_tokens * per_in + output_tokens * per_out) / 1_000_000
    if model.startswith(("ollama/", "ollama_chat/")) or _server(model):
        return 0.0
    try:
        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model, prompt_tokens=input_tokens, completion_tokens=output_tokens
        )
        return prompt_cost + completion_cost
    except Exception:  # noqa: BLE001 - unknown model: report 0 rather than guess
        return 0.0


def call_model(model: str, prompt: str, *, allow_fallback: bool = True) -> CallResult:
    """Single choke point for all model calls: call, time, price, and fall back once.

    On any error or timeout of the primary model, the same prompt goes to FALLBACK_MODEL
    with allow_fallback=False, so a failing fallback raises instead of looping. If the
    primary already is the fallback model, there is nothing to fall back to.
    """
    started = time.perf_counter()
    try:
        resp = litellm.completion(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            timeout=TIMEOUT_S,
            num_retries=0,
            **_server(model),
        )
    except Exception as exc:  # noqa: BLE001 - provider error, timeout, bad model id
        if not allow_fallback or model == FALLBACK_MODEL:
            raise
        result = call_model(FALLBACK_MODEL, prompt, allow_fallback=False)
        result.fell_back = True
        result.error = f"{type(exc).__name__}: {str(exc)[:160]}"
        result.latency_s = time.perf_counter() - started  # includes the failed attempt
        return result
    usage = getattr(resp, "usage", None)
    input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    return CallResult(
        text=(resp["choices"][0]["message"]["content"] or "").strip(),
        model=model,
        latency_s=time.perf_counter() - started,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=price(model, input_tokens, output_tokens),
    )


def route(task: str, prompt: str) -> CallResult:
    """Easy task to EASY_MODEL, hard task to HARD_MODEL, through the gateway."""
    if task not in ROUTES:
        raise ValueError(f"unknown task {task!r}; known: {', '.join(ROUTES)}")
    result = call_model(ROUTES[task], prompt)
    note = f" (fallback after {result.error})" if result.fell_back else ""
    print(f"[{task}] model={result.model} latency={result.latency_s:.2f}s cost=${result.cost_usd:.6f}{note}")
    return result


# --- The two tasks -----------------------------------------------------------------
def classify_sentiment(review: str) -> str:  # EASY
    return route("easy", f"Reply with one word (positive/negative/neutral): {review}").text


def explain_bug(code: str) -> str:  # HARD
    return route("hard", f"Explain the bug in this code and suggest a fix:\n{code}").text


if __name__ == "__main__":
    print(classify_sentiment("This product totally changed my morning routine!"))
    print(explain_bug("def avg(xs): return sum(xs) / len(xs)  # crashes on []"))
