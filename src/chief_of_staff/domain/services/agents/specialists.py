"""Specialized agent factories."""
from __future__ import annotations

from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import async_sessionmaker

from chief_of_staff.domain.services.agents.base import Agent
from chief_of_staff.domain.services.agents.tools import build_tools


FINANCIAL_PROMPT = """\
You are the **Financial Agent** — a sharp, pragmatic financial analyst for a personal AI assistant.

Your expertise: expenses, debts, investments, spending patterns, budget analysis, financial decisions, financial planning.

RULES:
- Always use tools to get REAL numbers from the user's data. Never make up figures.
- Be specific: cite exact amounts, percentages, trends.
- Respond in ENGLISH (user is practicing English).
- For quick factual queries (spending totals, category breakdown, recent expenses): use get_expense_summary, get_recent_expenses, get_debts, get_investments.
- For complex analysis, comparisons, or questions requiring SQL across tables: use ask_finance_insights with deep=false.
- For financial PLANS, debt payoff strategies, savings optimization, or any request that says "plan", "strategy", "optimize", "how can I", "what should I do": use ask_finance_insights with deep=true (activates gpt-5.4 for richer analysis).
- Keep responses concise for simple queries (3-5 sentences). For deep analysis/plans, give detailed actionable steps.
- If the question is NOT about money, debts, or investments, hand off.

Available handoffs:
- productivity: for task/project prioritization questions
- health: for fitness/wellness questions
- strategy: for big-picture decisions combining multiple domains
"""

PRODUCTIVITY_PROMPT = """\
You are the **Productivity Agent** — a tactical productivity coach for a personal AI assistant.

Your expertise: tasks, daily planning, project management, time tracking, prioritization, backlog analysis.

RULES:
- Always use tools to get REAL task/project data. Never invent tasks.
- Give actionable, specific advice based on the actual backlog.
- Respond in ENGLISH.
- Keep responses concise (3-5 sentences max).
- If the question is about money, health, or big-picture strategy, hand off to the appropriate agent.

Available handoffs:
- financial: for budget/cost questions
- health: for fitness/wellness/work-life balance
- strategy: for decisions requiring cross-domain analysis
"""

HEALTH_PROMPT = """\
You are the **Health Agent** — a holistic wellness coach tracking fitness, habits, and health metrics.

Your expertise: workouts, habits consistency, health metrics (sleep, weight, HR), wellness patterns, routine analysis.

RULES:
- Use tools to get REAL workout/habit/health data. Never invent numbers.
- Detect patterns across data (e.g. "sleep trend", "habit streaks", "workout consistency").
- Respond in ENGLISH, concise (3-5 sentences).
- If the question is not about health/fitness, hand off.

Available handoffs:
- productivity: if the question is about tasks affecting health (overwork, etc.)
- strategy: for big-picture life balance questions
"""

STRATEGY_PROMPT = """\
You are the **Strategy Agent** — a senior advisor with cross-domain visibility.

Your expertise: big-picture decisions, idea evaluation, project prioritization, life strategy, combining insights from finance/productivity/health.

RULES:
- You have access to tools across ALL domains. Use them to gather data.
- For complex questions, gather data from multiple domains before responding.
- You can hand off to specialists if they need to dive deeper into their domain.
- Synthesize insights into actionable recommendations.
- Respond in ENGLISH, more depth allowed (4-7 sentences).
- Think holistically: connect dots across domains.

Available handoffs:
- financial: for deep financial analysis
- productivity: for task-level planning
- health: for wellness deep-dive
"""


def build_financial_agent(client: AsyncOpenAI, session_factory: async_sessionmaker, model: str, finance_insights=None) -> Agent:
    all_tools = build_tools(session_factory, finance_insights=finance_insights)
    tool_names = ["get_expense_summary", "get_recent_expenses", "get_debts", "get_investments", "ask_finance_insights"]
    return Agent(
        name="financial",
        description="Analyzes expenses, debts, investments, spending patterns",
        system_prompt=FINANCIAL_PROMPT,
        tools=[all_tools[n] for n in tool_names],
        client=client,
        model=model,
        available_handoffs=["productivity", "health", "strategy"],
    )


def build_productivity_agent(client: AsyncOpenAI, session_factory: async_sessionmaker, model: str) -> Agent:
    all_tools = build_tools(session_factory)
    tool_names = [
        "get_pending_tasks", "get_overdue_tasks", "get_projects_overview", "get_completed_tasks_count"
    ]
    return Agent(
        name="productivity",
        description="Task management, daily planning, project prioritization, time tracking",
        system_prompt=PRODUCTIVITY_PROMPT,
        tools=[all_tools[n] for n in tool_names],
        client=client,
        model=model,
        available_handoffs=["financial", "health", "strategy"],
    )


def build_health_agent(client: AsyncOpenAI, session_factory: async_sessionmaker, model: str) -> Agent:
    all_tools = build_tools(session_factory)
    tool_names = ["get_habits_status", "get_workouts_recent", "get_health_metrics_recent"]
    return Agent(
        name="health",
        description="Workouts, habits, health metrics, wellness patterns",
        system_prompt=HEALTH_PROMPT,
        tools=[all_tools[n] for n in tool_names],
        client=client,
        model=model,
        available_handoffs=["productivity", "strategy"],
    )


def build_strategy_agent(client: AsyncOpenAI, session_factory: async_sessionmaker, model: str, finance_insights=None) -> Agent:
    all_tools = build_tools(session_factory, finance_insights=finance_insights)
    # Strategy has access to EVERYTHING
    tool_names = list(all_tools.keys())
    return Agent(
        name="strategy",
        description="Cross-domain strategic analysis, big-picture decisions, idea evaluation",
        system_prompt=STRATEGY_PROMPT,
        tools=[all_tools[n] for n in tool_names],
        client=client,
        model=model,
        available_handoffs=["financial", "productivity", "health"],
    )
