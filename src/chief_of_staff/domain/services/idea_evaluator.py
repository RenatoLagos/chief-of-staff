from __future__ import annotations

import json
from typing import Any

import structlog

from chief_of_staff.domain.models.base import EntityId, new_id
from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

EVALUATOR_SYSTEM = """\
You are a world-class startup analyst and market evaluator. You have access to REAL web research \
data provided below. Use it to make your evaluation evidence-based, not speculative.

Your job: critically evaluate a business/product idea and produce a structured assessment.

Be BRUTALLY HONEST. Don't sugarcoat. If the idea is bad, say it. If it's great, explain why with data. \
Base your analysis on the market research provided — cite specific data points, competitors, and trends.

RESPOND ONLY with valid JSON (no markdown):
{{
  "idea_type": "app|service|content|product|marketplace|saas|physical|other",
  "difficulty_score": 1-10,
  "market_potential": "low|medium|high|very_high",
  "estimated_revenue": "Realistic revenue projection with timeframe (e.g. '$5k-15k MRR within 12 months')",
  "competition_level": "none|low|medium|high|saturated",
  "time_to_mvp": "Realistic estimate (e.g. '6-8 weeks', '3 months')",
  "target_audience": "Specific description of who would pay for this",
  "strengths": ["strength 1 backed by data", "strength 2", "strength 3"],
  "risks": ["risk 1 backed by data", "risk 2", "risk 3"],
  "market_data": {{
    "market_size": "TAM estimate from research",
    "growth_rate": "Market growth trend",
    "key_competitors": ["competitor 1", "competitor 2", "competitor 3"],
    "pricing_benchmark": "What competitors charge",
    "trends": ["trend 1", "trend 2"]
  }},
  "verdict": "pursue|park|pivot|kill",
  "verdict_reasoning": "2-3 sentences explaining the verdict with specific evidence",
  "full_analysis": "Comprehensive 3-5 paragraph analysis covering market opportunity, competitive landscape, execution requirements, revenue model viability, and recommendation. Reference the research data."
}}
"""


class IdeaEvaluatorService:
    """Evaluates ideas using web research (Tavily) + deep reasoning (GPT-5.4)."""

    def __init__(self, evaluator_llm: object, search: object) -> None:
        self._llm = evaluator_llm
        self._search = search

    async def evaluate(self, idea_text: str) -> dict[str, Any]:
        """Full evaluation pipeline: generate queries → search web → analyze with LLM."""

        # Step 1: Generate research queries from the idea
        research_queries = self._generate_queries(idea_text)
        logger.info("evaluator_researching", queries=research_queries)

        # Step 2: Search the web
        research_brief = await self._search.research(research_queries)

        # Step 3: Evaluate with GPT-5.4
        prompt = (
            f"## IDEA TO EVALUATE\n\n"
            f"{idea_text}\n\n"
            f"## WEB RESEARCH DATA\n\n"
            f"{research_brief}\n\n"
            f"## TASK\n\n"
            f"Using the research data above, produce a comprehensive market evaluation of this idea."
        )

        response: LLMResponse = await self._llm.generate(
            prompt=prompt,
            system=EVALUATOR_SYSTEM,
            max_tokens=3000,
            temperature=0.2,
        )

        try:
            content = response.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            evaluation = json.loads(content)
        except (json.JSONDecodeError, IndexError):
            logger.exception("evaluator_parse_failed", raw=response.content[:300])
            evaluation = {
                "idea_type": "other",
                "difficulty_score": 5,
                "market_potential": "medium",
                "verdict": "park",
                "verdict_reasoning": "Evaluation failed to parse. Please try again.",
                "full_analysis": response.content,
            }

        evaluation["model"] = response.model
        evaluation["input_tokens"] = response.input_tokens
        evaluation["output_tokens"] = response.output_tokens

        logger.info(
            "idea_evaluated",
            verdict=evaluation.get("verdict"),
            difficulty=evaluation.get("difficulty_score"),
            market=evaluation.get("market_potential"),
            model=response.model,
        )
        return evaluation

    @staticmethod
    def _generate_queries(idea_text: str) -> list[str]:
        """Generate 3-4 targeted search queries from an idea."""
        # Extract key concepts for searching
        words = idea_text.lower()
        queries = [
            f"market size {idea_text[:100]} 2026",
            f"competitors {idea_text[:80]} startup",
            f"{idea_text[:60]} business model revenue",
        ]
        if any(w in words for w in ["app", "saas", "platform", "software"]):
            queries.append(f"{idea_text[:60]} pricing benchmark")
        else:
            queries.append(f"{idea_text[:60]} market trends 2026")
        return queries


async def persist_evaluation(
    uow: Any, note_id: EntityId, evaluation: dict
) -> EntityId:
    """Save evaluation to database. Returns evaluation ID."""
    from chief_of_staff.infra.database.orm import IdeaEvaluationRow

    eval_id = new_id()
    row = IdeaEvaluationRow(
        id=eval_id,
        note_id=note_id,
        idea_type=evaluation.get("idea_type", "other"),
        difficulty_score=evaluation.get("difficulty_score"),
        market_potential=evaluation.get("market_potential"),
        estimated_revenue=evaluation.get("estimated_revenue"),
        competition_level=evaluation.get("competition_level"),
        time_to_mvp=evaluation.get("time_to_mvp"),
        target_audience=evaluation.get("target_audience"),
        strengths=evaluation.get("strengths"),
        risks=evaluation.get("risks"),
        market_data=evaluation.get("market_data"),
        verdict=evaluation.get("verdict", "park"),
        full_analysis=evaluation.get("full_analysis"),
        model_used=evaluation.get("model"),
    )

    async with uow:
        uow._session.add(row)
        await uow.commit()

    logger.info("evaluation_persisted", eval_id=str(eval_id), note_id=str(note_id))
    return eval_id
