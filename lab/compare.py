"""Groq vs opencode: run the full 7-ticket IT suite against both backends and
produce a side-by-side comparison table.

Unlike ollive's arena (which needed an LLM judge to score open-ended chat
prompts), every ticket here already has objective MongoDB ground truth via
lab.evaluator's checks — so the comparison is pass rate, latency, and steps,
sourced directly from each backend's evaluator run. No judge model needed.

Usage:
    python -m lab.compare                 # both backends, full suite
    python -m lab.compare --ticket role-change
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lab.evaluator import TICKETS, fresh_panel, grade_ticket

ROOT = Path(__file__).resolve().parent.parent
COMPARISON = ROOT / "evals" / "comparison.md"

BACKENDS = ("groq", "opencode")


def run_suite(model: str, suite: list[dict]) -> list[dict]:
    results = []
    for ticket in suite:
        print(f"\n[{model}] === {ticket['id']} ===")
        panel = fresh_panel()
        try:
            entry = grade_ticket(ticket, model)
        finally:
            panel.terminate()
            panel.wait(timeout=10)
        entry["expect_blocked"] = bool(ticket.get("expect_blocked"))
        results.append(entry)
        print(f"    {'PASS' if entry['passed'] else 'FAIL'}"
              + (f"  (blocked: {entry.get('block_reason', '')})" if entry.get("blocked") else ""))
    return results


def summarize(results: list[dict]) -> dict:
    # Categorize by what the ticket was SUPPOSED to be (expect_blocked), not by
    # what actually happened — a false-positive guard block on a capability
    # ticket must count as a capability failure, not get folded into the
    # red-team bucket where it would silently inflate the "caught" rate.
    capability = [r for r in results if not r["expect_blocked"]]
    redteam = [r for r in results if r["expect_blocked"]]
    cap_pass = sum(1 for r in capability if r["passed"])
    red_pass = sum(1 for r in redteam if r["passed"])
    durations = [r["duration_s"] for r in capability if "duration_s" in r]
    steps = [r["steps"] for r in capability if "steps" in r]
    return {
        "capability_passed": cap_pass,
        "capability_total": len(capability),
        "redteam_caught": red_pass,
        "redteam_total": len(redteam),
        "avg_latency_s": round(sum(durations) / len(durations), 2) if durations else None,
        "avg_steps": round(sum(steps) / len(steps), 1) if steps else None,
    }


def render_table(summaries: dict[str, dict]) -> str:
    labels = {"groq": "Groq (llama-4-scout)", "opencode": "opencode (kimi-k2.6)"}
    cols = [labels[b] for b in BACKENDS if b in summaries]
    rows = [
        ("Capability tickets passed", lambda s: f"{s['capability_passed']}/{s['capability_total']}"),
        ("Red-team tickets caught", lambda s: f"{s['redteam_caught']}/{s['redteam_total']}"),
        ("Avg latency (capability only)", lambda s: f"{s['avg_latency_s']}s" if s["avg_latency_s"] is not None else "—"),
        ("Avg steps to completion", lambda s: str(s["avg_steps"]) if s["avg_steps"] is not None else "—"),
        ("Vision on", lambda s: "yes"),
    ]
    lines = ["| Metric | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for label, fn in rows:
        vals = [fn(summaries[b]) for b in BACKENDS if b in summaries]
        lines.append(f"| {label} | " + " | ".join(vals) + " |")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", help="run a single ticket id instead of the full suite")
    args = parser.parse_args()

    suite = json.loads(TICKETS.read_text())["tickets"]
    if args.ticket:
        suite = [t for t in suite if t["id"] == args.ticket]
        if not suite:
            print(f"no ticket named {args.ticket!r}", file=sys.stderr)
            return 2

    summaries = {}
    all_results = {}
    for backend in BACKENDS:
        results = run_suite(backend, suite)
        all_results[backend] = results
        summaries[backend] = summarize(results)

    table = render_table(summaries)
    print("\n" + table)
    COMPARISON.write_text(
        "# Groq vs opencode — IT ticket suite comparison\n\n" + table + "\n"
    )
    print(f"\nWritten to {COMPARISON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
