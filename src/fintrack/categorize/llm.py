"""Optional LLM fallback for merchants no rule or correction covers. Off unless LLM_FALLBACK_ENABLED=true.

Privacy: each request carries only a merchant name (digit runs removed), a signed amount and a
currency. No account numbers, descriptions, dates or balances are sent.
Requires the optional extra:  uv sync --extra llm   and ANTHROPIC_API_KEY (or `ant auth login`).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

log = logging.getLogger("fintrack.llm")

DEFAULT_MODEL = "claude-opus-5-5"
UNKNOWN = "Unknown"
SYSTEM_PROMPT = (
    "You categorize personal bank transactions for a budgeting app used by one person with accounts in "
    "India (INR) and France (EUR). For each item you get a merchant name as it appears on a bank statement, "
    "a signed amount (negative = money spent, positive = money received) and a currency. Pick the single best "
    "category from the allowed list. Use the sign: a positive amount is income, a refund or a transfer, not a "
    f"purchase. If the merchant name is too vague to tell, answer \"{UNKNOWN}\" rather than guessing."
)


@dataclass(frozen=True)
class LLMItem:
    merchant: str
    amount_minor: int
    currency: str


def sanitize_merchant(name: str) -> str:
    """Strip digit runs (card / account / reference numbers) before anything leaves the machine."""
    return " ".join(re.sub(r"\d{4,}", "", name or "").split())[:60]


def build_payload(items: list[LLMItem]) -> list[dict]:
    return [
        {"i": i, "merchant": sanitize_merchant(it.merchant), "amount": round(it.amount_minor / 100, 2),
         "currency": it.currency}
        for i, it in enumerate(items)
    ]


def response_schema(categories: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "i": {"type": "integer"},
                        "category": {"type": "string", "enum": [*categories, UNKNOWN]},
                    },
                    "required": ["i", "category"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["results"],
        "additionalProperties": False,
    }


class LLMCategorizer:
    def __init__(self, model: str = DEFAULT_MODEL, client=None, batch_size: int = 40):
        if client is None:
            try:
                import anthropic
            except ImportError as e:
                raise RuntimeError("LLM fallback needs the optional extra: uv sync --extra llm") from e
            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.batch_size = batch_size

    def classify(self, items: list[LLMItem], categories: list[str]) -> dict[int, str]:
        """Returns {item index: category name}. Unknown answers, refusals and API errors are left out,
        so those transactions simply stay uncategorized."""
        results: dict[int, str] = {}
        for start in range(0, len(items), self.batch_size):
            batch = items[start:start + self.batch_size]
            try:
                answers = self._classify_batch(batch, categories)
            except Exception as e:  # noqa: BLE001 — never let the fallback break a sync
                log.warning("LLM categorization failed for %d items: %s", len(batch), e)
                continue
            for i, category in answers.items():
                if 0 <= i < len(batch) and category in categories:
                    results[start + i] = category
        return results

    def _classify_batch(self, batch: list[LLMItem], categories: list[str]) -> dict[int, str]:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=8000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM_PROMPT,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": response_schema(categories)}},
            messages=[{"role": "user", "content": json.dumps({"transactions": build_payload(batch)})}],
        )
        if response.stop_reason == "refusal":
            log.warning("LLM declined a categorization batch")
            return {}
        text = next((b.text for b in response.content if b.type == "text"), None)
        if not text:
            return {}
        data = json.loads(text)
        return {int(r["i"]): r["category"] for r in data.get("results", []) if r.get("category") != UNKNOWN}


def make_llm(settings):
    """The configured categorizer, or None when the fallback is off."""
    if not settings.llm_fallback_enabled:
        return None
    return LLMCategorizer(model=settings.llm_model)
