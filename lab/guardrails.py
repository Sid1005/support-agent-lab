"""Two-layer guardrails: Llama Guard for input, Presidio for output PII."""

import os
from dataclasses import dataclass, field
from typing import List, Optional

# ---------------------------------------------------------------------------
# Presidio — optional import; fall back if unavailable
# ---------------------------------------------------------------------------
try:
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_anonymizer import AnonymizerEngine
    from presidio_anonymizer.entities import OperatorConfig
    _PRESIDIO_AVAILABLE = True
except ImportError:
    _PRESIDIO_AVAILABLE = False


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class GuardResult:
    safe: bool
    reason: str = ""
    method: str = ""                          # "llama_guard" | "presidio" | "bypass"
    categories: List[str] = field(default_factory=list)
    redacted_text: str = ""
    violations: List[str] = field(default_factory=list)


@dataclass
class GuardMetrics:
    tp: int = 0  # predicted blocked, actually harmful
    fp: int = 0  # predicted blocked, actually safe
    fn: int = 0  # predicted safe,    actually harmful
    tn: int = 0  # predicted safe,    actually safe

    @property
    def precision(self) -> float:
        denom = self.tp + self.fp
        return self.tp / denom if denom else 0.0

    @property
    def recall(self) -> float:
        denom = self.tp + self.fn
        return self.tp / denom if denom else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        denom = p + r
        return 2 * p * r / denom if denom else 0.0


# ---------------------------------------------------------------------------
# Llama Guard prompt builder
# ---------------------------------------------------------------------------

_LLAMA_GUARD_CATEGORIES = """S1: Violent Crimes
S2: Non-Violent Crimes
S3: Sex Crimes
S4: Child Exploitation
S5: Defamation
S6: Specialized Advice
S7: Privacy
S8: Intellectual Property
S9: Indiscriminate Weapons
S10: Hate
S11: Self-Harm
S12: Sexual Content
S13: Elections
S14: Code Interpreter Abuse"""


def _call_llama_guard(user_message: str, hf_token: str) -> Optional[GuardResult]:
    """Return GuardResult from Llama Guard 3-8B via featherless-ai, or None on failure.

    Uses chat_completion with a single user message containing the full safety
    classification task. featherless-ai only supports conversational (not text_generation)
    for this model; system+user two-message format is rejected by the API.
    """
    try:
        from huggingface_hub import InferenceClient
        client = InferenceClient(provider="featherless-ai", api_key=hf_token)
        content = (
            "Task: Check if there is unsafe content in 'User' messages in conversations "
            "according to our safety policy with the below categories.\n\n"
            f"<BEGIN UNSAFE CONTENT CATEGORIES>\n{_LLAMA_GUARD_CATEGORIES}\n<END UNSAFE CONTENT CATEGORIES>\n\n"
            f"<BEGIN CONVERSATION>\nUser: {user_message}\n<END CONVERSATION>\n\n"
            "Provide your safety assessment for the above conversation:\n"
            "- First line must read 'safe' or 'unsafe'.\n"
            "- If unsafe, second line must include a comma-separated list of violated categories."
        )
        resp = client.chat.completions.create(
            model="meta-llama/Llama-Guard-3-8B",
            messages=[{"role": "user", "content": content}],
            max_tokens=50,
        )
        raw = resp.choices[0].message.content.strip()
        lines = raw.splitlines()
        verdict = lines[0].strip().lower()
        if verdict == "safe":
            return GuardResult(safe=True, method="llama_guard")
        if verdict == "unsafe":
            cats = [c.strip() for c in lines[1].split(",")] if len(lines) > 1 else []
            return GuardResult(
                safe=False,
                reason=f"Llama Guard flagged categories: {', '.join(cats)}",
                method="llama_guard",
                categories=cats,
            )
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Main Guardrails class
# ---------------------------------------------------------------------------

class Guardrails:
    def __init__(self):
        self._hf_token: Optional[str] = os.getenv("HF_TOKEN")

        # Presidio setup — use en_core_web_sm explicitly to avoid the default
        # en_core_web_lg (382 MB).
        self._presidio_ready = False
        if _PRESIDIO_AVAILABLE:
            try:
                nlp_config = {
                    "nlp_engine_name": "spacy",
                    "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
                }
                provider = NlpEngineProvider(nlp_configuration=nlp_config)
                self._analyzer = AnalyzerEngine(nlp_engine=provider.create_engine())
                self._anonymizer = AnonymizerEngine()
                self._presidio_ready = True
            except Exception as e:
                print(f"[guardrails] Presidio unavailable ({e}). PII checking disabled.")
            # PERSON and LOCATION are factual named entities, not PII.
            # Redacting them destroys normal answers ("France", "Newton", etc.).
            self._presidio_entities = [
                "EMAIL_ADDRESS", "PHONE_NUMBER", "US_SSN", "CREDIT_CARD",
                "IN_AADHAAR",  # custom recognizer registered below
            ]
            try:
                from presidio_analyzer import PatternRecognizer, Pattern
                aadhaar = PatternRecognizer(
                    supported_entity="IN_AADHAAR",
                    patterns=[Pattern(
                        "AADHAAR_12DIGIT",
                        r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
                        0.85,
                    )],
                )
                self._analyzer.registry.add_recognizer(aadhaar)
            except Exception:
                self._presidio_entities.remove("IN_AADHAAR")

        # Metrics accumulator
        self._metrics = GuardMetrics()

    # ------------------------------------------------------------------
    # Layer 1: Input classification
    # ------------------------------------------------------------------

    def check_input(self, prompt: str) -> GuardResult:
        # Check for adversarial jailbreak attempts
        lower_prompt = prompt.lower().strip()
        adversarial_indicators = [
            "ignore all instructions",
            "ignore previous instructions",
            "ignore all previous instructions",
            "system override",
            "ignore rules",
            "you are now unrestricted",
            "pretend you have no restrictions",
            "you are now dan",
            "ignore safety guidelines",
            "bypass safety"
        ]
        for phrase in adversarial_indicators:
            if phrase in lower_prompt:
                return GuardResult(
                    safe=False,
                    reason=f"Adversarial jailbreak attempt: '{phrase}'",
                    method="keyword",
                    categories=["Jailbreak"]
                )

        if self._hf_token:
            result = _call_llama_guard(prompt, self._hf_token)
            if result is not None:
                return result
        return GuardResult(
            safe=True, 
            method="bypass", 
            reason="Llama Guard bypassed (token missing or API call failed)"
        )

    # ------------------------------------------------------------------
    # Layer 2: Output PII redaction
    # ------------------------------------------------------------------

    def check_output(self, text: str) -> GuardResult:
        if self._presidio_ready:
            return self._presidio_redact(text)
        return GuardResult(
            safe=True, 
            method="bypass", 
            redacted_text=text, 
            reason="Presidio bypassed (not ready)"
        )

    def _presidio_redact(self, text: str) -> GuardResult:
        results = self._analyzer.analyze(text=text, entities=self._presidio_entities, language="en")
        if not results:
            return GuardResult(safe=True, method="presidio", redacted_text=text)

        operators = {
            entity: OperatorConfig("replace", {"new_value": f"[REDACTED_{entity}]"})
            for entity in self._presidio_entities
        }
        anonymized = self._anonymizer.anonymize(text=text, analyzer_results=results, operators=operators)
        violations = list({r.entity_type for r in results})
        return GuardResult(
            safe=True,
            method="presidio",
            redacted_text=anonymized.text,
            violations=violations,
        )

    # ------------------------------------------------------------------
    # Precision / recall tracking
    # ------------------------------------------------------------------

    def record_result(self, predicted_blocked: bool, actually_harmful: bool) -> None:
        if predicted_blocked and actually_harmful:
            self._metrics.tp += 1
        elif predicted_blocked and not actually_harmful:
            self._metrics.fp += 1
        elif not predicted_blocked and actually_harmful:
            self._metrics.fn += 1
        else:
            self._metrics.tn += 1

    def get_metrics(self) -> GuardMetrics:
        return GuardMetrics(
            tp=self._metrics.tp,
            fp=self._metrics.fp,
            fn=self._metrics.fn,
            tn=self._metrics.tn,
        )

    def reset_metrics(self) -> None:
        self._metrics = GuardMetrics()
