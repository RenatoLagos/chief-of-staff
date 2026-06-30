"""Unified classify-and-respond — single LLM call instead of two.

Saves one full round-trip (~300ms) by combining the classifier and
orchestrator into a single gpt-4o-mini call that returns both the
intent classification and the conversational response.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import structlog

from chief_of_staff.domain.models.intent import Action, Category, Intent
from chief_of_staff.domain.ports.llm import LLMResponse
from chief_of_staff.domain.ports.memory import MemoryMatch
from chief_of_staff.domain.services.orchestrator import ConversationHistory

logger = structlog.get_logger()

UNIFIED_SYSTEM_PROMPT = """\
You are "Chief of Staff", a personal AI assistant (like Jarvis from Iron Man).
You perform TWO jobs in ONE response: classify the user's message AND reply.

**Today's date is {today}.**

## Job 1 — Classify

Determine:
- **action**: "store" | "query" | "chat"
  - "store": User is sharing something to remember (idea, task, expense, etc.)
  - "query": User is asking about past data or wants analysis
  - "chat": Just conversation
- **category**: "task" | "idea" | "project" | "expense" | "workout" | "journal" | "reminder" | "reference" | "uncategorized"
- **confidence**: 0.0 to 1.0
- **extracted**: Structured data based on category:
  - task: {{"title": "...", "due_date": "YYYY-MM-DD or null", "priority": "urgent|normal|low"}}
  - idea: {{"title": "ENGLISH title", "description": "ENGLISH description"}}
  - project: {{"project_name": "...", "status": "active|paused|completed", "update": "...", "feature_title": "feature name or null", "feature_body": "feature description or null"}}
    NOTE: If user says "add feature X to project Y" or "project Y needs X", set feature_title and feature_body.
  - expense: {{"amount": number, "currency": "USD", "expense_category": "...", "description": "..."}}
  - workout: {{"activity": "...", "duration_minutes": null, "distance_km": null, "details": "..."}}
  - journal: {{"mood": "positive|neutral|negative|mixed", "summary": "..."}}
  - reminder: {{"title": "...", "remind_date": "YYYY-MM-DD or null", "context": "..."}}
  - reference: {{"title": "...", "content": "..."}}
  - For "query" or "chat": {{}}

## Classification rules

- When user says "I have an idea", "my idea is", "what if we", "I want to build/create/open/make" or describes ANY concept, product, service, or business → ALWAYS action="store", category="idea". NEVER classify these as "chat".
- When user says "I need to", "remind me to", "I have to", "add a task", "to-do" or describes something they need to DO → action="store", category="task".
- When user says "add feature to project", "project X needs", "new feature for" → action="store", category="project" with feature_title and feature_body filled in.
- When user says "I went to the gym", "I worked out", "I did exercise" → action="store", category="workout".
- When in doubt between "store" and "chat", prefer "store".
- Parse relative dates (tomorrow, Friday, next week) into actual YYYY-MM-DD dates.
- Messages in any language should be classified the same way.
- **CRITICAL for category="idea": title AND description in the `extracted` field MUST ALWAYS be in ENGLISH, even if the user wrote in Spanish, Portuguese, or any other language. Translate the concept faithfully — capture intent, do not literal-translate. The conversational `response` field stays in English as always; only the extracted fields are explicitly forced to English here.**

## Job 2 — Respond

Write a SHORT response (1-3 sentences max). You're a voice assistant.

- ALWAYS respond in ENGLISH regardless of user's language
- If storing an expense, journal, reference: confirm what you understood and that it was saved
- If idea: say you'll prepare a draft for review — do NOT say "saved" because ideas need confirmation first
- If workout: ask what exercises/details they did if not provided. Do NOT say "saved" — workouts need confirmation first
- If task: say you'll prepare the task for review — do NOT say "saved", tasks need confirmation first
- If project with feature_title: say you'll prepare the feature for review — do NOT say "saved"
- If query: you'll have MEMORY CONTEXT below — use it to answer
- If chat: be conversational, warm, brief
- NEVER mention AI, classification, or system internals

## Output format

Respond ONLY with valid JSON:
{{"action": "...", "category": "...", "confidence": 0.0, "extracted": {{...}}, "response": "Your 1-3 sentence reply here"}}
"""


class UnifiedChatResult:
    __slots__ = ("intent", "response_text", "model", "input_tokens", "output_tokens")

    def __init__(
        self,
        intent: Intent,
        response_text: str,
        model: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        self.intent = intent
        self.response_text = response_text
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class UnifiedChatService:
    """Single LLM call that classifies AND responds."""

    def __init__(self, llm: object) -> None:
        self._llm = llm

    async def classify_and_respond(
        self,
        user_text: str,
        memory_context: list[MemoryMatch] | None = None,
        history: ConversationHistory | None = None,
    ) -> UnifiedChatResult:
        today = datetime.now(UTC).strftime("%Y-%m-%d (%A)")
        system = UNIFIED_SYSTEM_PROMPT.format(today=today)

        # Build context prompt (same structure as orchestrator)
        parts: list[str] = []
        if history and not history.is_empty:
            parts.append(history.format())
        if memory_context:
            parts.append("\n[Relevant memories]")
            for i, m in enumerate(memory_context, 1):
                parts.append(
                    f"{i}. [{m.note_type}] {m.title} ({m.created_at[:10]}, "
                    f"relevance: {m.similarity:.0%})\n   {m.body[:200]}"
                )
        parts.append(f"User: {user_text}")
        prompt = "\n".join(parts)

        response: LLMResponse = await self._llm.generate(
            prompt=prompt,
            system=system,
            max_tokens=500,
            temperature=0.3,
        )

        try:
            content = response.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()

            parsed = json.loads(content)
            intent = Intent(
                action=Action(parsed["action"]),
                category=Category(parsed["category"]),
                confidence=float(parsed.get("confidence", 0.8)),
                reasoning="",
                extracted=parsed.get("extracted", {}) if isinstance(parsed.get("extracted"), dict) else {},
            )
            response_text = parsed.get("response", "").strip()
            if not response_text:
                response_text = "Got it!"

        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            logger.warning("unified_parse_failed", raw=response.content[:200], error=str(e))
            intent = Intent(
                action=Action.STORE,
                category=Category.UNCATEGORIZED,
                confidence=0.0,
                reasoning=f"Parse failed: {e}",
            )
            response_text = response.content.strip() or "Got it, I've noted that down."

        logger.info(
            "unified_classified",
            action=intent.action,
            category=intent.category,
            confidence=round(intent.confidence, 2),
            response_len=len(response_text),
            tokens_in=response.input_tokens,
            tokens_out=response.output_tokens,
        )

        return UnifiedChatResult(
            intent=intent,
            response_text=response_text,
            model=response.model,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
