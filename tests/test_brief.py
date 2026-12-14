from datetime import UTC, datetime, timedelta

from scout.brief import assemble_brief, check_draft, no_data_brief, to_markdown
from scout.models import (
    BriefDraft,
    HiringOutlook,
    HiringRequest,
    InsightDraft,
    Posting,
    PostingExtraction,
)
from scout.stats import build_stats

TODAY = datetime(2026, 12, 12, tzinfo=UTC)
REQ = HiringRequest(role="Data Analyst", location="Bangalore", country="in", currency="INR")


def market(n=40):
    postings = [
        Posting(
            id=str(i),
            title=f"Data Analyst {i}",
            company=f"Co{i % 5}",
            location="Bangalore",
            salary_min=(5 + i % 6) * 100000,
            created=TODAY - timedelta(days=i % 20),
            url=f"https://x/{i}",
        )
        for i in range(n)
    ]
    ex = [PostingExtraction(posting_id=str(i), relevant=True, skills=["SQL", "Excel"]) for i in range(n)]
    return postings, ex, build_stats(postings, ex, REQ, TODAY)


def draft(**kw):
    base = dict(
        summary="Steady demand for Data Analysts in Bangalore.",
        insights=[
            InsightDraft(
                dimension="demand", finding="40 relevant postings were found.", evidence_key="demand.relevant_postings"
            ),
            InsightDraft(dimension="skills", finding="SQL leads the skills list.", evidence_key="skills.top"),
            InsightDraft(
                dimension="compensation", finding="Pay is disclosed often.", evidence_key="pay.disclosure_share"
            ),
        ],
        job_title="Data Analyst",
        top_skills=["SQL", "Excel", "Power BI"],
        outlook=HiringOutlook(rating="Competitive", reason="40 relevant postings from 5 employers."),
    )
    return BriefDraft(**{**base, **kw})


def test_valid_draft_has_no_problems():
    _, _, stats = market()
    assert check_draft(draft(), stats) == []


def test_invented_number_in_insight_is_flagged():
    _, _, stats = market()
    bad = draft(
        insights=[
            InsightDraft(
                dimension="demand", finding="There are 999 postings.", evidence_key="demand.relevant_postings"
            ),
            *draft().insights[1:],
        ]
    )
    assert any("999" in p for p in check_draft(bad, stats))


def test_unknown_evidence_key_is_flagged():
    _, _, stats = market()
    bad = draft(insights=[InsightDraft(dimension="demand", finding="x", evidence_key="nope"), *draft().insights[1:]])
    assert any("nope" in p for p in check_draft(bad, stats))


def test_invented_number_in_summary_and_outlook_reason_is_flagged():
    _, _, stats = market()
    problems = check_draft(
        draft(summary="Pay is 99,00,000 INR.", outlook=HiringOutlook(rating="Competitive", reason="Only 8123 jobs.")),
        stats,
    )
    assert any("summary" in p for p in problems) and any("outlook" in p for p in problems)


def test_assemble_drops_bad_insights_and_refills_from_templates():
    postings, ex, stats = market()
    bad = draft(
        insights=[
            InsightDraft(dimension="demand", finding="999 postings.", evidence_key="demand.relevant_postings"),
            *draft().insights[1:],
        ]
    )
    brief = assemble_brief(
        bad, stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    assert len(brief.insights) >= 3
    assert all("999" not in i.finding for i in brief.insights)
    assert brief.run_notes.warnings  # something was removed, so we say so


def test_insights_get_confidence_evidence_count_and_sample_ids_from_code():
    postings, ex, stats = market(40)
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    demand = next(i for i in brief.insights if i.evidence_key == "demand.relevant_postings")
    assert demand.confidence == "High" and demand.evidence_postings == 40 and 1 <= len(demand.evidence_posting_ids) <= 5


def test_small_evidence_is_low_confidence():
    postings, ex, stats = market(8)
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=8, now=TODAY
    )
    assert {i.confidence for i in brief.insights} == {"Low"}


def test_salary_band_comes_from_statistics_and_is_rounded():
    postings, ex, stats = market(40)
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    band = brief.recommendations.salary_band
    assert band and band.low <= band.high and band.currency == "INR" and band.sample_size == 40


def test_missing_salary_gives_a_reason_not_a_zero():
    postings = [Posting(id=str(i), title=f"Data Analyst {i}", company=f"C{i}") for i in range(12)]
    ex = [PostingExtraction(posting_id=p.id, relevant=True, skills=["SQL"]) for p in postings]
    stats = build_stats(postings, ex, REQ, TODAY)
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=12, now=TODAY
    )
    assert brief.recommendations.salary_band is None and "Not enough" in brief.recommendations.salary_band_note


def test_unknown_recommended_skill_is_replaced_by_a_counted_one():
    postings, ex, stats = market()
    brief = assemble_brief(
        draft(top_skills=["SQL", "Excel", "Quantum Basket Weaving"]),
        stats,
        postings,
        ex,
        REQ,
        notes=[],
        qa=[],
        plan=None,
        fetch_rounds=1,
        adzuna_total=40,
        now=TODAY,
    )
    assert "Quantum Basket Weaving" not in brief.recommendations.top_skills


def test_only_counted_skills_are_recommended_even_if_fewer_than_three():
    postings = [Posting(id=str(i), title=f"Data Analyst {i}", company=f"C{i}") for i in range(12)]
    ex = [PostingExtraction(posting_id=p.id, relevant=True, skills=["SQL"]) for p in postings]
    stats = build_stats(postings, ex, REQ, TODAY)
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=12, now=TODAY
    )
    assert brief.recommendations.top_skills == ["SQL"]


def test_no_data_brief_has_no_outlook_and_says_why():
    b = no_data_brief(REQ, notes=[], qa=[], plan=None, fetch_rounds=3, now=TODAY)
    assert b.no_data and b.outlook is None and b.insights == [] and "No market data" in b.summary


def test_markdown_has_every_section_and_escapes_text():
    postings, ex, stats = market()
    evil = draft(summary="Good <script>alert(1)</script> market.")
    brief = assemble_brief(
        evil, stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    md = to_markdown(brief, postings)
    for heading in ("At a glance", "Summary", "Key findings", "How this brief was made"):
        assert heading in md
    assert "<script>" not in md and "Jobs data by Adzuna" in md


def test_markdown_for_no_data_brief():
    md = to_markdown(no_data_brief(REQ, notes=[], qa=[], plan=None, fetch_rounds=3, now=TODAY), [])
    assert "No market data available" in md


def build(job_title):
    postings, ex, stats = market()
    return assemble_brief(
        draft(job_title=job_title), stats, postings, ex, REQ,
        notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY,
    )  # fmt: skip


def test_job_title_not_seen_in_postings_is_replaced_and_reported():
    brief = build("Principal Data Wizard")
    assert brief.recommendations.job_title != "Principal Data Wizard"
    assert any("job title" in w.lower() for w in brief.run_notes.warnings)


def test_job_title_seen_in_postings_or_matching_the_request_is_kept():
    assert build("data analyst 3").recommendations.job_title == "data analyst 3"
    assert build("Data Analyst").recommendations.job_title == "Data Analyst"


def test_salary_count_is_reported_even_below_the_band_threshold():
    postings, ex, stats = market(3)  # 3 salaries: too few for a band, but they still count
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=3, now=TODAY
    )
    assert brief.recommendations.salary_band is None
    assert brief.run_notes.salary_samples == 3


def test_summary_is_cut_to_three_sentences():
    long = draft(summary="One. Two. Three. Four.")
    postings, ex, stats = market()
    brief = assemble_brief(
        long, stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=3, now=TODAY
    )
    assert brief.summary == "One. Two. Three."


def test_finding_that_pastes_a_statistic_label_is_flagged_and_replaced():
    postings, ex, stats = market()
    pasted = InsightDraft(
        dimension="skills", finding="Employers prioritize Most requested skills: SQL (40).", evidence_key="skills.top"
    )
    bad = draft(insights=[draft().insights[0], pasted, draft().insights[2]])
    assert any("label" in p for p in check_draft(bad, stats))
    brief = assemble_brief(
        bad, stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    assert not any("prioritize Most requested" in i.finding for i in brief.insights)


def test_repeated_notes_from_rerun_nodes_are_listed_once():
    from scout.models import Note

    postings, ex, stats = market()
    same = Note(kind="assumption", node="intake", text="Used your saved country (IN) from an earlier run.")
    brief = assemble_brief(
        draft(), stats, postings, ex, REQ, notes=[same, same], qa=[], plan=None, fetch_rounds=1, adzuna_total=100,
        now=TODAY,
    )  # fmt: skip
    assert brief.run_notes.assumptions == [same.text]


def test_findings_are_trimmed_and_start_with_a_capital():
    postings, ex, stats = market()
    first = draft().insights[0]
    messy = first.model_copy(update={"finding": " " + first.finding[0].lower() + first.finding[1:]})
    bad = draft(insights=[messy, *draft().insights[1:]])
    brief = assemble_brief(
        bad, stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    assert brief.insights[0].finding == first.finding[0].upper() + first.finding[1:]


def test_outlook_rating_comes_from_the_rule_not_the_model():
    from scout.stats import outlook_rating

    postings, ex, stats = market()
    d = draft()
    d.outlook.rating = "Hard to fill" if d.outlook.rating != "Hard to fill" else "Favourable"
    brief = assemble_brief(
        d, stats, postings, ex, REQ, notes=[], qa=[], plan=None, fetch_rounds=1, adzuna_total=100, now=TODAY
    )
    s = stats.stats
    rule = outlook_rating(s["demand.relevant_postings"].value, s["demand.distinct_employers"].value,
                          s["demand.recent_7d_share"].value)  # fmt: skip
    assert brief.outlook.rating == rule != d.outlook.rating
