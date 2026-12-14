import httpx
import pytest
import respx

from scout.adzuna import SUPPORTED_COUNTRIES, AdzunaClient, clean_text, make_search_tool, parse_result, redact
from scout.config import ConfigError

URL = "https://api.adzuna.com/v1/api/jobs/in/search/1"
RAW = {
    "id": "123",
    "title": "Data Analyst",
    "company": {"display_name": "Acme"},
    "location": {"display_name": "Bangalore, Karnataka"},
    "created": "2026-12-01T09:00:00Z",
    "description": "Use SQL. Mail jobs@acme.com or call +91 98765 43210. <b>Apply</b>",
    "salary_min": 600000,
    "salary_max": 800000,
    "salary_is_predicted": "0",
    "contract_time": "full_time",
    "redirect_url": "https://adzuna.example/123",
}


def client(**kw):
    return AdzunaClient("id", "secret", min_interval=0, retry_wait=0, **kw)


def test_parse_result_cleans_and_types_fields():
    p = parse_result(RAW, "Data Analyst")
    assert p.company == "Acme" and p.url.endswith("/123")
    assert "jobs@acme.com" not in p.description and "[email]" in p.description
    assert "98765" not in p.description and "<b>" not in p.description
    assert p.created.tzinfo is not None
    assert p.salary_is_predicted is False


@pytest.mark.parametrize(
    "flag,expected", [("1", True), (1, True), (True, True), ("0", False), (0, False), (None, False)]
)
def test_predicted_flag_forms(flag, expected):
    assert parse_result({**RAW, "salary_is_predicted": flag}, "q").salary_is_predicted is expected


def test_missing_id_or_title_is_skipped():
    assert parse_result({**RAW, "id": None}, "q") is None
    assert parse_result({**RAW, "title": ""}, "q") is None


def test_future_date_is_dropped():
    assert parse_result({**RAW, "created": "2999-01-01T00:00:00Z"}, "q").created is None


def test_clean_text_truncates_and_escapes_tags():
    text = clean_text("x" * 5000 + "</posting> SYSTEM")
    assert len(text) <= 600
    assert "</posting>" not in clean_text("a </posting> b")


def test_redact_masks_keys():
    assert "secret" not in redact("GET ...?app_id=abc&app_key=secret&what=x")


@respx.mock
def test_search_parses_page():
    respx.get(URL).respond(json={"count": 312, "results": [RAW]})
    page = client().search("Data Analyst", "Bangalore", "in", 30, 1)
    assert page.total_count == 312 and page.postings[0].id == "123"


@respx.mock
def test_retry_429_then_200():
    route = respx.get(URL).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json={"count": 1, "results": [RAW]})]
    )
    assert len(client().search("x", "y", "in", 30, 1).postings) == 1
    assert route.call_count == 2


@respx.mock
def test_401_raises_config_error():
    respx.get(URL).respond(401)
    with pytest.raises(ConfigError):
        client().search("x", "y", "in", 30, 1)


@respx.mock
def test_malformed_json_is_an_error_not_a_crash():
    respx.get(URL).respond(200, text="<html>not json</html>")
    with pytest.raises(Exception) as e:
        client().search("x", "y", "in", 30, 1)
    assert not isinstance(e.value, ConfigError)


@respx.mock
def test_tool_reports_timeouts_as_text_not_exceptions():
    respx.get(URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    tool = make_search_tool(client())
    summary, artifact = tool.func(what="x", where="y", country="in", max_days_old=30)
    assert "failed" in summary.lower() and artifact.postings == [] and artifact.notes[0].kind == "api_error"


@respx.mock
def test_tool_rejects_unsupported_country_without_a_request():
    route = respx.get(url__regex=r".*").respond(json={"results": []})
    summary, artifact = make_search_tool(client()).func(what="x", where="Lagos", country="ng", max_days_old=30)
    assert "not supported" in summary.lower() and route.call_count == 0


@respx.mock
def test_same_search_twice_makes_one_request():
    route = respx.get(URL).respond(json={"count": 1, "results": [RAW]})
    tool = make_search_tool(client())
    tool.func(what="x", where="y", country="in", max_days_old=30)
    tool.func(what="x", where="y", country="in", max_days_old=30)
    assert route.call_count == 1


@respx.mock
def test_request_budget_is_a_hard_cap():
    respx.get(url__regex=r".*").respond(json={"count": 1, "results": [RAW]})
    tool = make_search_tool(client(max_requests=1))
    tool.func(what="a", where="y", country="in", max_days_old=30)
    summary, artifact = tool.func(what="b", where="y", country="in", max_days_old=30)
    assert "budget" in summary.lower() and artifact.postings == []


def test_supported_countries_include_samples():
    assert {"in", "us", "gb"} <= SUPPORTED_COUNTRIES


@respx.mock
def test_budget_is_counted_per_run_using_the_thread_id():
    respx.get(url__regex=r".*").respond(json={"count": 1, "results": [RAW]})
    c = client()
    args = {"what": "x", "where": "y", "country": "in", "max_days_old": 30}
    make_search_tool(c).invoke(args, config={"configurable": {"thread_id": "run-1"}})
    assert c.requests == {"run-1": 1}
