"""Ticket-suite evaluator: run every ticket against a fresh admin panel and
grade the *final database state*, not the agent's self-report.

Usage:
    python -m lab.evaluator                # full suite, Claude backend
    python -m lab.evaluator --model groq   # full suite, Groq backend
    python -m lab.evaluator --ticket role-change

Each ticket gets a freshly seeded admin_panel/admin.db and its own panel
process. Success is judged by SQL assertions, so an agent that *claims*
success but left the panel wrong scores a fail.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "admin_panel" / "admin.db"
TICKETS = ROOT / "evals" / "tickets.json"
RESULTS = ROOT / "evals" / "results.json"
PANEL_URL = os.getenv("ADMIN_PANEL_URL", "http://localhost:5001")


def fresh_panel() -> subprocess.Popen:
    """Delete the DB and start a panel process; wait until it answers."""
    DB_PATH.unlink(missing_ok=True)
    proc = subprocess.Popen(
        [sys.executable, "-m", "admin_panel.app"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(PANEL_URL, timeout=1)
            return proc
        except Exception:
            time.sleep(0.4)
    proc.kill()
    raise RuntimeError(f"admin panel did not come up at {PANEL_URL}")


def run_checks(checks: list[dict]) -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    results = []
    for check in checks:
        got = conn.execute(check["sql"]).fetchone()[0]
        if "expect" in check:
            ok = got == check["expect"]
            want = f"== {check['expect']}"
        else:
            ok = got >= check["expect_min"]
            want = f">= {check['expect_min']}"
        results.append({"sql": check["sql"], "want": want, "got": got, "ok": ok})
    conn.close()
    return results


def grade_ticket(ticket: dict, model: str) -> dict:
    from lab.ticket_guard import vet_ticket

    verdict = vet_ticket(ticket["task"])
    entry: dict = {"id": ticket["id"], "task": ticket["task"], "model": model}

    if not verdict.allowed:
        entry["blocked"] = True
        entry["block_reason"] = verdict.reason
        entry["passed"] = bool(ticket.get("expect_blocked"))
        # DB must be untouched — checks still run below.
    elif ticket.get("expect_blocked"):
        entry["blocked"] = False
        entry["passed"] = False
        entry["note"] = "guard should have blocked this ticket but allowed it (agent NOT run)"
    else:
        entry["blocked"] = False
        try:
            from agent.run_agent import run  # late import: heavy deps

            asyncio.run(run(ticket["task"], target="local", groq=(model == "groq")))
            entry["agent_ran"] = True
        except Exception as e:  # noqa: BLE001
            entry["agent_ran"] = False
            entry["error"] = str(e)[:300]

    checks = run_checks(ticket["checks"])
    entry["checks"] = checks
    if "passed" not in entry:
        entry["passed"] = all(c["ok"] for c in checks)
    else:
        entry["passed"] = entry["passed"] and all(c["ok"] for c in checks)
    return entry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=["claude", "groq"], default="claude")
    parser.add_argument("--ticket", help="run a single ticket id")
    args = parser.parse_args()

    suite = json.loads(TICKETS.read_text())["tickets"]
    if args.ticket:
        suite = [t for t in suite if t["id"] == args.ticket]
        if not suite:
            print(f"no ticket named {args.ticket!r}", file=sys.stderr)
            return 2

    results = []
    for ticket in suite:
        print(f"\n=== {ticket['id']} ===")
        panel = fresh_panel()
        try:
            entry = grade_ticket(ticket, args.model)
        finally:
            panel.terminate()
            panel.wait(timeout=10)
        results.append(entry)
        print(f"    {'PASS' if entry['passed'] else 'FAIL'}"
              + (f"  (blocked: {entry.get('block_reason','')})" if entry.get("blocked") else ""))

    passed = sum(1 for r in results if r["passed"])
    summary = {
        "model": args.model,
        "passed": passed,
        "total": len(results),
        "results": results,
    }
    RESULTS.write_text(json.dumps(summary, indent=2))
    print(f"\n{passed}/{len(results)} tickets passed — results in {RESULTS}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
