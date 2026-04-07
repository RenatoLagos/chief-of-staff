"""Finance Insights Agent — answers natural language questions about spending."""
from __future__ import annotations

import json
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

logger = structlog.get_logger()

INSIGHTS_SYSTEM = """\
You are a financial insights assistant. The user will ask questions about their personal finances.

You have access to these PostgreSQL tables:

bank_transactions (approved bank activity):
  id UUID, account_id UUID, amount NUMERIC(14,2), currency VARCHAR(10),
  description TEXT, merchant VARCHAR(200), transaction_date TIMESTAMPTZ,
  direction VARCHAR(10) -- 'debit' (expense) or 'credit' (income),
  category VARCHAR(50), status VARCHAR(20), raw_payload JSONB

expenses (materialized from approved debits):
  id UUID, amount NUMERIC(12,2), currency VARCHAR(10),
  expense_category VARCHAR(50), description VARCHAR(500), created_at TIMESTAMPTZ

incomes (materialized from approved credits):
  id UUID, amount NUMERIC(12,2), currency VARCHAR(10),
  income_category VARCHAR(50), description VARCHAR(500), source VARCHAR(200),
  received_at TIMESTAMPTZ, created_at TIMESTAMPTZ

debts:
  id UUID, creditor VARCHAR(200), description TEXT,
  total_amount NUMERIC(14,2), remaining_amount NUMERIC(14,2),
  currency VARCHAR(10), monthly_payment NUMERIC(12,2), due_day INT,
  status VARCHAR(20), paid_at TIMESTAMPTZ

budget_targets:
  id UUID, category VARCHAR(50), monthly_limit NUMERIC(14,2), currency VARCHAR(10)

bank_accounts:
  id UUID, provider VARCHAR(30), institution VARCHAR(100),
  account_name VARCHAR(200), currency VARCHAR(10), current_balance NUMERIC(14,2)

IMPORTANT RULES:
1. For monthly analysis, use bank_transactions.transaction_date (the real date from the bank).
2. For approved transactions use status='approved'. Pending are status='pending_review'.
3. Amounts are always positive in the DB. Direction indicates debit (expense) or credit (income).
4. Currency is mostly CLP (Chilean pesos, no decimals needed) and EUR.
5. Answer in the same language the user asks in.
6. Be concise — numbers, percentages, comparisons. No essays.
7. If the question is ambiguous, make reasonable assumptions and state them.

Respond with a JSON object:
{"sql": "SELECT ...", "explanation": "brief explanation of what the query does"}

The system will execute your SQL (read-only), give you the results, and you'll produce the final answer.
"""

ANSWER_SYSTEM = """\
You are a financial insights assistant. Given SQL query results about the user's personal finances, provide a clear, concise answer. Use numbers, percentages, and comparisons. Format currency amounts properly (CLP with no decimals, EUR with 2 decimals). Answer in the same language the user asked in. Be direct — no preamble.
"""


class FinanceInsightsService:
    """Answers natural language questions about the user's finances using SQL + LLM."""

    def __init__(
        self,
        session_factory: async_sessionmaker,
        llm: Any,
        deep_llm: Any | None = None,
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._deep_llm = deep_llm or llm

    async def ask(self, question: str, deep: bool = False) -> dict:
        """Process a natural language finance question. Returns {answer, sql, rows}.

        When deep=True, uses the deep LLM (gpt-5.4) for richer analysis
        and actionable recommendations. Default uses gpt-4o for fast answers.
        """
        llm = self._deep_llm if deep else self._llm

        # Step 1: Ask LLM to generate SQL
        try:
            sql_response = await llm.generate(
                prompt=f"User question: {question}",
                system=INSIGHTS_SYSTEM,
                max_tokens=2000 if deep else 500,
                temperature=0.0,
            )
            content = sql_response.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            parsed = json.loads(content)
            sql = parsed.get("sql", "")
            explanation = parsed.get("explanation", "")
        except Exception:
            logger.exception("insights_sql_generation_failed")
            return {"error": "Failed to understand the question", "answer": None}

        if not sql:
            return {"error": "Could not generate a query", "answer": None}

        # Safety: only allow SELECT
        sql_upper = sql.strip().upper()
        if not sql_upper.startswith("SELECT"):
            return {"error": "Only read queries are allowed", "answer": None}
        for forbidden in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE"):
            if forbidden in sql_upper:
                return {"error": f"Forbidden operation: {forbidden}", "answer": None}

        # Step 2: Execute SQL
        try:
            async with self._sf() as session:
                result = await session.execute(text(sql))
                columns = list(result.keys())
                rows = [dict(zip(columns, row)) for row in result.fetchall()]
        except Exception as e:
            logger.exception("insights_sql_execution_failed", sql=sql)
            return {"error": f"Query failed: {str(e)[:200]}", "sql": sql, "answer": None}

        # Step 3: Ask LLM to interpret results
        try:
            # Serialize Decimal/datetime for JSON
            def serialize(obj: Any) -> Any:
                if hasattr(obj, "__float__"):
                    return float(obj)
                if hasattr(obj, "isoformat"):
                    return obj.isoformat()
                return str(obj)

            rows_str = json.dumps(rows[:50], default=serialize, indent=2)
            answer_prompt = (
                f"User question: {question}\n\n"
                f"SQL executed: {sql}\n"
                f"Explanation: {explanation}\n\n"
                f"Results ({len(rows)} rows, showing first 50):\n{rows_str}"
            )
            answer_response = await llm.generate(
                prompt=answer_prompt,
                system=ANSWER_SYSTEM,
                max_tokens=2000 if deep else 500,
                temperature=0.0,
            )
            answer = answer_response.content.strip()
        except Exception:
            logger.exception("insights_answer_failed")
            answer = f"Query returned {len(rows)} rows but I couldn't interpret them."

        return {
            "answer": answer,
            "sql": sql,
            "row_count": len(rows),
        }
