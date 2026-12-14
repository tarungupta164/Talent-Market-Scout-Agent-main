"""Turn the model's draft plus computed statistics into the final brief (docs/04-LLD.md 5.7, 5.6)."""

import html
import re
from datetime import datetime
from math import floor, log10

from scout.config import MIN_POSTINGS
from scout.models import (
    QA,
    BriefDraft,
    HiringOutlook,
    HiringRequest,
    Insight,
    InsightDraft,
    MarketBrief,
    MarketStats,
    Note,
    Posting,
    PostingExtraction,
    Recommendations,
    RunNotes,
    SalaryBand,
    SearchPlan,
)
from scout.stats import canonical_skill, confidence, format_money, norm, outlook_rating

_NUMBER = re.compile(r"\d[\d,]*\.?\d*")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUMBER.findall(text)}


def _allowed(stats: MarketStats) -> set[str]:
    return set().union(*(_numbers(s.display) for s in stats.stats.values()))


def _bad_numbers(text: str, allowed: set[str]) -> set[str]:
    return _numbers(text) - allowed


def _pastes_label(text: str, stats: MarketStats) -> bool:
    """'Employers prioritize Most requested skills: SQL (40)' pastes the raw statistic instead of a sentence."""
    lowered = text.lower()
    return any(f"{s.label.lower()}:" in lowered for s in stats.stats.values())


def rating_for(stats: MarketStats) -> str:
    s = stats.stats
    return outlook_rating(
        s["demand.relevant_postings"].value, s["demand.distinct_employers"].value, s["demand.recent_7d_share"].value
    )


def check_draft(draft: BriefDraft, stats: MarketStats) -> list[str]:
    """Return plain-language problems; an empty list means the draft is safe to use."""
    problems, everything = [], _allowed(stats)
    for i, ins in enumerate(draft.insights):
        stat = stats.stats.get(ins.evidence_key)
        if stat is None:
            problems.append(f"insights[{i}].evidence_key '{ins.evidence_key}' is not a known statistic")
        elif extra := _bad_numbers(ins.finding, _numbers(stat.display)):
            problems.append(f"insights[{i}] quotes {sorted(extra)}, which is not in '{ins.evidence_key}'")
        if _pastes_label(ins.finding, stats):
            problems.append(f"insights[{i}] pastes a statistic label; write a plain sentence instead")
    if extra := _bad_numbers(draft.summary, everything):
        problems.append(f"summary quotes {sorted(extra)}, which is not in any statistic")
    if extra := _bad_numbers(draft.outlook.reason, everything):
        problems.append(f"outlook reason quotes {sorted(extra)}, which is not in any statistic")
    return problems


def _sentences_ok(text: str, allowed: set[str]) -> str:
    kept = [s for s in re.split(r"(?<=[.!?])\s+", text) if not _bad_numbers(s, allowed)]
    return " ".join(kept).strip()


def _evidence_ids(key: str, postings: list[Posting], extractions: list[PostingExtraction], currency: str) -> list[str]:
    by_id = {e.posting_id: e for e in extractions}
    relevant = [p for p in postings if by_id.get(p.id) is None or by_id[p.id].relevant]
    if key.startswith("pay."):
        from scout.stats import annual_salary

        relevant = [p for p in relevant if annual_salary(p, currency)[0] is not None]
    elif key.startswith("skills."):
        relevant = [p for p in relevant if by_id.get(p.id) and by_id[p.id].skills]
    return [p.id for p in relevant[:5]]


def _round_sig(value: float, digits: int = 3) -> int:
    return int(round(value, digits - 1 - floor(log10(abs(value))))) if value else 0


def _templates(stats: MarketStats) -> list[InsightDraft]:
    out = []
    for key, dim in (
        ("demand.relevant_postings", "demand"),
        ("pay.median", "compensation"),
        ("skills.top", "skills"),
        ("demand.recent_30d_share", "demand"),
        ("pay.disclosure_share", "compensation"),
    ):
        if key in stats.stats:
            s = stats.stats[key]
            out.append(InsightDraft(dimension=dim, finding=f"{s.label}: {s.display}.", evidence_key=key))
    return out


def assemble_brief(
    draft: BriefDraft,
    stats: MarketStats,
    postings: list[Posting],
    extractions: list[PostingExtraction],
    request: HiringRequest,
    *,
    notes: list[Note],
    qa: list[QA],
    plan: SearchPlan | None,
    fetch_rounds: int,
    adzuna_total: int,
    now: datetime,
    request_text: str | None = None,
) -> MarketBrief:
    notes = list({(n.kind, n.text): n for n in notes}.values())  # intake re-runs after each answer round
    warnings = [n.text for n in notes if n.kind in ("api_error", "limit", "llm_retry", "data")]
    everything = _allowed(stats)

    insights: list[InsightDraft] = []
    for ins in draft.insights:
        stat = stats.stats.get(ins.evidence_key)
        if stat and not _bad_numbers(ins.finding, _numbers(stat.display)) and not _pastes_label(ins.finding, stats):
            text = ins.finding.strip()
            insights.append(ins.model_copy(update={"finding": text[:1].upper() + text[1:]}))
    dropped = len(draft.insights) - len(insights)
    if dropped:
        warnings.append(f"{dropped} generated finding(s) were removed because they did not match the data.")
    used = {i.evidence_key for i in insights}
    for t in _templates(stats):
        if len(insights) >= 3:
            break
        if t.evidence_key not in used:
            insights.append(t)
            used.add(t.evidence_key)

    summary = _sentences_ok(draft.summary, everything)
    summary = " ".join(re.split(r"(?<=[.!?])\s+", summary)[:3])  # the brief asks for 2 to 3 sentences
    if summary != draft.summary.strip():
        warnings.append("Part of the summary was removed because its numbers did not match the data.")
    summary = (
        summary or f"{stats.relevant_postings} relevant postings were found for {request.role} in {request.location}."
    )

    reason = _sentences_ok(draft.outlook.reason, everything)
    if not reason:
        n_emp = stats.stats["demand.distinct_employers"].display
        reason = f"{stats.stats['demand.relevant_postings'].display} from {n_emp}."
    outlook = HiringOutlook(rating=rating_for(stats), reason=reason[:200])

    final = [
        Insight(
            **i.model_dump(),
            evidence_postings=stats.stats[i.evidence_key].n,
            confidence=confidence(stats.stats[i.evidence_key].n),
            evidence_posting_ids=_evidence_ids(i.evidence_key, postings, extractions, stats.currency),
        )
        for i in insights
    ]

    ranked = stats.stats["skills.top"].value
    keep = [x for x in ranked if x["count"] >= 2] or ranked[:3]  # a skill seen once is not a trend
    counted = {canonical_skill(x["skill"])[0]: x["skill"] for x in keep}
    skills = []
    for raw in [*draft.top_skills, *counted.values()]:
        key = canonical_skill(raw)[0]
        if key in counted and counted[key] not in skills:
            skills.append(counted[key])
    skills = skills[:6]
    if 0 < len(skills) < 3:
        warnings.append(f"Only {len(skills)} skill(s) appeared often enough to recommend.")
    title = draft.job_title.strip()
    seen = {norm(p.title) for p in postings} | {norm(request.role)}
    if not title or len(title) > 80 or norm(title) not in seen:
        top = stats.stats["titles.top"].value
        fallback = top[0]["title"] if top else request.role
        if title:
            warnings.append(
                f'The suggested job title "{title[:80]}" does not appear in the postings, so "{fallback}" is used.'
            )
        title = fallback

    band, band_note = None, None
    if "pay.middle_50" in stats.stats:
        low, high = stats.stats["pay.middle_50"].value
        band = SalaryBand(
            low=_round_sig(low),
            high=_round_sig(high),
            currency=stats.currency,
            sample_size=stats.stats["pay.middle_50"].n,
        )
    else:
        excl = stats.stats["data.excluded"].value
        band_note = (
            f"Not enough data: fewer than 5 postings showed a usable salary"
            f"{', and Adzuna estimates were excluded' if excl.get('predicted') else ''}."
        )

    if stats.relevant_postings < MIN_POSTINGS:
        warnings.append(f"Limited data: only {stats.relevant_postings} relevant postings were found.")
    warnings.append("Skill counts come from short description snippets and are a lower bound.")

    return MarketBrief(
        role=request.role,
        location=request.location,
        summary=summary,
        insights=final,
        outlook=outlook,
        recommendations=Recommendations(
            job_title=title, salary_band=band, salary_band_note=band_note, top_skills=skills
        ),
        run_notes=RunNotes(
            request_text=request_text or f"{request.role}, {request.location}",
            questions_and_answers=qa,
            search_plan=plan,
            fetch_rounds=fetch_rounds,
            adzuna_total_matches=adzuna_total,
            unique_postings_fetched=len(postings),
            postings_relevant=stats.relevant_postings,
            salary_samples=stats.stats["pay.samples"].value,
            assumptions=[n.text for n in notes if n.kind == "assumption"],
            warnings=warnings,
            generated_at=now,
        ),
    )


def no_data_brief(
    request: HiringRequest | None, *, notes, qa, plan, fetch_rounds: int, now: datetime,
    request_text: str | None = None, adzuna_total: int = 0, fetched: int = 0, relevant: int = 0,
) -> MarketBrief:  # fmt: skip
    role, where = (request.role, request.location) if request else ("", "")
    summary = "No market data available: no postings could be found or the request could not be searched."
    if fetched:
        matched = f"only {relevant} matched the role" if relevant else "none matched the role"
        summary = (f"{fetched} postings were read and {matched}, too few to judge the market. "
                   "Try a broader job title or a larger place.")  # fmt: skip
    return MarketBrief(
        role=role,
        location=where,
        no_data=True,
        summary=summary,
        run_notes=RunNotes(
            request_text=request_text or f"{role}, {where}".strip(", "),
            questions_and_answers=qa,
            search_plan=plan,
            fetch_rounds=fetch_rounds,
            adzuna_total_matches=adzuna_total,
            unique_postings_fetched=fetched,
            postings_relevant=relevant,
            salary_samples=0,
            assumptions=list(dict.fromkeys(n.text for n in notes if n.kind == "assumption")),
            warnings=list(dict.fromkeys(n.text for n in notes if n.kind in ("api_error", "limit", "broaden", "data"))),
            generated_at=now,
        ),
    )


# ---- Markdown ----
def _e(text: str) -> str:
    return html.escape(text, quote=False)


def to_markdown(brief: MarketBrief, postings: list[Posting]) -> str:
    notes = brief.run_notes
    if brief.no_data:
        lines = [
            f"# Market brief: {_e(brief.role)}, {_e(brief.location)}".rstrip(", "),
            "",
            "## No market data available",
            "",
            _e(brief.summary),
            "",
        ]
    else:
        rec, by_id = brief.recommendations, {p.id: p for p in postings}
        band = rec.salary_band
        pay = (
            (
                f"{format_money(band.low, band.currency).rsplit(' per year', 1)[0]} to "
                f"{format_money(band.high, band.currency)}"
            )
            if band
            else "Not enough data"
        )
        lines = [
            f"# Market brief: {_e(brief.role)}, {_e(brief.location)}",
            "",
            "## At a glance",
            "",
            f"- **Outlook:** {brief.outlook.rating}: {_e(brief.outlook.reason)}",
            f"- **Salary band:** {pay}",
            f"- **Lead with these skills:** {_e(', '.join(rec.top_skills)) or 'Not enough data'}",
            f"- **Suggested job title:** {_e(rec.job_title)}",
            "",
            "## Summary",
            "",
            _e(brief.summary),
            "",
            "## Key findings",
            "",
        ]
        for i in brief.insights:
            links = ", ".join(
                f"[{_e(by_id[x].title)}]({by_id[x].url})"
                for x in i.evidence_posting_ids[:3]
                if x in by_id and by_id[x].url.startswith("https://")
            )
            lines.append(
                f"- {_e(i.finding)} **{i.confidence}** confidence, {i.evidence_postings} postings."
                + (f" Examples: {links}" if links else "")
            )
        if band is None and rec.salary_band_note:
            lines.append(f"- Salary: {_e(rec.salary_band_note)}")
        lines.append("")
    lines += ["## How this brief was made", "", f"- **Request:** {_e(notes.request_text)}"]
    for q in notes.questions_and_answers:
        lines.append(f"- **Asked:** {_e(q.question)} **Answer:** {_e(q.answer) or '(no preference)'}")
    lines += [
        f"- **Postings:** Adzuna lists {notes.adzuna_total_matches} matches; "
        f"we read {notes.unique_postings_fetched} unique "
        f"postings, {notes.postings_relevant} matched the role, {notes.salary_samples} published a salary.",
        f"- **Search rounds:** {notes.fetch_rounds}",
    ]
    lines += [f"- **Assumption:** {_e(a)}" for a in notes.assumptions]
    lines += [f"- **Note:** {_e(w)}" for w in notes.warnings]
    lines += ["", "_Jobs data by Adzuna (adzuna.com)._", ""]
    return "\n".join(lines)
