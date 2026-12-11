"""Measure the routing: 10 inputs per task through the gateway, plus the baseline.

Writes results/runs.csv (one row per call) and results/summary.md (the table in the
writeup). The baseline sends the 10 easy inputs to HARD_MODEL too, so "always use the
strong model" is measured, not guessed. Sentiment answers are scored against labels; bug
explanations are checked for the expected bug word (a rough quality signal).

    python measure.py
    python measure.py --fallback-demo   # primary pointed at a model that does not exist
"""

from __future__ import annotations

import argparse
import csv
import os
import statistics
import sys
import time
from pathlib import Path

import gateway_app as gw

SENTIMENT = [
    ("This product totally changed my morning routine!", "positive"),
    ("Broke after two days and support never answered.", "negative"),
    ("It arrived on Tuesday in a brown box.", "neutral"),
    ("Best coffee grinder I have ever owned, quiet and fast.", "positive"),
    ("The battery dies before lunch. Very disappointed.", "negative"),
    ("Works as described. Nothing special, nothing wrong.", "neutral"),
    ("Absolutely love the colours, my kids use it every day.", "positive"),
    ("Smells like burnt plastic and the lid does not close.", "negative"),
    ("The manual is in English and German.", "neutral"),
    ("Refund took a month and they charged me twice.", "negative"),
]

BUGS = [
    ("def avg(xs): return sum(xs) / len(xs)", "empty"),
    ("def last(xs): return xs[len(xs)]", "index"),
    ("for i in range(1, len(items)): print(items[i])", "first"),
    ("def add(item, bucket=[]):\n    bucket.append(item)\n    return bucket", "mutable"),
    ("if user.age = 18:\n    allow()", "=="),
    ("total = 0\nfor price in prices:\n    total = price\nprint(total)", "+="),
    ("def is_even(n): return n % 2 == 1", "== 0"),
    ("with open('data.txt') as f:\n    lines = f.readlines\nprint(len(lines))", "readlines()"),
    ("while i < 10:\n    print(i)", "increment"),
    ("names = ['a', 'b']\nfor n in names:\n    names.remove(n)", "modif"),
]


def sentiment_prompt(review: str) -> str:
    return f"Reply with one word (positive/negative/neutral): {review}"


def bug_prompt(code: str) -> str:
    return f"Explain the bug in this code and suggest a fix:\n{code}"


# Free-tier keys allow about 5 requests a minute per model. Wait between calls to the same
# model so the measurement is not a measurement of 429s; the wait is not in the latency.
MIN_INTERVAL_S = float(os.environ.get("MEASURE_MIN_INTERVAL_S", "13"))
_last_call: dict[str, float] = {}


def _pace(model: str) -> None:
    wait = _last_call.get(model, 0.0) + MIN_INTERVAL_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_call[model] = time.monotonic()


FIELDS = [
    "route", "task", "n", "model", "fell_back", "latency_s", "input_tokens",
    "output_tokens", "cost_usd", "quality_ok", "error", "answer",
]  # fmt: skip


def run(task: str, model: str | None, prompts: list[tuple[str, str]], label: str, sink) -> list[dict]:
    """Run one route. Every call is written to `sink` at once, so a quota error later in the
    run cannot lose the calls already measured. A call that fails even after the fallback is
    recorded with its error and the run goes on."""
    rows = []
    for i, (text, expected) in enumerate(prompts, start=1):
        _pace(model or gw.ROUTES[task])
        prompt = sentiment_prompt(text) if task == "easy" else bug_prompt(text)
        try:
            result = gw.call_model(model, prompt) if model else gw.route(task, prompt)
        except Exception as exc:  # noqa: BLE001 - primary and fallback both failed
            row = {"route": label, "task": task, "n": i, "model": model or gw.ROUTES[task],
                   "fell_back": True, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}  # fmt: skip
            print(f"{label:<22} #{i:<2} FAILED after fallback: {row['error'][:90]}")
        else:
            answer = result.text.lower()
            ok = answer.strip(" .!").startswith(expected) if task == "easy" else expected.lower() in answer
            row = {
                "route": label,
                "task": task,
                "n": i,
                "model": result.model,
                "fell_back": result.fell_back,
                "latency_s": round(result.latency_s, 3),
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cost_usd": f"{result.cost_usd:.8f}",
                "quality_ok": ok,
                "error": result.error or "",
                "answer": result.text.replace("\n", " ")[:120],
            }
            print(f"{label:<22} #{i:<2} {result.model:<34} {result.latency_s:6.2f}s ${result.cost_usd:.6f} ok={ok}")
        sink.writerow(row)
        rows.append(row)
    return rows


def summarize(rows: list[dict]) -> str:
    lines = [
        "| Route | Model | Calls | Mean latency | p90 latency | Mean cost / request | Total cost | Quality | Fallbacks |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for label in dict.fromkeys(r["route"] for r in rows):
        group = [r for r in rows if r["route"] == label]
        lat = sorted(r["latency_s"] for r in group)
        costs = [float(r["cost_usd"]) for r in group]
        p90 = lat[max(0, round(0.9 * len(lat)) - 1)]
        models = ", ".join(dict.fromkeys(r["model"] for r in group))
        lines.append(
            f"| {label} | {models} | {len(group)} | {statistics.mean(lat):.2f} s | {p90:.2f} s | "
            f"${statistics.mean(costs):.6f} | ${sum(costs):.6f} | "
            f"{sum(r['quality_ok'] for r in group)}/{len(group)} | {sum(r['fell_back'] for r in group)} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fallback-demo", action="store_true")
    args = parser.parse_args()
    out = Path("results")
    out.mkdir(exist_ok=True)
    if args.fallback_demo:
        # A model id the provider does not have: the primary fails, the gateway falls back.
        gw.ROUTES["hard"] = "gemini/model-that-does-not-exist"
        result = gw.route("hard", bug_prompt(BUGS[0][0]))
        (out / "fallback-demo.txt").write_text(
            f"primary: gemini/model-that-does-not-exist\nerror: {result.error}\n"
            f"answered by: {result.model} (fell_back={result.fell_back})\n"
            f"latency incl. failed attempt: {result.latency_s:.2f} s\n\nanswer:\n{result.text}\n",
            encoding="utf-8",
        )
        print((out / "fallback-demo.txt").read_text(encoding="utf-8"))
        return 0

    with (out / "runs.csv").open("w", newline="", encoding="utf-8", buffering=1) as f:
        sink = csv.DictWriter(f, fieldnames=FIELDS, restval="")
        sink.writeheader()
        rows = run("easy", None, SENTIMENT, "easy -> EASY_MODEL", sink)
        rows += run("hard", None, BUGS, "hard -> HARD_MODEL", sink)
        rows += run("easy", gw.HARD_MODEL, SENTIMENT, "baseline: easy -> HARD", sink)
    table = summarize([r for r in rows if not r.get("error") or r.get("latency_s")])
    (out / "summary.md").write_text(table, encoding="utf-8")
    print("\n" + table)
    return 0


if __name__ == "__main__":
    sys.exit(main())
