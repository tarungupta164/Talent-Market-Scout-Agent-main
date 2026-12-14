"""Pure functions over postings. No I/O, no LLM (docs/04-LLD.md section 5)."""

import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime

from scout.config import (
    COMPETITIVE_MIN_EMPLOYERS,
    COMPETITIVE_MIN_POSTINGS,
    HARD_TO_FILL_MIN_POSTINGS,
    HARD_TO_FILL_MIN_RECENT_7D,
    MAX_POSTINGS,
    MIN_SALARY_SAMPLES,
)
from scout.models import HiringRequest, MarketStats, Posting, PostingExtraction, Stat

HOURS_PER_YEAR = 2080  # 40 hours x 52 weeks
CURRENCY_BY_COUNTRY = {
    "in": "INR", "us": "USD", "gb": "GBP", "au": "AUD", "ca": "CAD", "nz": "NZD", "sg": "SGD", "ch": "CHF",
    "de": "EUR", "fr": "EUR", "es": "EUR", "it": "EUR", "nl": "EUR", "be": "EUR", "at": "EUR",
    "pl": "PLN", "br": "BRL", "mx": "MXN", "za": "ZAR",
}  # fmt: skip
# currency -> (hourly if below, monthly if below, valid annual range)
_MAJOR = (500, 20_000, (10_000, 1_000_000))
SALARY_RULES = {"INR": (1_000, 100_000, (100_000, 50_000_000)), **dict.fromkeys(
    ["USD", "GBP", "EUR", "CAD", "AUD", "SGD", "NZD", "CHF"], _MAJOR)}  # fmt: skip


def norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (text or "").lower())).strip()


_SUFFIXES = "inc|incorporated|corp|corporation|co|company|llc|llp|ltd|limited|plc|pvt|private|gmbh"
_COMPANY_SUFFIX = re.compile(rf"(\s+({_SUFFIXES}))+$")


def employer_key(name: str | None) -> str:
    """'Oracle Corporation' and 'Oracle' count as one employer."""
    return _COMPANY_SUFFIX.sub("", norm(name)) or norm(name)


def dedupe(postings: list[Posting]) -> list[Posting]:
    """Keep the first posting per Adzuna id, then per (title, employer, city). Cap at MAX_POSTINGS."""
    seen_ids, seen_keys, out = set(), set(), []
    for p in postings:
        key = (norm(p.title), employer_key(p.company), norm((p.location or "").split(",")[0]))
        if p.id in seen_ids or key in seen_keys:
            continue
        seen_ids.add(p.id)
        seen_keys.add(key)
        out.append(p)
    return out[:MAX_POSTINGS]


# ---- money ----
def _group_indian(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
    return f"{head},{tail}"


def format_money(value: float, currency: str) -> str:
    n = round(value)
    text = _group_indian(n) if currency == "INR" else f"{n:,}"
    return f"{text} {currency} per year"


# ---- salary ----
def annual_salary(p: Posting, currency: str) -> tuple[float | None, str]:
    """Return (annual value, "ok") or (None, reason it was left out)."""
    if p.salary_is_predicted:
        return None, "predicted"
    bounds = [v for v in (p.salary_min, p.salary_max) if v]
    if not bounds:
        return None, "not_disclosed"
    if p.contract_time == "part_time":
        return None, "part_time"
    value = sum(bounds) / len(bounds)
    rule = SALARY_RULES.get(currency)
    if rule is None:  # unknown currency: no conversion, no range check
        return value, "ok"
    hourly_below, monthly_below, (low, high) = rule
    value *= HOURS_PER_YEAR if value < hourly_below else 12 if value < monthly_below else 1
    return (value, "ok") if low <= value <= high else (None, "out_of_range")


def salary_summary(postings: list[Posting], currency: str) -> dict:
    samples, excluded = [], Counter()
    for p in postings:
        value, reason = annual_salary(p, currency)
        if value is None:
            excluded[reason] += 1
        else:
            samples.append(value)
    n = len(samples)
    out = {"n": n, "median": None, "p25": None, "p75": None, "excluded": dict(excluded),
           "disclosure_share": n / len(postings) if postings else 0.0}  # fmt: skip
    if n >= MIN_SALARY_SAMPLES:
        q = statistics.quantiles(samples, n=4, method="inclusive")
        out.update(median=statistics.median(samples), p25=q[0], p75=q[2])
    return out


# ---- skills ----
SKILL_ALIASES = {
    "postgres": "PostgreSQL", "postgresql": "PostgreSQL", "postgre sql": "PostgreSQL",
    "ms excel": "Excel", "excel": "Excel", "advanced excel": "Excel", "microsoft excel": "Excel",
    "power bi": "Power BI", "powerbi": "Power BI", "microsoft power bi": "Power BI",
    "js": "JavaScript", "javascript": "JavaScript",
    "node": "Node.js", "nodejs": "Node.js", "node js": "Node.js",
    "k8s": "Kubernetes", "kubernetes": "Kubernetes",
    "aws": "AWS", "amazon web services": "AWS",
    "gcp": "Google Cloud", "google cloud": "Google Cloud", "google cloud platform": "Google Cloud",
    "ml": "Machine Learning", "machine learning": "Machine Learning",
    "sql": "SQL", "etl": "ETL", "sas": "SAS", "sap": "SAP", "api": "API", "apis": "API", "html": "HTML",
    "css": "CSS", "ai": "AI", "nlp": "NLP", "llm": "LLM", "llms": "LLM", "ci cd": "CI/CD", "r": "R", "c": "C",
    "c++": "C++", "c#": "C#", "net": ".NET", "typescript": "TypeScript", "github": "GitHub",
    "pytorch": "PyTorch", "tensorflow": "TensorFlow", "mysql": "MySQL", "mongodb": "MongoDB", "ios": "iOS",
    "dbt": "dbt", "pandas": "pandas", "numpy": "numpy", "scikit learn": "scikit-learn",  # lowercase by design
}  # fmt: skip


def canonical_skill(raw: str) -> tuple[str, str]:
    """Return (key, display name). Variants of one skill share a key."""
    key = re.sub(r"\s+", " ", re.sub(r"[.\-_/]", " ", raw.lower())).strip(" ,;:()")
    if key in SKILL_ALIASES:
        return SKILL_ALIASES[key].lower(), SKILL_ALIASES[key]
    return key, raw.strip()


def _skill_name(spellings: Counter) -> str:
    """Prefer a spelling with capitals ('Python' over 'python'); else capitalise each word."""
    names = [s for s, _ in spellings.most_common()]
    cased = [s for s in names if s != s.lower()]
    if cased or names[0] in SKILL_ALIASES.values():
        return (cased or names)[0]
    return " ".join(w[:1].upper() + w[1:] for w in names[0].split())


def skill_counts(extractions: list[PostingExtraction]) -> list[dict]:
    usable = [e for e in extractions if e.relevant and e.analysed]
    counts, spellings = Counter(), defaultdict(Counter)
    for e in usable:
        keys = set()
        for raw in e.skills:
            key, display = canonical_skill(raw)
            if key:
                keys.add(key)
                spellings[key][display] += 1
        counts.update(keys)
    total = len(usable) or 1
    return [
        {"skill": _skill_name(spellings[k]), "count": c, "share": round(c / total, 3)}
        for k, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


# ---- confidence ----
def confidence(n: int) -> str:
    return "High" if n >= 30 else "Medium" if n >= 10 else "Low"


def outlook_rating(relevant: int, employers: int, recent_7d: float) -> str:
    """Hiring outlook from demand: the same numbers always give the same rating."""
    if relevant >= HARD_TO_FILL_MIN_POSTINGS and recent_7d >= HARD_TO_FILL_MIN_RECENT_7D:
        return "Hard to fill"
    if employers >= COMPETITIVE_MIN_EMPLOYERS or relevant >= COMPETITIVE_MIN_POSTINGS:
        return "Competitive"
    return "Favourable"


# ---- build everything ----
def _pct(x: float) -> str:
    return f"{round(x * 100)}%"


def build_stats(
    postings: list[Posting], extractions: list[PostingExtraction], request: HiringRequest, today: datetime
) -> MarketStats:
    by_id = {e.posting_id: e for e in extractions}
    relevant = [p for p in postings if by_id.get(p.id, PostingExtraction(posting_id=p.id, relevant=True)).relevant]
    currency = request.currency or CURRENCY_BY_COUNTRY.get(request.country or "", "USD")
    n = len(relevant)
    stats: dict[str, Stat] = {}

    def add(key, dimension, label, value, display, count):
        stats[key] = Stat(key=key, dimension=dimension, label=label, value=value, display=display, n=count)

    add("demand.relevant_postings", "demand", "Relevant postings", n, f"{n} relevant postings", n)

    dated = [p for p in relevant if p.created]
    for days in (7, 30):
        share = sum((today - p.created).days <= days for p in dated) / len(dated) if dated else 0
        add(f"demand.recent_{days}d_share", "demand", f"Posted in last {days} days", share,
            f"{_pct(share)} posted in the last {days} days", len(dated))  # fmt: skip

    companies = Counter(employer_key(p.company) for p in relevant if p.company)
    names: dict[str, str] = {}
    for name in sorted({p.company for p in relevant if p.company}, key=len, reverse=True):
        names[employer_key(name)] = name  # shortest spelling wins, e.g. "Oracle" over "Oracle Corporation"
    with_company = sum(companies.values())
    add("demand.distinct_employers", "demand", "Distinct employers", len(companies),
        f"{len(companies)} different employers", with_company)  # fmt: skip
    top = [{"employer": names[k], "count": c} for k, c in companies.most_common(5)]
    add("demand.top_employers", "demand", "Top employers", top,
        ", ".join(f"{t['employer']} ({t['count']})" for t in top), with_company)  # fmt: skip

    pay = salary_summary(relevant, currency)
    add("pay.disclosure_share", "compensation", "Postings showing pay", pay["disclosure_share"],
        f"{_pct(pay['disclosure_share'])} of postings show a salary", n)  # fmt: skip
    add("pay.samples", "compensation", "Postings with a usable salary", pay["n"],
        f"{pay['n']} postings show a usable salary", n)  # fmt: skip
    if pay["median"] is not None:
        add("pay.median", "compensation", "Median annual salary", pay["median"],
            format_money(pay["median"], currency), pay["n"])  # fmt: skip
        low, high = format_money(pay["p25"], currency), format_money(pay["p75"], currency)
        add("pay.middle_50", "compensation", "Middle 50% of salaries", [pay["p25"], pay["p75"]],
            f"{low.rsplit(' per year', 1)[0]} to {high}", pay["n"])  # fmt: skip

    skills = skill_counts(extractions)[:10]
    analysed = sum(1 for e in extractions if e.relevant and e.analysed)
    add("skills.top", "skills", "Most requested skills", skills,
        ", ".join(f"{s['skill']} ({s['count']})" for s in skills), analysed)  # fmt: skip

    titles = Counter(norm(p.title) for p in relevant)
    shown = {norm(p.title): p.title for p in relevant}
    top_titles = [{"title": shown[k], "count": c} for k, c in titles.most_common(5)]
    add("titles.top", "demand", "Most common titles", top_titles,
        ", ".join(f"{t['title']} ({t['count']})" for t in top_titles), n)  # fmt: skip

    excluded = {
        "off_role": len(postings) - n,
        "unanalysed": sum(1 for e in extractions if e.relevant and not e.analysed),
        **{k: v for k, v in pay["excluded"].items()},
    }
    shown_excluded = ", ".join(f"{v} {k}" for k, v in excluded.items())
    add("data.excluded", "data", "Left out of the numbers", excluded, shown_excluded, len(postings))
    return MarketStats(currency=currency, relevant_postings=n, stats=stats)
