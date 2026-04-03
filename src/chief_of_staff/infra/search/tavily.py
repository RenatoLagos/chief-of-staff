from __future__ import annotations

import asyncio

import structlog
from tavily import TavilyClient

logger = structlog.get_logger()


class TavilySearch:
    """Web search adapter using Tavily API."""

    def __init__(self, api_key: str) -> None:
        self._client = TavilyClient(api_key=api_key)

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        """Search the web and return structured results."""
        try:
            result = await asyncio.to_thread(
                self._client.search,
                query=query,
                max_results=max_results,
                search_depth="advanced",
                include_answer=True,
            )
            logger.info("tavily_search", query=query[:80], results=len(result.get("results", [])))
            return result.get("results", [])
        except Exception:
            logger.exception("tavily_search_failed", query=query[:80])
            return []

    async def research(self, queries: list[str], max_results_per: int = 3) -> str:
        """Run multiple searches and compile results into a research brief."""
        all_results = []
        for q in queries:
            results = await self.search(q, max_results=max_results_per)
            for r in results:
                all_results.append(
                    f"**{r.get('title', 'No title')}** ({r.get('url', '')})\n{r.get('content', '')[:500]}"
                )

        if not all_results:
            return "No web research results found."

        return "\n\n---\n\n".join(all_results[:15])
