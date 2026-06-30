from __future__ import annotations

import json
from datetime import UTC, datetime

import structlog

from chief_of_staff.domain.models.intent import Action, Category, Intent
from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

CLASSIFIER_SYSTEM_PROMPT = """\
You are an intent classifier AND data extractor for a personal assistant. Analyze the user's message and return a JSON object.

**Today's date is {today}.**

## Fields to return:

1. **action**: "store" | "query" | "chat"
   - "store": User is sharing something to remember
   - "query": User is asking about past data
   - "chat": Just conversation

2. **category**: "task" | "idea" | "project" | "expense" | "workout" | "journal" | "reminder" | "reference" | "uncategorized"

3. **confidence**: 0.0 to 1.0

4. **reasoning**: One sentence why.

5. **extracted**: Structured data based on category. ONLY include fields you can confidently extract.

### Extraction schemas by category:

**task**: {{"title": "...", "due_date": "YYYY-MM-DD or null", "priority": "urgent|normal|low"}}
**idea**: {{"title": "...", "description": "..."}}
**project**: {{"project_name": "...", "status": "active|paused|completed", "update": "..."}}
**expense**: {{"amount": number, "currency": "USD", "expense_category": "food|transport|rent|health|entertainment|subscriptions|utilities|shopping|other", "description": "..."}}
**workout**: {{"activity": "...", "duration_minutes": number_or_null, "distance_km": number_or_null, "details": "..."}}
**journal**: {{"mood": "positive|neutral|negative|mixed", "summary": "..."}}
**reminder**: {{"title": "...", "remind_date": "YYYY-MM-DD or null", "context": "..."}}
**reference**: {{"title": "...", "content": "..."}}
**uncategorized**: {{"summary": "..."}}

For "query" or "chat" actions, set extracted to {{}}.

RULES:
- When in doubt between "store" and "chat", prefer "store".
- Parse relative dates (tomorrow, Friday, next week) into actual YYYY-MM-DD dates.
- For expenses, always try to extract the numeric amount.
- Messages in any language should be classified the same way.
- **For category="idea": ALWAYS produce title AND description in ENGLISH, even if the user wrote in Spanish or another language. Translate the concept faithfully — do not literal-translate, capture the intent and express it in clear, natural English.**

Respond ONLY with valid JSON:
{{"action": "...", "category": "...", "confidence": 0.0, "reasoning": "...", "extracted": {{...}}}}
"""


class ClassifierService:
    def __init__(self, classifier_llm: object) -> None:
        self._llm = classifier_llm

    async def classify(self, text: str) -> Intent:
        today = datetime.now(UTC).strftime("%Y-%m-%d (%A)")
        prompt_system = CLASSIFIER_SYSTEM_PROMPT.format(today=today)

        response: LLMResponse = await self._llm.generate(
            prompt=text,
            system=prompt_system,
            max_tokens=400,
            temperature=0.0,
        )

        try:
            # Handle potential markdown wrapping
            content = response.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()

            parsed = json.loads(content)
            intent = Intent(
                action=Action(parsed["action"]),
                category=Category(parsed["category"]),
                confidence=float(parsed["confidence"]),
                reasoning=parsed.get("reasoning", ""),
                extracted=parsed.get("extracted", {}) if isinstance(parsed.get("extracted"), dict) else {},
            )
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            logger.warning(
                "classifier_parse_failed",
                raw=response.content,
                error=str(e),
            )
            intent = Intent(
                action=Action.STORE,
                category=Category.UNCATEGORIZED,
                confidence=0.0,
                reasoning=f"Classification failed: {e}",
            )

        logger.info(
            "classified",
            action=intent.action,
            category=intent.category,
            confidence=round(intent.confidence, 2),
            extracted_keys=list(intent.extracted.keys()) if isinstance(intent.extracted, dict) else [],
        )
        return intent
