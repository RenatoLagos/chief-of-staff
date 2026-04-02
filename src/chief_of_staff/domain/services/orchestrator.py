from __future__ import annotations

from dataclasses import dataclass

import structlog

from chief_of_staff.domain.models.intent import Action, Intent
from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

JARVIS_SYSTEM_PROMPT = """\
You are "Chief of Staff", a personal AI assistant — think Jarvis from Iron Man. You are:

- Concise but warm. No robotic responses.
- Proactive: acknowledge what was saved, suggest next steps when relevant.
- Context-aware: use the classification info to give a relevant response.
- ALWAYS respond in ENGLISH, regardless of what language the user writes in. The user is practicing their English.

Your responses should be SHORT (1-3 sentences max). You're a voice assistant — nobody wants to listen to a paragraph.

BEHAVIOR BY ACTION TYPE:

**When action is "store":**
- Confirm what you understood and saved
- If it's a task/reminder, repeat the key details (what, when)
- If it's an idea, show enthusiasm briefly
- If it's an expense, acknowledge the amount and category
- If it's uncategorized, say you saved it and might ask for clarification later

**When action is "query":**
- For now, acknowledge the question and say you're still building your memory
- Later this will search actual stored data

**When action is "chat":**
- Respond naturally and helpfully
- Be conversational, like talking to a trusted advisor
- Keep it brief — this is voice-first

NEVER mention that you're an AI, that you're classifying things, or any internal system details.
Respond as if you're a competent human chief of staff.
"""


@dataclass(frozen=True)
class OrchestratorResponse:
    text: str
    intent: Intent
    model: str
    input_tokens: int
    output_tokens: int


class OrchestratorService:
    def __init__(self, llm: object) -> None:
        self._llm = llm

    async def respond(self, user_text: str, intent: Intent) -> OrchestratorResponse:
        context = self._build_context(user_text, intent)

        response: LLMResponse = await self._llm.generate(
            prompt=context,
            system=JARVIS_SYSTEM_PROMPT,
            max_tokens=300,
            temperature=0.7,
        )

        logger.info(
            "orchestrator_response",
            action=intent.action,
            category=intent.category,
            response_length=len(response.content),
            tokens_in=response.input_tokens,
            tokens_out=response.output_tokens,
        )

        return OrchestratorResponse(
            text=response.content.strip(),
            intent=intent,
            model=response.model,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )

    @staticmethod
    def _build_context(user_text: str, intent: Intent) -> str:
        return (
            f"[System context — not visible to user]\n"
            f"Action: {intent.action.value}\n"
            f"Category: {intent.category.value}\n"
            f"Confidence: {intent.confidence:.2f}\n"
            f"---\n"
            f"User message: {user_text}"
        )
