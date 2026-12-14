import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from scout.config import BATCH_SIZE
from scout.graph import build_graph
from scout.models import (
    BatchExtraction,
    HiringRequest,
    IntakeResult,
    SearchPlan,
)
from scout.nodes import Deps
from tests.fakes import SEARCH_CALL, FakeLLM, fake_search_tool, make_postings

CLEAR = IntakeResult(request=HiringRequest(role="Data Analyst", location="Bangalore", country="in"), is_clear=True)
VAGUE = IntakeResult(
    request=HiringRequest(role="Engineer", location="Texas", country="us"),
    is_clear=False,
    questions=["Which kind of engineer?", "Whole state or one city?"],
)
PLAN = SearchPlan(
    title_variants=["Data Analyst"], where="Bangalore", country="in", max_days_old=30, target_postings=100
)


def run(llm, postings, thread="t1"):
    deps = Deps(structured=llm.structured, fetch_llm=llm.fetch, search_tool=fake_search_tool(postings))
    graph = build_graph(deps, MemorySaver())
    return graph, {"configurable": {"thread_id": thread}}


def batch_answer(llm_batch_size=None):
    # the fake returns every posting as relevant; ids are filled in by the node from the batch
    return BatchExtraction(items=[])


def test_clear_request_never_pauses():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    out = graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)
    assert "__interrupt__" not in out
    assert out["brief"] is not None
    assert llm.calls.count("IntakeResult") == 1


def test_ambiguous_request_pauses_then_resumes_on_same_thread():
    llm = FakeLLM({IntakeResult: [VAGUE, CLEAR], SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    paused = graph.invoke({"raw_request": "Engineer, Texas"}, cfg)
    assert paused["__interrupt__"][0].value["questions"] == VAGUE.questions
    done = graph.invoke(Command(resume={"answers": ["Software", "Whole state"]}), cfg)
    assert done["brief"] is not None
    assert [q.answer for q in done["qa"]] == ["Software", "Whole state"]
    assert done["clarify_rounds"] == 1


def test_two_vague_rounds_then_continues_with_assumptions():
    llm = FakeLLM({IntakeResult: VAGUE, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    graph.invoke({"raw_request": "Engineer, Texas"}, cfg)
    graph.invoke(Command(resume={"answers": ["", ""]}), cfg)
    done = graph.invoke(Command(resume={"answers": ["", ""]}), cfg)
    assert "__interrupt__" not in done
    assert done["clarify_rounds"] == 2


def test_too_few_postings_broadens_exactly_twice():
    calls = [[SEARCH_CALL], [SEARCH_CALL], [SEARCH_CALL]]
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, calls)
    graph, cfg = run(llm, make_postings(3))
    out = graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)
    assert out["fetch_attempts"] == 3
    assert sum(n.kind == "broaden" for n in out["notes"]) == 2
    assert out["brief"] is not None


def test_zero_postings_gives_no_data_brief():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN}, [[SEARCH_CALL]] * 3)
    graph, cfg = run(llm, [])
    out = graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)
    assert out["brief"]["no_data"] is True
    assert "BatchExtraction" not in llm.calls


def test_large_result_set_is_analysed_in_batches():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(120))
    out = graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)
    assert llm.calls.count("BatchExtraction") == -(-120 // BATCH_SIZE)
    assert len(out["extractions"]) == 120


def test_resume_twice_does_not_rerun_clarify_side_effects():
    llm = FakeLLM({IntakeResult: [VAGUE, CLEAR], SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    graph.invoke({"raw_request": "Engineer, Texas"}, cfg)
    graph.invoke(Command(resume={"answers": ["Software", "State"]}), cfg)
    again = graph.get_state(cfg)
    assert not again.next  # finished; a second resume has nothing to continue


def test_plan_review_pauses_then_runs_on_approval():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    paused = graph.invoke({"raw_request": "Data Analyst, Bangalore", "review_plan": True}, cfg)
    assert paused["__interrupt__"][0].value["plan"]["title_variants"] == ["Data Analyst"]
    assert "brief" not in paused  # nothing fetched before the person agrees
    done = graph.invoke(Command(resume={"feedback": ""}), cfg)
    assert done["brief"] is not None and llm.calls.count("SearchPlan") == 1


def test_plan_feedback_makes_a_new_plan_then_asks_again():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    graph.invoke({"raw_request": "Data Analyst, Bangalore", "review_plan": True}, cfg)
    again = graph.invoke(Command(resume={"feedback": "also search BI Analyst"}), cfg)
    assert again["__interrupt__"][0].value["plan"] and llm.calls.count("SearchPlan") == 2
    done = graph.invoke(Command(resume={"feedback": ""}), cfg)
    assert done["brief"] is not None


def test_plan_review_is_off_by_default():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    assert "__interrupt__" not in graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)


def test_saved_country_is_reused_on_a_later_run_and_noted():
    from langgraph.store.memory import InMemoryStore

    no_country = IntakeResult(request=HiringRequest(role="Data Analyst", location="Pune"), is_clear=True)
    answers = {IntakeResult: [CLEAR, no_country], SearchPlan: PLAN, BatchExtraction: batch_answer()}
    llm = FakeLLM(answers, [[SEARCH_CALL]])
    deps = Deps(structured=llm.structured, fetch_llm=llm.fetch, search_tool=fake_search_tool(make_postings(40)),
                store=InMemoryStore())  # fmt: skip
    graph = build_graph(deps, MemorySaver())
    def go(text, user, thread):
        return graph.invoke({"raw_request": text, "user_id": user}, {"configurable": {"thread_id": thread}})

    first = go("Data Analyst, Bangalore", "u1", "a")
    assert first["request"].country == "in"
    second = go("Data Analyst, Pune", "u1", "b")
    assert second["request"].country == "in"
    assert any("saved" in n.text for n in second["notes"])
    # another person's run never sees it
    other = go("Data Analyst, Pune", "u2", "c")
    assert not any("saved" in n.text for n in other.get("notes", []))


@pytest.mark.parametrize("relevant", [0, 4])
def test_too_few_relevant_postings_give_a_no_data_brief(relevant):
    from datetime import UTC, datetime

    from scout import nodes
    from scout.models import PostingExtraction
    from scout.stats import build_stats

    postings = make_postings(10)
    ex = [PostingExtraction(posting_id=p.id, relevant=i < relevant) for i, p in enumerate(postings)]
    stats = build_stats(postings, ex, CLEAR.request, datetime.now(UTC))
    llm = FakeLLM({}, [])
    deps = Deps(structured=llm.structured, fetch_llm=llm.fetch, search_tool=None)
    state = {"request": CLEAR.request, "postings": postings, "extractions": ex, "stats": stats, "adzuna_total": 212}
    brief = nodes.write_brief(state, deps)["brief"]
    assert brief["no_data"] and brief["outlook"] is None
    assert ("none matched" if relevant == 0 else f"only {relevant} matched") in brief["summary"]
    assert brief["run_notes"]["unique_postings_fetched"] == 10 and brief["run_notes"]["adzuna_total_matches"] == 212
    assert llm.calls == []  # nothing for the model to write about


def test_many_postings_but_few_relevant_widens_the_search_and_reads_each_posting_once():
    from scout.models import PostingExtraction

    postings = make_postings(40)
    none_match = BatchExtraction(items=[PostingExtraction(posting_id=p.id, relevant=False) for p in postings])
    calls = [[SEARCH_CALL], [SEARCH_CALL], [SEARCH_CALL]]
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: none_match}, calls)
    graph, cfg = run(llm, postings)
    out = graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)
    assert out["fetch_attempts"] == 3
    assert sum(n.kind == "broaden" for n in out["notes"]) == 2
    assert len(out["extractions"]) == 40 and llm.calls.count("BatchExtraction") == 2
    assert out["brief"]["no_data"] is True


def test_enough_relevant_postings_do_not_widen_the_search():
    llm = FakeLLM({IntakeResult: CLEAR, SearchPlan: PLAN, BatchExtraction: batch_answer()}, [[SEARCH_CALL]])
    graph, cfg = run(llm, make_postings(40))
    assert graph.invoke({"raw_request": "Data Analyst, Bangalore"}, cfg)["fetch_attempts"] == 1
