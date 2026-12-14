"""Graph nodes and routing functions (see docs/03-STATE-MACHINE.md)."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Send, interrupt

from scout import prompts
from scout.brief import assemble_brief, check_draft, no_data_brief, rating_for
from scout.config import (
    BATCH_SIZE,
    MAX_AGENT_TURNS_PER_ROUND,
    MAX_BROADEN_ROUNDS,
    MAX_CLARIFY_ROUNDS,
    MAX_PLAN_REVISIONS,
    MAX_QUESTIONS,
    MAX_TOOL_CALLS_PER_ROUND,
    MIN_POSTINGS,
    MIN_RELEVANT_FOR_OUTLOOK,
)
from scout.models import (
    QA,
    BatchExtraction,
    BriefDraft,
    HiringRequest,
    IntakeResult,
    Note,
    PostingExtraction,
    SearchArtifact,
    SearchPlan,
)
from scout.stats import build_stats, dedupe

# ---- routing: pure functions, they read state and return the next node ----


def route_after_intake(state) -> str:
    if state.get("is_clear"):
        return "plan"
    if state.get("clarify_rounds", 0) < MAX_CLARIFY_ROUNDS:
        return "clarify"
    request = state.get("request")
    usable = request and request.role and request.location and request.country
    return "plan" if usable else "write_brief"


def route_after_approval(state) -> str:
    return "plan" if state.get("plan_feedback") else "fetch_agent"


def route_after_fetch_agent(state) -> str:
    return "tools" if state["messages"][-1].tool_calls else "collect"


def route_after_tools(state) -> str:
    return "fetch_agent" if state.get("agent_turns", 0) < MAX_AGENT_TURNS_PER_ROUND else "collect"


def _rounds_used_up(state) -> bool:
    return state.get("fetch_attempts", 0) > MAX_BROADEN_ROUNDS


def route_after_collect(state):
    postings = state.get("postings", [])
    if not postings and _rounds_used_up(state):
        return "write_brief"
    if len(postings) < MIN_POSTINGS and not _rounds_used_up(state):
        return "broaden"
    done = {e.posting_id for e in state.get("extractions", [])}
    new = [p for p in postings if p.id not in done]  # a wider search returns earlier postings too
    if not new:
        return "aggregate"
    return [
        Send("analyse_batch", {"batch": new[i : i + BATCH_SIZE], "batch_index": i // BATCH_SIZE,
                               "request": state.get("request")})
        for i in range(0, len(new), BATCH_SIZE)
    ]  # fmt: skip


def route_after_aggregate(state) -> str:
    """Many postings can still be for other jobs; widen the search while too few match the role."""
    if state["stats"].relevant_postings < MIN_POSTINGS and not _rounds_used_up(state):
        return "broaden"
    return "write_brief"


# ---- nodes ----


@dataclass
class Deps:
    structured: Callable  # schema -> object with .invoke(messages)
    fetch_llm: Callable  # messages -> AIMessage (model with search_jobs bound)
    search_tool: object
    store: Any = None  # LangGraph Store for saved preferences; None turns the feature off
    today: Callable = field(default=lambda: datetime.now(UTC))


def _msgs(system: str, user: str) -> list:
    return [("system", system), ("human", user)]


def _remember(state, deps: Deps, request: HiringRequest) -> tuple[HiringRequest, list[Note]]:
    """Long-term memory: fill a missing country from this person's last run, or save the one we have."""
    user = state.get("user_id")
    if deps.store is None or not user:
        return request, []
    ns = ("prefs", user)
    if request.country:
        deps.store.put(ns, "defaults", {"country": request.country, "currency": request.currency})
        return request, []
    saved = deps.store.get(ns, "defaults")
    if saved is None:
        return request, []
    country, currency = saved.value["country"], saved.value.get("currency")
    text = f"Used your saved country ({country.upper()}) from an earlier run."
    note = Note(kind="assumption", node="intake", text=text)
    return request.model_copy(update={"country": country, "currency": request.currency or currency}), [note]


def intake(state, deps: Deps) -> dict:
    user = prompts.intake_user(state["raw_request"], state.get("qa", []))
    result: IntakeResult = deps.structured(IntakeResult).invoke(_msgs(prompts.INTAKE_SYSTEM, user))
    request, remembered = _remember(state, deps, result.request)
    notes = [Note(kind="assumption", node="intake", text=a) for a in result.assumptions] + remembered
    return {
        "request": request,
        "is_clear": result.is_clear,
        "questions": result.questions[:MAX_QUESTIONS],
        "notes": notes,
    }


def clarify(state) -> dict:
    questions = state["questions"]
    round_no = state.get("clarify_rounds", 0) + 1
    # Everything above this line re-runs on resume, so it must stay free of side effects.
    payload = interrupt({"questions": questions, "round": round_no})
    raw = payload.get("answers") if isinstance(payload, dict) else None
    if isinstance(raw, str):
        raw = [raw] * len(questions)
    answers = [str(a) for a in raw] if isinstance(raw, list) else []
    answers += [""] * (len(questions) - len(answers))
    qa = [QA(round=round_no, question=q, answer=a.strip()) for q, a in zip(questions, answers, strict=False)]
    return {"qa": qa, "clarify_rounds": round_no, "questions": []}


def plan(state, deps: Deps) -> dict:
    request = state["request"]
    user = f"Request: {request.model_dump_json()}\nAnswers: {[q.model_dump() for q in state.get('qa', [])]}"
    if state.get("plan_feedback"):
        user += f"\nThe person reviewing the plan asked for this change: {state['plan_feedback']}"
    result: SearchPlan = deps.structured(SearchPlan).invoke(_msgs(prompts.PLAN_SYSTEM, user))
    first = HumanMessage(f"Plan: {result.model_dump_json()}\nRun the searches now.", id="plan")  # same id: replaces
    return {"plan": result, "messages": [first], "agent_turns": 0, "plan_feedback": ""}


def approve_plan(state) -> dict:
    """Optional pause: show the search plan, let the person approve it or ask for a change."""
    if not state.get("review_plan") or state.get("plan_revisions", 0) >= MAX_PLAN_REVISIONS:
        return {}
    payload = interrupt({"plan": state["plan"].model_dump()})
    feedback = str(payload.get("feedback", "")).strip()[:300] if isinstance(payload, dict) else ""
    return {"plan_feedback": feedback, "plan_revisions": state.get("plan_revisions", 0) + 1} if feedback else {}


def fetch_agent(state, deps: Deps) -> dict:
    ai: AIMessage = deps.fetch_llm([("system", prompts.FETCH_SYSTEM), *state["messages"]])
    calls = ai.tool_calls[:MAX_TOOL_CALLS_PER_ROUND]
    notes = []
    if len(ai.tool_calls) > len(calls):
        notes.append(Note(kind="limit", node="fetch_agent", text="Extra searches skipped (limit)."))
    if not calls and state.get("agent_turns", 0) == 0:  # plan-driven fallback
        plan_ = state["plan"]
        round_no = state.get("fetch_attempts", 0)
        calls = [
            {
                "name": "search_jobs",
                "id": f"plan-{round_no}-{i}",
                "type": "tool_call",
                "args": {"what": t, "where": plan_.where, "country": plan_.country, "max_days_old": plan_.max_days_old},
            }
            for i, t in enumerate(plan_.title_variants)
        ]
        notes.append(Note(kind="data", node="fetch_agent", text="The model made no search; the plan was used."))
    ai = ai.model_copy(update={"tool_calls": calls})  # keep the original message: Gemini needs its signatures back
    return {"messages": [ai], "agent_turns": state.get("agent_turns", 0) + 1, "notes": notes}


def collect(state) -> dict:
    found, notes, total = [], [], 0
    for m in state["messages"]:
        if isinstance(m, ToolMessage) and isinstance(m.artifact, SearchArtifact):
            found += m.artifact.postings
            total += m.artifact.total_count
            notes += m.artifact.notes
    # tool notes are re-read every time collect runs; keep only those not already in state
    old = {n.model_dump_json() for n in state.get("notes", [])}
    fresh = [n for n in notes if n.model_dump_json() not in old]
    return {
        "postings": dedupe(found),
        "fetch_attempts": state.get("fetch_attempts", 0) + 1,
        "adzuna_total": total,
        "notes": fresh,
    }


def broaden(state) -> dict:
    round_no = state["fetch_attempts"]  # 1 or 2
    text = prompts.BROADEN[round_no]
    note = Note(kind="broaden", node="broaden", text=f"Search round {round_no + 1}: {prompts.BROADEN_NOTE[round_no]}")
    return {"messages": [HumanMessage(text)], "agent_turns": 0, "notes": [note]}


def analyse_batch(batch_input: dict, deps: Deps) -> dict:
    batch = batch_input["batch"]
    listing = "\n".join(f"<posting id={p.id}>{p.title}. {p.description}</posting>" for p in batch)
    result: BatchExtraction = deps.structured(BatchExtraction).invoke(
        _msgs(prompts.ANALYSE_SYSTEM, f"Request: {batch_input['request']}\n{listing}")
    )
    ids = {p.id for p in batch}
    got = {i.posting_id: i for i in result.items if i.posting_id in ids}  # invented ids are dropped
    items = [got.get(p.id) or PostingExtraction(posting_id=p.id, relevant=True, analysed=False) for p in batch]
    return {"extractions": items}


def aggregate(state, deps: Deps) -> dict:
    stats = build_stats(state["postings"], state.get("extractions", []), state["request"], deps.today())
    return {"stats": stats}


def write_brief(state, deps: Deps) -> dict:
    request, postings, now = state.get("request"), state.get("postings") or [], deps.today()
    common = {
        "notes": state.get("notes", []),
        "qa": state.get("qa", []),
        "plan": state.get("plan"),
        "fetch_rounds": state.get("fetch_attempts", 0),
        "now": now,
        "request_text": state.get("raw_request"),
    }
    if not request or not postings:
        return {"brief": no_data_brief(request, **common).model_dump(mode="json")}
    stats = state["stats"]
    if stats.relevant_postings < MIN_RELEVANT_FOR_OUTLOOK:  # too little evidence to rate a market
        brief = no_data_brief(
            request, adzuna_total=state.get("adzuna_total", 0), fetched=len(postings),
            relevant=stats.relevant_postings, **common,
        )  # fmt: skip
        return {"brief": brief.model_dump(mode="json")}
    extractions = state.get("extractions", [])
    shown = [s for s in stats.stats.values() if not (s.key == "demand.recent_30d_share" and s.value >= 0.99)]
    facts = "\n".join(f"{s.key} | {s.label} | {s.display} | n={s.n}" for s in shown)  # 100% in 30 days says nothing
    user = f"Request: {request.model_dump_json()}\nStatistics (key | label | value | postings):\n{facts}"
    user += f"\nOutlook rating (set by rule): {rating_for(stats)}"
    draft: BriefDraft = deps.structured(BriefDraft).invoke(_msgs(prompts.BRIEF_SYSTEM, user))
    if problems := check_draft(draft, stats):  # one repair round; assemble_brief drops whatever is still wrong
        fix = f"{user}\nYour draft had these problems, fix them:\n- " + "\n- ".join(problems)
        draft = deps.structured(BriefDraft).invoke(_msgs(prompts.BRIEF_SYSTEM, fix))
    brief = assemble_brief(
        draft,
        stats,
        postings,
        extractions,
        request,
        adzuna_total=state.get("adzuna_total", 0),
        **common,
    )
    return {"brief": brief.model_dump(mode="json")}
