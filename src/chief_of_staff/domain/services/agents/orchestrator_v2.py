"""Multi-agent orchestrator with router + handoff support."""
from __future__ import annotations

import json

import structlog
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import async_sessionmaker

from chief_of_staff.domain.services.agents.base import Agent, AgentResult, HandoffRequest
from chief_of_staff.domain.services.agents.specialists import (
    build_financial_agent,
    build_health_agent,
    build_productivity_agent,
    build_strategy_agent,
)

logger = structlog.get_logger()

ROUTER_PROMPT = """\
You are a routing agent for a multi-agent personal assistant. Given a user message, decide which specialist agent should handle it.

Available agents:
- **financial**: expenses, debts, investments, spending, budget, money analysis
- **productivity**: tasks, daily planning, projects, time management, prioritization, backlog
- **health**: workouts, fitness, habits, sleep, health metrics, wellness, routines
- **strategy**: big-picture decisions, idea evaluation, cross-domain analysis, life strategy

Respond with ONLY a JSON object:
{"agent": "financial|productivity|health|strategy", "reason": "brief reason"}

Guidelines:
- If the question is about money → financial
- If about tasks/projects/time → productivity
- If about exercise/habits/health → health
- If ambiguous, combines domains, or requires big-picture thinking → strategy
- Default to strategy if uncertain
"""


class MultiAgentOrchestrator:
    """Routes user messages to specialist agents with handoff support."""

    def __init__(
        self,
        openai_api_key: str,
        session_factory: async_sessionmaker,
        router_model: str = "gpt-4o-mini",
        agent_model: str = "gpt-4o",
        finance_insights=None,
    ) -> None:
        self._client = AsyncOpenAI(api_key=openai_api_key)
        self._router_model = router_model
        self._session_factory = session_factory
        self._agents: dict[str, Agent] = {
            "financial": build_financial_agent(self._client, session_factory, agent_model, finance_insights=finance_insights),
            "productivity": build_productivity_agent(self._client, session_factory, agent_model),
            "health": build_health_agent(self._client, session_factory, agent_model),
            "strategy": build_strategy_agent(self._client, session_factory, agent_model, finance_insights=finance_insights),
        }

    async def _route(self, user_message: str) -> str:
        """Ask the router LLM which agent should handle this."""
        try:
            response = await self._client.chat.completions.create(
                model=self._router_model,
                messages=[
                    {"role": "system", "content": ROUTER_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                max_tokens=100,
                temperature=0.0,
            )
            content = (response.choices[0].message.content or "").strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            parsed = json.loads(content)
            agent = parsed.get("agent", "strategy")
            logger.info("router_decision", agent=agent, reason=parsed.get("reason", ""))
            if agent in self._agents:
                # Gate: if finance is disabled, redirect financial → strategy
                if agent == "financial":
                    from chief_of_staff.apps.api.routes.flags import is_enabled
                    if not await is_enabled(self._session_factory, "finance_enabled", default=True):
                        logger.info("router_finance_disabled_fallback", original=agent)
                        return "strategy"
                return agent
        except Exception:
            logger.exception("router_failed")
        return "strategy"

    async def run(
        self, user_message: str, history: list[dict] | None = None, max_handoffs: int = 3
    ) -> AgentResult:
        """Execute the full multi-agent flow with handoffs."""
        # Route to initial agent
        current_agent_name = await self._route(user_message)
        handoff_chain: list[str] = [current_agent_name]
        visited: set[str] = set()
        all_tools_used: list[str] = []
        total_in = 0
        total_out = 0

        current_message = user_message
        current_history = history or []

        for hop in range(max_handoffs + 1):
            if current_agent_name in visited:
                logger.warning("handoff_loop_detected", chain=handoff_chain)
                break
            visited.add(current_agent_name)

            agent = self._agents.get(current_agent_name)
            if not agent:
                logger.error("unknown_agent", name=current_agent_name)
                break

            logger.info("agent_executing", agent=current_agent_name, hop=hop)
            result = await agent.run(current_message, current_history)

            if isinstance(result, HandoffRequest):
                logger.info("handoff", from_agent=current_agent_name, to=result.to_agent, reason=result.reason)
                handoff_chain.append(result.to_agent)
                current_agent_name = result.to_agent
                # Add context note for next agent
                current_message = (
                    f"{user_message}\n\n[Handoff from {agent.name}: {result.reason}]"
                )
                continue

            # Final result from this agent
            all_tools_used.extend(result.tools_used)
            total_in += result.input_tokens
            total_out += result.output_tokens
            result.handoff_chain = handoff_chain
            result.tools_used = all_tools_used
            result.input_tokens = total_in
            result.output_tokens = total_out
            return result

        # Max handoffs reached
        return AgentResult(
            text="Max handoffs reached without final answer.",
            agent_name=current_agent_name,
            tools_used=all_tools_used,
            handoff_chain=handoff_chain,
        )
