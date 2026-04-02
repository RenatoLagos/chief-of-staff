from __future__ import annotations

import json

import structlog

from chief_of_staff.domain.models.intent import Action, Category, Intent
from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

CLASSIFIER_SYSTEM_PROMPT = """\
You are an intent classifier for a personal assistant system. Your job is to analyze the user's message and determine:

1. **action**: What should the system DO with this message?
   - "store": The user is telling you something to REMEMBER (an idea, task, expense, workout log, journal entry, etc.)
   - "query": The user is ASKING about something previously stored, or wants a summary/review of past data
   - "chat": The user is just having a conversation, asking a general question, or giving a command that doesn't need storage

2. **category**: If action is "store", what TYPE of information is it?
   - "task": Something to do, an action item, a to-do (e.g., "remind me to buy milk", "I need to call the dentist")
   - "idea": A new concept, thought, or creative insight (e.g., "I just thought of an app for habit tracking")
   - "project": Information about an ongoing project, its status, or decisions (e.g., "Project X is paused", "We decided to use React")
   - "expense": Financial information, spending, budget notes (e.g., "I spent $50 on groceries")
   - "workout": Exercise, fitness, health activity (e.g., "Did 30 min cardio today", "Ran 5km")
   - "journal": Personal reflection, emotions, diary-like entries (e.g., "I'm feeling exhausted lately", "Today was a good day")
   - "reminder": Something to be reminded of at a specific time or context (e.g., "Remind me Friday to check the report")
   - "reference": A fact, link, contact info, or piece of knowledge to save (e.g., "Juan's phone is 555-1234", "The API endpoint is...")
   - "uncategorized": Doesn't clearly fit any category above — save it anyway for manual review
   If action is "query" or "chat", set category to "uncategorized".

3. **confidence**: How confident are you in this classification? (0.0 to 1.0)

4. **reasoning**: One brief sentence explaining your classification decision.

IMPORTANT RULES:
- When in doubt between "store" and "chat", lean toward "store" — it's better to save something unnecessary than to lose something important.
- If the message contains BOTH something to store AND a question, classify as "store" — the system will handle the response separately.
- Messages in any language should be classified the same way.

Respond ONLY with valid JSON, no markdown, no explanation outside the JSON:
{"action": "store|query|chat", "category": "...", "confidence": 0.0-1.0, "reasoning": "..."}
"""


class ClassifierService:
    def __init__(self, classifier_llm: object) -> None:
        self._llm = classifier_llm

    async def classify(self, text: str) -> Intent:
        response: LLMResponse = await self._llm.generate(
            prompt=text,
            system=CLASSIFIER_SYSTEM_PROMPT,
            max_tokens=200,
            temperature=0.0,
        )

        try:
            parsed = json.loads(response.content.strip())
            intent = Intent(
                action=Action(parsed["action"]),
                category=Category(parsed["category"]),
                confidence=float(parsed["confidence"]),
                reasoning=parsed.get("reasoning", ""),
            )
        except (json.JSONDecodeError, KeyError, ValueError) as e:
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
            reasoning=intent.reasoning,
        )
        return intent
