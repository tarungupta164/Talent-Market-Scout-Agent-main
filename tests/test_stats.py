from datetime import UTC, datetime, timedelta

import pytest

from scout.models import HiringRequest, Posting, PostingExtraction
from scout.stats import (
    annual_salary,
    build_stats,
    canonical_skill,
    confidence,
    dedupe,
    format_money,
    outlook_rating,
    salary_summary,
    skill_counts,
)

TODAY = datetime(2026, 12, 12, tzinfo=UTC)
REQ = HiringRequest(role="Data Analyst", location="Bangalore", country="in", currency="INR")


def p(id="1", **kw):
    base = {"title": f"Data Analyst {id}", "company": f"Co{id}", "location": "Bangalore"}
    return Posting(id=id, **{**base, **kw})


def ex(id, skills=(), relevant=True, analysed=True):
    return PostingExtraction(posting_id=id, relevant=relevant, skills=list(skills), analysed=analysed)


# ---- dedupe ----
def test_dedupe_by_id_then_by_title_company_city():
    same_id = [p("1"), p("1", title="Other")]
    repost = [p("1", title="Data Analyst", company="Acme"), p("2", title="data  analyst!", company="ACME")]
    assert [x.id for x in dedupe(same_id)] == ["1"]
    assert [x.id for x in dedupe(repost)] == ["1"]


def test_dedupe_treats_company_suffix_variants_as_one_ad():
    ads = [p("1", title="Data Analyst", company="Acme Corp"), p("2", title="Data Analyst", company="Acme, Inc.")]
    assert [x.id for x in dedupe(ads)] == ["1"]


# ---- salary ----
@pytest.mark.parametrize(
    "kw,currency,expected",
    [
        ({"salary_min": 600000, "salary_max": 800000}, "INR", 700000),  # midpoint, already annual
        ({"salary_min": 700000}, "INR", 700000),  # one bound only
        ({"salary_min": 500, "salary_max": 700}, "INR", 600 * 2080),  # hourly INR (below 1,000)
        ({"salary_min": 50000, "salary_max": 70000}, "INR", 60000 * 12),  # monthly INR (below 1,00,000)
        ({"salary_min": 40, "salary_max": 60}, "USD", 50 * 2080),  # hourly USD
        ({"salary_min": 6000, "salary_max": 8000}, "USD", 7000 * 12),  # monthly USD
        ({"salary_min": 90000, "salary_max": 110000}, "USD", 100000),  # annual USD
    ],
)
def test_annual_salary_conversions(kw, currency, expected):
    assert annual_salary(p(**kw), currency) == (expected, "ok")


@pytest.mark.parametrize(
    "kw,reason",
    [
        ({"salary_min": 600000, "salary_is_predicted": True}, "predicted"),
        ({}, "not_disclosed"),
        ({"salary_min": 600000, "contract_time": "part_time"}, "part_time"),
        ({"salary_min": 900000000}, "out_of_range"),
    ],
)
def test_annual_salary_exclusions(kw, reason):
    assert annual_salary(p(**kw), "INR") == (None, reason)


def test_salary_summary_median_and_middle_50():
    postings = [p(str(i), salary_min=i * 100000) for i in range(1, 10)]  # 1..9 lakh
    s = salary_summary(postings, "INR")
    assert s["median"] == 500000 and s["p25"] == 300000 and s["p75"] == 700000 and s["n"] == 9


def test_salary_summary_needs_five_samples():
    s = salary_summary([p(str(i), salary_min=500000 + i) for i in range(4)], "INR")
    assert s["median"] is None and s["n"] == 4


def test_disclosure_share_excludes_predicted():
    postings = [p("1", salary_min=600000), p("2", salary_min=600000, salary_is_predicted=True), p("3"), p("4")]
    s = salary_summary(postings, "INR")
    assert s["disclosure_share"] == 0.25 and s["excluded"]["predicted"] == 1


# ---- skills ----
@pytest.mark.parametrize(
    "a,b", [("Postgres", "PostgreSQL"), ("MS Excel", "excel"), ("power bi", "PowerBI"), ("node.js", "Node JS")]
)
def test_skill_variants_share_a_key(a, b):
    assert canonical_skill(a)[0] == canonical_skill(b)[0]


def test_skill_counts_once_per_posting_and_merges_variants():
    out = skill_counts([ex("1", ["Postgres", "PostgreSQL", "SQL"]), ex("2", ["postgresql"]), ex("3", ["SQL", "SQL"])])
    assert {s["skill"]: s["count"] for s in out} == {"PostgreSQL": 2, "SQL": 2}


def test_skill_counts_ignore_irrelevant_and_unanalysed():
    out = skill_counts([ex("1", ["SQL"], relevant=False), ex("2", [], analysed=False), ex("3", ["SQL"])])
    assert out == [{"skill": "SQL", "count": 1, "share": 1.0}]  # share of analysed relevant postings


def test_unknown_skill_uses_most_common_spelling():
    assert skill_counts([ex("1", ["dbt"]), ex("2", ["dbt"]), ex("3", ["DBT"])])[0]["skill"] == "dbt"


# ---- confidence ----
@pytest.mark.parametrize("n,tag", [(0, "Low"), (9, "Low"), (10, "Medium"), (29, "Medium"), (30, "High"), (500, "High")])
def test_confidence_thresholds(n, tag):
    assert confidence(n) == tag


# ---- formatting ----
def test_format_money_uses_indian_grouping_for_inr():
    assert format_money(950000, "INR") == "9,50,000 INR per year"
    assert format_money(95000, "USD") == "95,000 USD per year"


# ---- build_stats ----
def make_market():
    postings = [
        p(str(i), salary_min=(5 + i) * 100000, created=TODAY - timedelta(days=i), company=f"Co{i % 3}")
        for i in range(10)
    ]
    postings.append(p("x", salary_min=700000, salary_is_predicted=True))
    extractions = [ex(str(i), ["SQL", "Excel"] if i % 2 else ["SQL"]) for i in range(10)]
    return postings, [*extractions, ex("x", [], relevant=False)]


def test_build_stats_keys_values_and_evidence_counts():
    postings, extractions = make_market()
    st = build_stats(postings, extractions, REQ, TODAY).stats
    assert st["demand.relevant_postings"].value == 10 and st["demand.relevant_postings"].n == 10
    assert st["pay.median"].n == 10 and st["pay.median"].display.endswith("INR per year")
    assert st["demand.recent_7d_share"].display.startswith("80%")  # ages 0..9 days: 8 of 10 within 7 days
    assert st["demand.distinct_employers"].value == 3
    assert st["skills.top"].value[0] == {"skill": "SQL", "count": 10, "share": 1.0}
    assert st["data.excluded"].value["off_role"] == 1


def test_build_stats_leaves_out_salary_stats_when_too_few_samples():
    postings = [p(str(i)) for i in range(8)]
    s = build_stats(postings, [ex(str(i)) for i in range(8)], REQ, TODAY)
    assert "pay.median" not in s.stats and "pay.middle_50" not in s.stats
    assert s.stats["pay.disclosure_share"].display.startswith("0%")


def test_build_stats_counts_unanalysed_in_demand_but_not_skills():
    postings = [p(str(i), salary_min=600000 + i) for i in range(6)]
    extractions = [ex(str(i), ["SQL"]) for i in range(4)] + [ex(str(i), [], analysed=False) for i in (4, 5)]
    st = build_stats(postings, extractions, REQ, TODAY).stats
    assert st["demand.relevant_postings"].value == 6
    assert st["skills.top"].n == 4 and st["data.excluded"].value["unanalysed"] == 2


def test_employer_suffixes_merge_into_one_employer():
    names = ["Oracle", "Oracle Corporation", "Oracle Corp.", "Infosys Ltd", "Infosys Private Limited", "Acme Inc"]
    postings = [p(str(i), company=c) for i, c in enumerate(names)]
    st = build_stats(postings, [ex(str(i)) for i in range(len(names))], REQ, TODAY).stats
    assert st["demand.distinct_employers"].value == 3
    assert st["demand.top_employers"].value[0] == {"employer": "Oracle", "count": 3}


@pytest.mark.parametrize(
    "spellings,expected",
    [(["python", "python", "Python"], "Python"), (["sql"], "SQL"), (["tableau"], "Tableau"),
     (["data analysis"], "Data Analysis"), (["dbt", "DBT"], "dbt"), (["pandas"], "pandas")],
)  # fmt: skip
def test_skill_names_are_shown_with_proper_capitals(spellings, expected):
    assert skill_counts([ex(str(i), [s]) for i, s in enumerate(spellings)])[0]["skill"] == expected


@pytest.mark.parametrize(
    "postings,employers,recent_7d,expected",
    [(20, 8, 0.2, "Favourable"), (54, 45, 0.39, "Competitive"), (29, 20, 0.3, "Competitive"),
     (265, 143, 0.48, "Hard to fill"), (265, 143, 0.2, "Competitive")],
)  # fmt: skip
def test_outlook_rating_follows_a_fixed_rule(postings, employers, recent_7d, expected):
    assert outlook_rating(postings, employers, recent_7d) == expected
