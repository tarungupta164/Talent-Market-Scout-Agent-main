import time

from fastapi.testclient import TestClient

from scout.graph import build_graph
from scout.models import BatchExtraction, IntakeResult, SearchPlan
from scout.nodes import Deps
from scout.runner import Runner
from scout.web import create_app
from tests.fakes import SEARCH_CALL, FakeLLM, fake_search_tool, make_postings
from tests.test_graph import CLEAR, PLAN, VAGUE


def client(intake):
    llm = FakeLLM({IntakeResult: intake, SearchPlan: PLAN, BatchExtraction: BatchExtraction(items=[])}, [[SEARCH_CALL]])
    deps = Deps(structured=llm.structured, fetch_llm=llm.fetch, search_tool=fake_search_tool(make_postings(40)))
    return TestClient(create_app(Runner(build_graph(deps))))


def wait(c, run_id, want):
    for _ in range(100):
        body = c.get(f"/api/runs/{run_id}").json()
        if body["status"] in want:
            return body
        time.sleep(0.1)
    raise AssertionError(body)


def test_clear_request_runs_to_done_and_returns_markdown():
    c = client(CLEAR)
    run_id = c.post("/api/runs", json={"request": "Data Analyst, Bangalore"}).json()["run_id"]
    body = wait(c, run_id, {"done", "error"})
    assert body["status"] == "done"
    assert body["brief"]["role"] and "At a glance" in body["markdown"]
    assert body["postings"] and all(c["url"].startswith("https://") for c in body["postings"])
    assert "skills.top" in body["stats"]["stats"] and body["stats"]["currency"]


def test_ambiguous_request_asks_then_resumes():
    c = client([VAGUE, CLEAR][0:1] + [CLEAR])
    run_id = c.post("/api/runs", json={"request": "Engineer, Texas"}).json()["run_id"]
    body = wait(c, run_id, {"needs_input", "error"})
    assert body["status"] == "needs_input" and body["questions"]
    assert c.post(f"/api/runs/{run_id}/answers", json={"answers": ["Software", "Austin"]}).status_code == 202
    assert wait(c, run_id, {"done", "error"})["status"] == "done"


def test_bad_input_and_unknown_run():
    c = client(CLEAR)
    assert c.post("/api/runs", json={"request": "x"}).status_code == 422
    assert c.get("/api/runs/nope").status_code == 404
    assert c.post("/api/runs/nope/answers", json={"answers": []}).status_code == 404


def test_page_is_served_with_security_headers():
    r = client(CLEAR).get("/")
    assert r.status_code == 200 and "content-security-policy" in r.headers


def test_plan_review_over_http():
    c = client(CLEAR)
    run_id = c.post("/api/runs", json={"request": "Data Analyst, Bangalore", "review_plan": True}).json()["run_id"]
    body = wait(c, run_id, {"needs_approval", "error"})
    assert body["status"] == "needs_approval" and body["plan"]["title_variants"]
    assert c.post(f"/api/runs/{run_id}/answers", json={"answers": []}).status_code == 409
    assert c.post(f"/api/runs/{run_id}/plan", json={"feedback": ""}).status_code == 202
    assert wait(c, run_id, {"done", "error"})["status"] == "done"


def test_user_id_must_be_a_plain_token():
    c = client(CLEAR)
    assert c.post("/api/runs", json={"request": "Data Analyst, Bangalore", "user_id": "a b/../c"}).status_code == 422
    assert c.post("/api/runs", json={"request": "Data Analyst, Bangalore", "user_id": "abc-123"}).status_code == 202
