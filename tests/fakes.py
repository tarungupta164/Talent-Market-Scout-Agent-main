"""Scripted stand-ins for the LLM and the jobs tool, so graph tests need no network."""

from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from scout.models import (
    BatchExtraction,
    BriefDraft,
    HiringOutlook,
    InsightDraft,
    Posting,
    PostingExtraction,
    SearchArtifact,
)

DEFAULT_DRAFT = BriefDraft(
    summary="Demand looks steady.",
    insights=[
        InsightDraft(dimension="demand", finding="Many postings were found.", evidence_key="demand.relevant_postings"),
        InsightDraft(dimension="skills", finding="SQL is the top skill.", evidence_key="skills.top"),
        InsightDraft(dimension="demand", finding="Several employers hire.", evidence_key="demand.distinct_employers"),
    ],
    job_title="Data Analyst",
    top_skills=["SQL"],
    outlook=HiringOutlook(rating="Competitive", reason="Steady demand."),
)


class FakeLLM:
    """structured(schema) returns the next scripted answer for that schema; fetch_llm replays tool calls."""

    def __init__(self, answers: dict, tool_calls: list[list[dict]] | None = None):
        answers = {BriefDraft: DEFAULT_DRAFT, **answers}
        self.answers = {k: list(v) if isinstance(v, list) else [v] for k, v in answers.items()}
        self._calls = list(tool_calls or [])
        self.calls: list[str] = []

    def structured(self, schema):
        outer = self

        class _Runner:
            def invoke(self, messages):
                outer.calls.append(schema.__name__)
                queue = outer.answers[schema]
                return queue.pop(0) if len(queue) > 1 else queue[0]

        return _Runner()

    def fetch(self, messages):
        self.calls.append("fetch")
        calls = self._calls.pop(0) if self._calls else []
        return AIMessage(content="", tool_calls=calls)


def make_postings(n: int, prefix: str = "p") -> list[Posting]:
    return [
        Posting(
            id=f"{prefix}{i}", title=f"Data Analyst {i}", company=f"Co{i % 7}", url=f"https://example.com/{prefix}{i}"
        )
        for i in range(n)
    ]


def fake_search_tool(postings: list[Posting]):
    @tool("search_jobs", response_format="content_and_artifact")
    def search_jobs(what: str, where: str, country: str, max_days_old: int = 30):
        """Search job postings."""
        return f"Found {len(postings)} postings.", SearchArtifact(postings=postings, total_count=len(postings))

    return search_jobs


def extraction_for(batch_ids: list[str]) -> BatchExtraction:
    return BatchExtraction(items=[PostingExtraction(posting_id=i, relevant=True, skills=["SQL"]) for i in batch_ids])


SEARCH_CALL = {
    "name": "search_jobs",
    "id": "c1",
    "args": {"what": "Data Analyst", "where": "Bangalore", "country": "in"},
}
