"""Pydantic models and the graph state (see docs/04-LLD.md section 4)."""

import operator
from datetime import datetime
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, model_validator

from scout.config import MAX_POSTINGS, MAX_QUESTIONS, MIN_POSTINGS


class HiringRequest(BaseModel):
    role: str
    location: str
    country: str | None = None  # Adzuna code: "in", "us", "gb"
    seniority: Literal["intern", "junior", "mid", "senior", "lead", "any"] = "any"
    work_mode: Literal["onsite", "remote", "hybrid", "any"] = "any"
    currency: str | None = None


class IntakeResult(BaseModel):
    request: HiringRequest
    is_clear: bool
    questions: list[str] = Field(default_factory=list, max_length=MAX_QUESTIONS)
    assumptions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unclear_needs_questions(self):
        if not self.is_clear and not self.questions:
            raise ValueError("an unclear request needs 1 to 3 questions")
        return self


class QA(BaseModel):
    round: int
    question: str
    answer: str = ""  # "" means no preference


class SearchPlan(BaseModel):
    title_variants: list[str] = Field(min_length=1, max_length=5)
    where: str
    country: str
    max_days_old: int = Field(ge=1, le=90)
    target_postings: int = Field(ge=MIN_POSTINGS, le=MAX_POSTINGS)


class Posting(BaseModel):
    id: str
    title: str
    company: str | None = None
    location: str | None = None
    created: datetime | None = None
    description: str = ""
    salary_min: float | None = None
    salary_max: float | None = None
    salary_is_predicted: bool = False
    contract_time: str | None = None
    url: str = ""
    query: str = ""


class PostingExtraction(BaseModel):
    posting_id: str
    relevant: bool
    skills: list[str] = Field(default_factory=list, max_length=15)
    analysed: bool = True


class BatchExtraction(BaseModel):
    items: list[PostingExtraction]


class Note(BaseModel):
    kind: Literal["assumption", "broaden", "api_error", "llm_retry", "data", "limit"]
    node: str
    text: str


class ScoutState(TypedDict, total=False):
    raw_request: str
    user_id: str
    request: HiringRequest | None
    is_clear: bool
    questions: list[str]
    qa: Annotated[list[QA], operator.add]
    clarify_rounds: int
    plan: SearchPlan | None
    review_plan: bool
    plan_feedback: str
    plan_revisions: int
    messages: Annotated[list, add_messages]
    agent_turns: int
    fetch_attempts: int
    postings: list[Posting]
    extractions: Annotated[list[PostingExtraction], operator.add]
    stats: Any
    adzuna_total: int
    brief: dict | None
    notes: Annotated[list[Note], operator.add]


class SearchArtifact(BaseModel):
    """What the search_jobs tool hands back to the graph next to its text summary."""

    postings: list[Posting] = Field(default_factory=list)
    notes: list[Note] = Field(default_factory=list)
    total_count: int = 0


class Stat(BaseModel):
    key: str  # "pay.median"
    dimension: Literal["demand", "compensation", "skills", "data"]
    label: str
    value: Any
    display: str  # the only form of this number the LLM may quote
    n: int  # postings behind it


class MarketStats(BaseModel):
    currency: str
    relevant_postings: int
    stats: dict[str, Stat]


class InsightDraft(BaseModel):  # written by the LLM
    dimension: Literal["demand", "compensation", "skills"]
    finding: str = Field(max_length=300)
    evidence_key: str


class HiringOutlook(BaseModel):
    rating: Literal["Favourable", "Competitive", "Hard to fill"]
    reason: str = Field(max_length=200)


class BriefDraft(BaseModel):  # written by the LLM
    summary: str = Field(max_length=600)
    insights: list[InsightDraft] = Field(min_length=3, max_length=8)
    job_title: str
    top_skills: list[str] = Field(min_length=1, max_length=8)
    outlook: HiringOutlook


class Insight(InsightDraft):  # numbers filled in by code
    evidence_postings: int
    confidence: Literal["High", "Medium", "Low"]
    evidence_posting_ids: list[str] = Field(default_factory=list, max_length=5)


class SalaryBand(BaseModel):
    low: int
    high: int
    currency: str
    period: Literal["annual"] = "annual"
    sample_size: int


class Recommendations(BaseModel):
    job_title: str
    salary_band: SalaryBand | None = None
    salary_band_note: str | None = None
    top_skills: list[str]


class RunNotes(BaseModel):
    request_text: str
    questions_and_answers: list[QA] = Field(default_factory=list)
    search_plan: SearchPlan | None = None
    fetch_rounds: int
    adzuna_total_matches: int
    unique_postings_fetched: int
    postings_relevant: int
    salary_samples: int
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    data_source: str = "Adzuna Jobs API"
    generated_at: datetime


class MarketBrief(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    role: str
    location: str
    no_data: bool = False
    summary: str
    insights: list[Insight] = Field(default_factory=list)
    recommendations: Recommendations | None = None
    outlook: HiringOutlook | None = None
    run_notes: RunNotes
