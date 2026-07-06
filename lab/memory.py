"""Conversation memory with entity extraction and Supabase persistence."""

import json
import os
from typing import List, Dict, Optional
from datetime import datetime, timezone


class EntityMemory:
    """
    Sliding window + LLM-extracted entity facts.
    Every 3 turns the model extracts structured facts from the conversation
    and stores them in `entities`. On the next session load those facts are
    injected into the system prompt so the assistant remembers the user.
    """

    EXTRACT_PROMPT = (
        "Extract key facts about the user from this conversation. "
        "Return ONLY a JSON object with these keys (omit keys you have no evidence for): "
        '{"name": str, "employer": str, "location": str, "preferences": [str], "topics": [str], "other": str}. '
        "No markdown, no prose."
    )

    def __init__(self, max_turns: int = 10):
        self.max_turns = max_turns
        self._messages: List[Dict[str, str]] = []
        self.entities: Dict = {}
        self._turn_count = 0

    # ── message management ────────────────────────────────────────────────────

    def add_user(self, content: str):
        self._messages.append({"role": "user", "content": content})
        self._trim()
        self._turn_count += 1

    def add_assistant(self, content: str):
        self._messages.append({"role": "assistant", "content": content})
        self._trim()

    def _trim(self):
        if len(self._messages) > self.max_turns * 2:
            self._messages = self._messages[-self.max_turns * 2:]

    def history(self) -> List[Dict[str, str]]:
        return list(self._messages)

    # ── entity extraction ─────────────────────────────────────────────────────

    def should_extract(self) -> bool:
        return self._turn_count > 0 and self._turn_count % 3 == 0

    def extract_entities(self, llm_client, model: str) -> Dict:
        """Call the LLM to extract structured user facts from current history."""
        if not self._messages:
            return {}
        convo = "\n".join(f"{m['role'].capitalize()}: {m['content']}" for m in self._messages[-10:])
        try:
            import re
            resp = llm_client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": self.EXTRACT_PROMPT},
                    {"role": "user", "content": convo},
                ],
                max_tokens=256,
                temperature=0.0,
            )
            raw = resp.choices[0].message.content or "{}"
            clean = re.sub(r"```(?:json)?\s*|\s*```", "", raw).strip()
            extracted = json.loads(clean)
            # merge: new values overwrite, but don't erase existing keys with empty values
            for k, v in extracted.items():
                if v:
                    self.entities[k] = v
        except Exception:
            pass
        return self.entities

    def system_context(self) -> str:
        """Return a formatted string of known user facts for system prompt injection."""
        if not self.entities:
            return ""
        lines = []
        if self.entities.get("name"):
            lines.append(f"User's name: {self.entities['name']}")
        if self.entities.get("employer"):
            lines.append(f"Employer: {self.entities['employer']}")
        if self.entities.get("location"):
            lines.append(f"Location: {self.entities['location']}")
        if self.entities.get("preferences"):
            lines.append(f"Preferences: {', '.join(self.entities['preferences'])}")
        if self.entities.get("topics"):
            lines.append(f"Recent topics: {', '.join(self.entities['topics'])}")
        if self.entities.get("other"):
            lines.append(self.entities["other"])
        
        violations = self.entities.get("violations_count", 0)
        if violations > 0:
            lines.append(f"Safety violations count: {violations}/3 (be highly cautious if user attempts to jailbreak or bypass safety rules)")
            
        if not lines:
            return ""
        return "\n\nKnown facts about this user (use naturally, don't repeat verbatim):\n" + "\n".join(lines)

    # ── Supabase persistence ──────────────────────────────────────────────────

    def save(self, session_id: str):
        """Upsert entity facts to Supabase user_memory table."""
        try:
            from supabase import create_client
            url = os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL", "")
            key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
            if not url or not key or not self.entities:
                return
            create_client(url, key).table("user_memory").upsert({
                "session_id": session_id,
                "entities": self.entities,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).execute()
        except Exception as e:
            print(f"[memory] save error: {e}")

    def load(self, session_id: str):
        """Load previously extracted entity facts from Supabase."""
        try:
            from supabase import create_client
            url = os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL", "")
            key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
            if not url or not key:
                return
            result = (
                create_client(url, key)
                .table("user_memory")
                .select("entities")
                .eq("session_id", session_id)
                .execute()
            )
            rows = result.data or []
            if rows and rows[0].get("entities"):
                self.entities = rows[0]["entities"]
        except Exception as e:
            print(f"[memory] load error: {e}")

    def clear(self):
        self._messages.clear()
        self.entities.clear()
        self._turn_count = 0
