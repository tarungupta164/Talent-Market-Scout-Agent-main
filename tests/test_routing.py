from scout.config import BATCH_SIZE, MAX_AGENT_TURNS_PER_ROUND, MAX_BROADEN_ROUNDS, MIN_POSTINGS
from scout.models import HiringRequest, Posting
from scout.nodes import (
    route_after_collect,
    route_after_fetch_agent,
    route_after_intake,
    route_after_tools,
)

REQ = HiringRequest(role="Data Analyst", location="Bangalore", country="in")


def postings(n):
    return [Posting(id=str(i), title="Data Analyst") for i in range(n)]


def test_clear_request_goes_to_plan():
    assert route_after_intake({"is_clear": True, "request": REQ, "clarify_rounds": 0}) == "plan"


def test_unclear_request_asks_first():
    assert route_after_intake({"is_clear": False, "request": REQ, "clarify_rounds": 0}) == "clarify"


def test_vague_after_two_rounds_continues_if_usable():
    state = {"is_clear": False, "request": REQ, "clarify_rounds": 2}
    assert route_after_intake(state) == "plan"


def test_unusable_after_two_rounds_writes_brief():
    state = {"is_clear": False, "request": None, "clarify_rounds": 2}
    assert route_after_intake(state) == "write_brief"


def test_unusable_country_after_two_rounds_writes_brief():
    bad = HiringRequest(role="Engineer", location="Texas", country=None)
    state = {"is_clear": False, "request": bad, "clarify_rounds": 2}
    assert route_after_intake(state) == "write_brief"


class Msg:
    def __init__(self, calls):
        self.tool_calls = calls


def test_fetch_agent_routes_on_tool_calls():
    assert route_after_fetch_agent({"messages": [Msg([{"name": "search_jobs"}])]}) == "tools"
    assert route_after_fetch_agent({"messages": [Msg([])]}) == "collect"


def test_tools_loop_is_capped():
    assert route_after_tools({"agent_turns": 1}) == "fetch_agent"
    assert route_after_tools({"agent_turns": MAX_AGENT_TURNS_PER_ROUND}) == "collect"


def test_collect_enough_postings_fans_out_in_batches():
    sends = route_after_collect({"postings": postings(120), "fetch_attempts": 1, "request": REQ})
    assert [s.node for s in sends] == ["analyse_batch"] * -(-120 // BATCH_SIZE)


def test_collect_too_few_broadens():
    assert route_after_collect({"postings": postings(3), "fetch_attempts": 1}) == "broaden"


def test_collect_after_retries_used_up_continues_with_what_we_have():
    state = {"postings": postings(3), "fetch_attempts": MAX_BROADEN_ROUNDS + 1, "request": REQ}
    assert [s.node for s in route_after_collect(state)] == ["analyse_batch"]


def test_collect_zero_postings_after_retries_writes_brief():
    state = {"postings": [], "fetch_attempts": MAX_BROADEN_ROUNDS + 1}
    assert route_after_collect(state) == "write_brief"


def test_exactly_min_postings_is_enough():
    sends = route_after_collect({"postings": postings(MIN_POSTINGS), "fetch_attempts": 1, "request": REQ})
    assert sends[0].node == "analyse_batch"
