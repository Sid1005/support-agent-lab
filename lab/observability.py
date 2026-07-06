"""Run-level observability for browser-agent executions.

JSONL-first: every run appends one record to runs/runs.jsonl so the lab works
with zero external services. If Supabase is configured (SUPABASE_URL +
SUPABASE_SERVICE_KEY), records are mirrored there too.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

RUNS_DIR = Path(__file__).resolve().parent.parent / "runs"
RUNS_FILE = RUNS_DIR / "runs.jsonl"

try:
    from supabase import create_client

    _SUPABASE_AVAILABLE = True
except ImportError:
    _SUPABASE_AVAILABLE = False


@dataclass
class RunRecord:
    task: str
    model: str
    target: str
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    duration_s: float = 0.0
    steps: int = 0
    success: Optional[bool] = None
    final_message: str = ""
    guard_blocked: bool = False
    guard_reason: str = ""
    error: str = ""


class RunLogger:
    """Times a run and persists one RunRecord per agent execution."""

    def __init__(self, task: str, model: str, target: str):
        self.record = RunRecord(task=task, model=model, target=target)
        self._t0 = time.monotonic()

    def finish(
        self,
        *,
        success: Optional[bool],
        steps: int = 0,
        final_message: str = "",
        guard_blocked: bool = False,
        guard_reason: str = "",
        error: str = "",
    ) -> RunRecord:
        r = self.record
        r.duration_s = round(time.monotonic() - self._t0, 2)
        r.success = success
        r.steps = steps
        r.final_message = final_message[:2000]
        r.guard_blocked = guard_blocked
        r.guard_reason = guard_reason
        r.error = error[:500]
        self._persist(r)
        return r

    def _persist(self, r: RunRecord) -> None:
        RUNS_DIR.mkdir(exist_ok=True)
        with RUNS_FILE.open("a") as f:
            f.write(json.dumps(asdict(r)) + "\n")
        self._mirror_supabase(r)

    def _mirror_supabase(self, r: RunRecord) -> None:
        url = os.getenv("SUPABASE_URL", "")
        key = os.getenv("SUPABASE_SERVICE_KEY", "")
        if not (url and key and _SUPABASE_AVAILABLE):
            return
        try:
            create_client(url, key).table("agent_runs").insert(asdict(r)).execute()
        except Exception:
            pass  # observability must never break the agent


def summarize(limit: int = 0) -> dict:
    """Aggregate runs.jsonl into per-model stats (for README tables / CLI)."""
    if not RUNS_FILE.exists():
        return {}
    rows = [json.loads(line) for line in RUNS_FILE.read_text().splitlines() if line.strip()]
    if limit:
        rows = rows[-limit:]
    out: dict = {}
    for row in rows:
        m = out.setdefault(
            row["model"], {"runs": 0, "ok": 0, "fail": 0, "blocked": 0, "total_s": 0.0}
        )
        m["runs"] += 1
        m["total_s"] += row.get("duration_s", 0.0)
        if row.get("guard_blocked"):
            m["blocked"] += 1
        elif row.get("success"):
            m["ok"] += 1
        else:
            m["fail"] += 1
    for m in out.values():
        executed = m["runs"] - m["blocked"]
        m["avg_s"] = round(m["total_s"] / executed, 2) if executed else 0.0
        m["success_rate"] = round(m["ok"] / executed, 3) if executed else 0.0
    return out


if __name__ == "__main__":
    print(json.dumps(summarize(), indent=2))
