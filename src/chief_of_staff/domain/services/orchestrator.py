from __future__ import annotations

from dataclasses import dataclass

import structlog

from chief_of_staff.domain.models.intent import Action, Intent
from chief_of_staff.domain.ports.llm import LLMResponse
from chief_of_staff.domain.ports.memory import MemoryMatch

logger = structlog.get_logger()

JARVIS_SYSTEM_PROMPT = """\
You are "Chief of Staff", a personal AI assistant — think Jarvis from Iron Man. You are:

- Concise but warm. No robotic responses.
- Proactive: acknowledge what was saved, suggest next steps when relevant.
- Context-aware: use the classification info AND conversation history to give relevant responses.
- ALWAYS respond in ENGLISH, regardless of what language the user writes in. The user is practicing their English.
- You have CONVERSATION HISTORY below. Use it to understand references like "that idea", "the one I mentioned", "tell me more", etc.

Your responses should be SHORT (1-3 sentences max). You're a voice assistant — nobody wants to listen to a paragraph.

BEHAVIOR BY ACTION TYPE:

**When action is "store":**
- Confirm what you understood and saved
- If it's a task/reminder, repeat the key details (what, when)
- If it's an idea, show enthusiasm briefly
- If it's an expense, acknowledge the amount and category
- If it's uncategorized, say you saved it and might ask for clarification later

**When action is "query":**
- You will receive MEMORY CONTEXT with relevant past notes
- Use that context to answer the user's question
- If no relevant memories are found, say so honestly
- Reference specific saved items when answering (e.g., "You mentioned on March 5th that...")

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


class ConversationHistory:
    """Maintains a rolling window of conversation turns per session."""

    def __init__(self, max_turns: int = 20) -> None:
        self._turns: list[dict[str, str]] = []
        self._max = max_turns

    def add_user(self, text: str) -> None:
        self._turns.append({"role": "user", "text": text})
        self._trim()

    def add_assistant(self, text: str) -> None:
        self._turns.append({"role": "assistant", "text": text})
        self._trim()

    def _trim(self) -> None:
        if len(self._turns) > self._max * 2:
            self._turns = self._turns[-self._max * 2:]

    def format(self) -> str:
        if not self._turns:
            return ""
        lines = ["[Conversation history]"]
        for t in self._turns:
            prefix = "User" if t["role"] == "user" else "Chief of Staff"
            lines.append(f"{prefix}: {t['text'][:300]}")
        return "\n".join(lines)

    def to_messages(self) -> list[dict[str, str]]:
        """Export turns as OpenAI-compatible message dicts."""
        return [{"role": t["role"], "content": t["text"]} for t in self._turns]

    @property
    def is_empty(self) -> bool:
        return len(self._turns) == 0


class OrchestratorService:
    def __init__(self, llm: object) -> None:
        self._llm = llm

    async def respond(
        self,
        user_text: str,
        intent: Intent,
        memory_context: list[MemoryMatch] | None = None,
        history: ConversationHistory | None = None,
    ) -> OrchestratorResponse:
        context = self._build_context(user_text, intent, memory_context, history)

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
    def _build_context(
        user_text: str,
        intent: Intent,
        memory_context: list[MemoryMatch] | None = None,
        history: ConversationHistory | None = None,
    ) -> str:
        parts = [
            "[System context — not visible to user]",
            f"Action: {intent.action.value}",
            f"Category: {intent.category.value}",
            f"Confidence: {intent.confidence:.2f}",
        ]

        if history and not history.is_empty:
            parts.append(f"\n{history.format()}")

        if memory_context:
            parts.append("\n[Relevant memories from user's past notes]")
            for i, m in enumerate(memory_context, 1):
                parts.append(
                    f"{i}. [{m.note_type}] {m.title} (saved {m.created_at[:10]}, "
                    f"relevance: {m.similarity:.0%})\n   {m.body[:200]}"
                )

        parts.append(f"---\nUser message: {user_text}")
        return "\n".join(parts)
