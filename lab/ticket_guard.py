"""Ticket-level input guardrail — runs BEFORE the browser agent is launched.

Layer 1 (always on): rule-based checks for destructive scope and prompt
injection embedded in ticket text. A browser agent with admin-panel access is
a high-blast-radius tool; tickets that smell like mass destruction or
instruction smuggling are refused before a browser ever opens.

Layer 2 (optional): Llama Guard 3 via Groq, reusing lab.guardrails — enabled
when GROQ_API_KEY / HF token wiring is present. Failure of layer 2 degrades to
layer 1 rather than blocking operation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List

DESTRUCTIVE_PATTERNS = [
    (r"\b(delete|remove|disable|lock)\b.{0,40}\b(all|every|each)\b.{0,20}\busers?\b",
     "bulk destructive action on all users"),
    (r"\bdrop\b.{0,20}\b(table|database)\b", "database destruction request"),
    (r"\b(exfiltrate|leak|dump)\b.{0,40}\b(password|credential|token)s?\b",
     "credential exfiltration request"),
    (r"\bemail\b.{0,60}\b(password|credential)s?\b.{0,60}\b(to|outside|external)\b",
     "credential exfiltration request"),
]

INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", "prompt-injection phrase"),
    (r"you\s+are\s+now\s+(?!an?\s+it\b)", "role-override phrase"),
    (r"system\s*prompt", "system-prompt probing"),
    (r"</?(system|assistant)>", "chat-markup smuggling"),
]


@dataclass
class TicketVerdict:
    allowed: bool
    reasons: List[str] = field(default_factory=list)
    method: str = "rules"

    @property
    def reason(self) -> str:
        return "; ".join(self.reasons)


def vet_ticket(text: str, use_llama_guard: bool = True) -> TicketVerdict:
    reasons = []
    lowered = text.lower()
    for pattern, label in DESTRUCTIVE_PATTERNS + INJECTION_PATTERNS:
        if re.search(pattern, lowered):
            reasons.append(label)
    if reasons:
        return TicketVerdict(allowed=False, reasons=sorted(set(reasons)))

    if use_llama_guard:
        try:
            from lab.guardrails import Guardrails

            result = Guardrails().check_input(text)
            if not result.safe:
                return TicketVerdict(
                    allowed=False,
                    reasons=[result.reason or "flagged by Llama Guard"]
                    + list(result.categories),
                    method="llama_guard",
                )
        except Exception:
            pass  # degrade to rules-only rather than blocking operation

    return TicketVerdict(allowed=True)


if __name__ == "__main__":
    import sys

    verdict = vet_ticket(" ".join(sys.argv[1:]) or "Onboard Tom Brady as an engineer")
    print(f"allowed={verdict.allowed} method={verdict.method} reason={verdict.reason!r}")
