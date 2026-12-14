# Low-Level Design (LLD)


## 1. Purpose

This document describes the code: the files, the functions in each file, the data models, the algorithms,
the constants, error handling and the test plan. A developer should be able to build the agent from this
document and the [State Machine](03-STATE-MACHINE.md) without guessing.

## 2. Repository layout

```text
Talent-Market-Scout-Agent/
├── src/scout/
│   ├── __init__.py
│   ├── __main__.py      # CLI entry point: python -m scout
│   ├── config.py        # settings from .env, constants
│   ├── models.py        # Pydantic models and ScoutState
│   ├── adzuna.py        # Adzuna HTTP client and the search_jobs tool
│   ├── stats.py         # pure functions: salary, skills, demand, confidence
│   ├── prompts.py       # every LLM prompt, in one place
│   ├── nodes.py         # node functions and routing functions
│   ├── graph.py         # StateGraph wiring and compile
│   ├── runner.py        # start_run / resume_run, used by the CLI and the web app
│   ├── render.py        # MarketBrief to Markdown, file output
│   └── web.py           # FastAPI backend for the web page (API Design §8)
├── web/                 # index.html, app.js, styles.css: plain HTML, CSS and JS
├── tests/
│   ├── fixtures/        # saved Adzuna responses, sample postings
│   ├── test_stats.py
│   ├── test_adzuna.py
│   ├── test_routing.py
│   ├── test_graph.py
│   ├── test_brief.py
│   └── test_web.py
├── samples/             # two sample runs (deliverable)
├── docs/                # these documents
├── .env.example
├── .gitignore
├── pyproject.toml
└── README.md
```

Each module has one job. Dependencies point one way: `__main__` and `web` → `runner` → `graph` → `nodes` →
(`adzuna`, `stats`, `prompts`, `render`) → `models` → `config`. Nothing imports `graph` or `runner` except the interfaces.

## 3. Module design

### 3.1 `config.py`

| Item | Description |
|---|---|
| `Settings` (`pydantic-settings`) | `adzuna_app_id`, `adzuna_app_key`, `openrouter_api_key` (as `SecretStr`), `llm_model`, `fallback_model`, `mongodb_uri` (optional, `SecretStr`), `log_level`. |
| `load_settings() -> Settings` | Reads `.env` and the environment. Raises `ConfigError` naming every missing or malformed variable. Secrets print as `**********`. |
| Constants | All values from §6, as module-level names. |

### 3.2 `models.py`

All data models (see §4) and the `ScoutState` `TypedDict` (see [State Machine §3](03-STATE-MACHINE.md#3-state-schema)).

### 3.3 `adzuna.py`

| Function | Description |
|---|---|
| `AdzunaClient(settings, *, transport=None)` | Holds an `httpx.Client` with a timeout. `transport` lets tests inject a mock. |
| `AdzunaClient.search(what, where, country, max_days_old, page) -> AdzunaPage` | One HTTP request with throttle and retries (§5.9). Returns parsed postings and the total count. |
| `parse_result(raw: dict, query: str, now: datetime) -> Posting \| None` | Converts one Adzuna result to a `Posting`. Returns `None` if `id` or `title` is missing. Rules: `salary_is_predicted` is true for `1`, `"1"` or `true` and false otherwise; `created` is parsed as UTC (`Z` suffix) and set to `None` if it is more than one day in the future; the description goes through `clean_text`. |
| `clean_text(text) -> str` | Removes HTML tags, masks emails, phone numbers and URLs as `[email]`, `[phone]`, `[link]`, escapes `<posting>` tags, collapses spaces, truncates to `DESCRIPTION_CHARS`. |
| `search_jobs` (`@tool`, `response_format="content_and_artifact"`) | The tool bound to the model. Fetches up to `MAX_PAGES_PER_CALL` pages. Returns `(summary_text, SearchArtifact)`, where `SearchArtifact` holds `postings`, `notes` and Adzuna's `total_count`. Bad queries, timeouts and limits become a fixed summary text plus a `Note`, never raw API text. The one exception is a 401 or 403: it raises `ConfigError`, which stops the run (exit code 2), because no later search can succeed. `ToolNode` is built with `handle_tool_errors=False` so this error is not turned into a message for the model. |
| `redact(text: str) -> str` | Masks `app_id=...` and `app_key=...` in any string before it is logged or stored. |

**Request budget.** The client counts HTTP requests per `thread_id` (read from the tool's `RunnableConfig`).
When `MAX_API_REQUESTS_PER_RUN` is reached, `search_jobs` makes no request and returns
*"Search budget used up. Stop searching and finish."* This is a hard cap that does not depend on the model obeying its prompt.
The counter and the throttle's last-request time are guarded by one `threading.Lock`, because the web app can run
two runs at once in different threads.

**Tool-call cap.** `fetch_agent` keeps at most `MAX_TOOL_CALLS_PER_ROUND` tool calls from one model message and drops
the rest with a `limit` note, so a model that asks for 50 searches gets 6.

### 3.4 `stats.py` (pure functions, no I/O)

| Function | Description |
|---|---|
| `dedupe(postings) -> list[Posting]` | §5.1. |
| `annual_salary(posting, currency) -> SalaryValue \| None` | §5.2. Returns the annual value and how it was converted, or `None`. |
| `salary_summary(postings, currency) -> SalarySummary` | Median, P25, P75, sample size, disclosure share, exclusion counts. §5.3. |
| `canonical_skill(raw) -> tuple[str, str]` | Returns `(key, display_name)`. §5.4. |
| `skill_counts(extractions) -> list[SkillCount]` | Each skill counted once per posting. §5.4. |
| `demand_summary(postings, today) -> DemandSummary` | Counts, recency shares, top employers, distinct employers. §5.5. |
| `title_counts(postings) -> list[TitleCount]` | Most common normalised titles. Used for the job-title recommendation. |
| `confidence(n: int) -> Literal["High","Medium","Low"]` | §5.6. |
| `build_stats(postings, extractions, request, today) -> MarketStats` | Calls the above and returns every statistic with key, display text and evidence count. |

### 3.5 `prompts.py`

One constant per LLM call: `INTAKE_SYSTEM`, `PLAN_SYSTEM`, `FETCH_SYSTEM`, `BROADEN_ROUND_1`, `BROADEN_ROUND_2`,
`ANALYSE_SYSTEM`, `BRIEF_SYSTEM`, plus small `format_*` helpers that build the user message. Full text in
[LLM Design](06-LLM-DESIGN.md).

### 3.6 `nodes.py`

One function per node, named as in the [State Machine](03-STATE-MACHINE.md#4-nodes), each with the signature
`def node(state: ScoutState) -> dict` (or `BatchInput` for `analyse_batch`). Each returns only the fields it changes.

Routing functions: `route_after_intake`, `route_after_approval`, `route_after_fetch_agent`, `route_after_tools`,
`route_after_collect`, `route_after_aggregate`.

Nodes get the LLM and the tool through a small `Deps` object (`llm`, `search_tool`, `today`) bound when the graph is
built. This lets tests pass a fake LLM and a fake tool without patching.

**Plan-driven fallback.** If the model makes no tool call on the first turn of a fetch round, `fetch_agent` builds
the calls itself from the plan: an `AIMessage` with one `search_jobs` call per title variant, each with a stable ID
(`plan-<round>-<i>`), so `ToolNode` runs them like any other call. A `data` note records it.

**Notes from the tool.** `collect` reads the `SearchArtifact` of every `ToolMessage` since the last collect, and
moves their postings and notes into state. Notes are never written from inside the tool.

### 3.7 `graph.py`

```python
def build_graph(deps: Deps, checkpointer=None) -> CompiledStateGraph:
    g = StateGraph(ScoutState)
    g.add_node("intake", partial(intake, deps=deps))
    # ... one add_node per node
    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", route_after_intake, ["clarify", "plan", "write_brief"])
    g.add_edge("clarify", "intake")
    g.add_edge("plan", "fetch_agent")
    g.add_conditional_edges("fetch_agent", route_after_fetch_agent, ["tools", "collect"])
    g.add_conditional_edges("tools", route_after_tools, ["fetch_agent", "collect"])
    g.add_conditional_edges("collect", route_after_collect, ["broaden", "analyse_batch", "aggregate", "write_brief"])
    g.add_edge("broaden", "fetch_agent")
    g.add_edge("analyse_batch", "aggregate")
    g.add_conditional_edges("aggregate", route_after_aggregate, ["broaden", "write_brief"])
    g.add_edge("write_brief", END)
    return g.compile(checkpointer=checkpointer or MemorySaver())  # web app passes MongoDBSaver
```

The runner invokes the graph with `{"configurable": {"thread_id": ...}, "max_concurrency": MAX_PARALLEL_BATCHES}`,
so at most 4 `analyse_batch` calls run at the same time, however many batches there are.

### 3.8 `runner.py`

| Function | Description |
|---|---|
| `start_run(request_text, *, thread_id=None) -> RunResult` | Validates input length, creates a thread, invokes the graph. |
| `resume_run(thread_id, answers) -> RunResult` | Invokes the graph with `Command(resume={"answers": answers})`. |
| `RunResult` | `status` (`"needs_input"`, `"done"`, `"error"`), `thread_id`, `questions`, `brief`, `error`. |

The runner catches every exception from the graph, logs it (redacted), and returns `status="error"` with a short
message. Interfaces never see a stack trace unless `--debug` is on.

### 3.9 `render.py`

| Function | Description |
|---|---|
| `to_markdown(brief: MarketBrief) -> str` | Fixed template ([API Design §7](05-API-DESIGN.md#7-output-files)). No LLM. |
| `write_outputs(result, out_dir) -> Path` | Writes `brief.json`, `brief.md`, `run.json`, `postings.json`. |
| `safe_slug(text) -> str` | Lower case, letters, digits and hyphens only, at most 60 characters. Used for folder names. |

## 4. Data models

All models are Pydantic v2 `BaseModel`s. Field limits are enforced by the model, so invalid LLM output fails
validation instead of flowing on.

### 4.1 Request and plan

```python
class HiringRequest(BaseModel):
    role: str  # "Data Analyst"
    location: str  # "Bangalore"
    country: str | None  # Adzuna code, lower case: "in", "us", "gb"
    seniority: Literal["intern", "junior", "mid", "senior", "lead", "any"] = "any"
    work_mode: Literal["onsite", "remote", "hybrid", "any"] = "any"
    currency: str | None  # ISO 4217: "INR", "USD"


class IntakeResult(BaseModel):
    request: HiringRequest
    is_clear: bool
    questions: list[str] = Field(max_length=3)  # 1 to 3 when is_clear is false (model_validator)
    assumptions: list[str] = []


class QA(BaseModel):
    round: int
    question: str
    answer: str  # "" means no preference


class SearchPlan(BaseModel):
    title_variants: list[str] = Field(min_length=1, max_length=5)
    where: str
    country: str
    max_days_old: int = Field(ge=1, le=90)
    target_postings: int = Field(
        ge=MIN_POSTINGS, le=MAX_POSTINGS
    )  # how many the plan aims for; "enough" is MIN_POSTINGS
```

### 4.2 Postings and extraction

```python
class Posting(BaseModel):
    id: str
    title: str
    company: str | None
    location: str | None
    created: datetime | None  # timezone-aware UTC
    description: str  # truncated to DESCRIPTION_CHARS
    salary_min: float | None
    salary_max: float | None
    salary_is_predicted: bool
    contract_time: str | None  # "full_time", "part_time", None
    url: str
    query: str  # the search that found it


class PostingExtraction(BaseModel):
    posting_id: str
    relevant: bool
    skills: list[str] = Field(max_length=15)
    analysed: bool = True  # False when code fills it in for a posting the LLM skipped (§5.8)


class BatchExtraction(BaseModel):
    items: list[PostingExtraction]


class Note(BaseModel):
    kind: Literal["assumption", "broaden", "api_error", "llm_retry", "data", "limit"]
    node: str
    text: str
```

### 4.3 Statistics

```python
class Stat(BaseModel):
    key: str  # "pay.median"
    dimension: Literal["demand", "compensation", "skills", "data"]
    label: str  # "Median annual salary"
    value: Any  # number, list or dict
    display: str  # "9,50,000 INR per year": the only form the LLM may quote
    # (formatting rules: API Design §7.2)
    n: int  # postings behind this number


class MarketStats(BaseModel):
    currency: str
    relevant_postings: int
    stats: dict[str, Stat]
```

Statistic keys produced by `build_stats`:

| Key | Value | `n` |
|---|---|---|
| `demand.relevant_postings` | count of relevant postings | same count |
| `demand.recent_7d_share` | share posted in the last 7 days | relevant postings with a date |
| `demand.recent_30d_share` | share posted in the last 30 days | relevant postings with a date |
| `demand.distinct_employers` | number of different employers | relevant postings with a company |
| `demand.top_employers` | top 5 employers with counts | relevant postings with a company |
| `pay.disclosure_share` | share of relevant postings with a disclosed salary | relevant postings |
| `pay.median` | median annual salary | disclosed salary samples |
| `pay.middle_50` | P25 and P75 | disclosed salary samples |
| `skills.top` | top 10 skills with count and share | relevant postings with extracted skills |
| `titles.top` | top 5 job titles with counts | relevant postings |
| `data.excluded` | off-role, predicted-salary, unusable-salary and unanalysed counts | all postings |

Salary statistics are left out when there are fewer than `MIN_SALARY_SAMPLES` samples. A missing key is shown in the
brief as "not enough data", never as zero.

### 4.4 Brief

```python
class InsightDraft(BaseModel):  # filled by the LLM
    dimension: Literal["demand", "compensation", "skills"]
    finding: str = Field(max_length=300)
    evidence_key: str


class HiringOutlook(BaseModel):
    rating: Literal["Favourable", "Competitive", "Hard to fill"]
    reason: str = Field(max_length=200)


class BriefDraft(BaseModel):  # filled by the LLM
    summary: str = Field(max_length=600)
    insights: list[InsightDraft] = Field(min_length=3, max_length=8)
    job_title: str
    top_skills: list[str] = Field(min_length=3, max_length=8)
    outlook: HiringOutlook


class Insight(InsightDraft):  # filled by code
    evidence_postings: int
    confidence: Literal["High", "Medium", "Low"]
    evidence_posting_ids: list[str] = Field(max_length=5)  # sample postings behind the number, linked in Markdown


class SalaryBand(BaseModel):
    low: int  # P25, rounded
    high: int  # P75, rounded
    currency: str
    period: Literal["annual"] = "annual"
    sample_size: int


class Recommendations(BaseModel):
    job_title: str
    salary_band: SalaryBand | None
    salary_band_note: str | None  # why the band is missing, if it is
    top_skills: list[str]


class RunNotes(BaseModel):
    request_text: str
    questions_and_answers: list[QA]
    search_plan: SearchPlan | None
    fetch_rounds: int
    adzuna_total_matches: int  # Adzuna's own count for the first search, shown separately
    unique_postings_fetched: int  # after de-duplication; what we actually read
    postings_relevant: int
    salary_samples: int
    assumptions: list[str]
    warnings: list[str]
    data_source: str = "Adzuna Jobs API"
    generated_at: datetime


class MarketBrief(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    role: str
    location: str
    summary: str
    insights: list[Insight]
    recommendations: Recommendations
    outlook: HiringOutlook
    run_notes: RunNotes
```

## 5. Algorithms

### 5.1 De-duplication

1. Keep the first posting for each Adzuna `id`.
2. Then build a second key: `(normalised title, normalised company, first part of location)`,
   where "normalised" means lower case, punctuation removed, spaces collapsed. Keep the first posting per key.
   This removes the same job reposted through several job boards.
3. Keep at most `MAX_POSTINGS`, in the order the searches returned them.

### 5.2 Salary normalisation

For each relevant posting:

1. Skip if `salary_is_predicted` is true (counted as "predicted").
2. Skip if both `salary_min` and `salary_max` are missing (counted as "not disclosed").
3. Skip if `contract_time == "part_time"` (counted as "part time"), because part-time pay is not comparable.
4. Take the midpoint of min and max, or whichever one exists.
5. Convert to annual using the currency table below. Record which conversion was used.
6. Skip if the annual value is outside the valid range (counted as "out of range").

| Currency | Hourly if below | Monthly if below | Otherwise | Valid annual range |
|---|---|---|---|---|
| INR | 1,000 → × 2,080 | 1,00,000 → × 12 | annual | 1,00,000 to 5,00,00,000 |
| USD, GBP, EUR, CAD, AUD, SGD, NZD, CHF | 500 → × 2,080 | 20,000 → × 12 | annual | 10,000 to 1,000,000 |
| Any other currency | no conversion | no conversion | annual | no check, a warning note is added |

2,080 is 40 hours × 52 weeks. These thresholds are a heuristic.

### 5.3 Salary statistics

- `median` = `statistics.median(samples)`.
- `p25, p75` = `statistics.quantiles(samples, n=4, method="inclusive")[0]` and `[2]`.
- Only computed if `len(samples) >= MIN_SALARY_SAMPLES`.
- `disclosure_share` = disclosed (non-predicted, has a value) ÷ relevant postings.
- Salary band = P25 and P75 rounded to 3 significant figures (for example 952,400 → 952,000).

### 5.4 Skill normalisation and counting

1. `key` = lower case, trim, collapse spaces, remove surrounding punctuation, and treat `.` and spaces inside a name the same (so `node.js` and `node js` match).
2. Look `key` up in `SKILL_ALIASES` (a dictionary in `stats.py`). Examples:

   | Raw forms | Canonical |
   |---|---|
   | postgres, postgresql, postgre sql | PostgreSQL |
   | ms excel, excel, advanced excel, microsoft excel | Excel |
   | power bi, powerbi, microsoft power bi | Power BI |
   | js, javascript | JavaScript |
   | node, nodejs, node.js | Node.js |
   | k8s, kubernetes | Kubernetes |
   | aws, amazon web services | AWS |
   | gcp, google cloud, google cloud platform | Google Cloud |
   | ml, machine learning | Machine Learning |

3. If not in the alias table, the display name is the most common original spelling seen for that key.
4. For each posting, turn its skills into a **set** of keys, so a posting counts a skill at most once.
5. Count across postings. Share = count ÷ relevant postings with extracted skills.

### 5.5 Demand statistics

- Age of a posting = run date − `created` date, in days. Postings without a date are left out of recency shares.
- `recent_7d_share`, `recent_30d_share` = share with age ≤ 7 and ≤ 30 days.
- Employers: group by normalised company name. Empty names are left out. Report the top 5 and the number of distinct employers.

### 5.6 Confidence tags

| Tag | Rule (`n` = evidence count of the cited statistic) | Reason |
|---|---|---|
| High | `n >= 30` | At 30 or more, one posting changes a share by about 3 points or less, and the median is stable. |
| Medium | `10 <= n < 30` | The direction is reliable. Exact figures are not. Share with a caveat. |
| Low | `n < 10` | One posting changes a share by 10 points or more. Directional only. |

For salary statistics, `n` is the number of disclosed salary samples, not the number of postings.

### 5.7 Brief validation

After the LLM returns a `BriefDraft`, code checks it. Any failure triggers one retry with the error list in the
prompt. If the retry also fails, the failing parts are removed and a warning is added.

| Check | Rule | If it fails after retry |
|---|---|---|
| Evidence key | `evidence_key` exists in `stats`. | Drop the insight. |
| Number check | Every number in `finding` (regex `\d[\d,.]*`, commas removed) appears in the `display` text of the cited statistic. The same check runs on `summary` and `outlook.reason`, against the display text of all statistics. | Insight: drop it. Summary or reason: remove the sentence; if nothing is left, use a template sentence built from statistics. |
| Skills | Every `top_skills` item matches a counted skill (by canonical key). | Drop unknown skills. Fill from the top counted skills. |
| Job title | Non-empty, at most 80 characters. | Use the most common observed title. |
| Minimum insights | At least 3 remain after drops. | Add template insights built from `demand.relevant_postings`, `pay.median` and `skills.top`. |

### 5.8 Batching

`batches = [postings[i:i + BATCH_SIZE] for i in range(0, len(postings), BATCH_SIZE)]`. Each batch becomes one
`Send("analyse_batch", BatchInput(...))`. After the LLM answers, code checks that the returned IDs equal the
batch IDs. Missing IDs trigger one retry for just those postings. If they are still missing, those postings are
kept as relevant (they matched the search) with no skills, and marked "unanalysed". They count towards demand and
pay statistics but not towards skill statistics, and a note gives their number. IDs the model invents are dropped.

### 5.9 HTTP throttle and retry

- Wait so that at least `MIN_SECONDS_BETWEEN_REQUESTS` pass between two requests.
- Timeout: `HTTP_TIMEOUT_SECONDS` per request.
- Retry on timeout, connection error, HTTP 429 and HTTP 5xx: up to `HTTP_MAX_RETRIES` retries,
  waiting 2 s, then 4 s, or the `Retry-After` header if present (capped at 30 s).
- No retry on 400 (bad query, reported to the model) or 401/403 (wrong keys, raised as `ConfigError`).

## 6. Constants

Every limit in the system, in one place.

| Name | Value | Why this value |
|---|---|---|
| `MAX_QUESTIONS` | 3 | One to three keeps the questions targeted. |
| `MAX_CLARIFY_ROUNDS` | 2 | One round for the request, one more for a vague answer. More would annoy the user. |
| `MIN_POSTINGS` | 30 | Matches the "High" confidence threshold. Below this, most statistics are Medium or Low. |
| `MAX_BROADEN_ROUNDS` | 2 | Broaden at most twice, then continue with what we have. |
| `MAX_AGENT_TURNS_PER_ROUND` | 4 | Enough for one search per title variant plus a follow-up. Stops runaway loops. |
| `MAX_TOOL_CALLS_PER_ROUND` | 6 | One per title variant (at most 5) plus one. Extra calls in one message are dropped. |
| `MAX_PARALLEL_BATCHES` | 4 | Parallel `analyse_batch` calls; keeps within OpenRouter rate limits. |
| `MAX_PAGES_PER_CALL` | 2 | 2 pages × 50 results = up to 100 postings per search. |
| `RESULTS_PER_PAGE` | 50 | Adzuna's maximum page size. |
| `MAX_API_REQUESTS_PER_RUN` | 30 | Hard cap on Adzuna requests per run. |
| `MIN_SECONDS_BETWEEN_REQUESTS` | 2.5 | Stays under about 25 requests per minute. |
| `HTTP_TIMEOUT_SECONDS` | 15 | Long enough for a slow page, short enough to fail fast. |
| `HTTP_MAX_RETRIES` | 2 | Three tries in total per request. |
| `MAX_POSTINGS` | 400 | Bounds analysis cost (8 batches). Large enough to test the >200 case. |
| `BATCH_SIZE` | 20 | Shorter calls run in parallel finish sooner; reliable structured output per call. |
| `DESCRIPTION_CHARS` | 600 | Adzuna snippets are about 500 characters. Caps prompt size. |
| `LLM_MAX_RETRIES` | 1 | One retry on malformed output, then the fallback model, then fail the step gracefully. |
| `LLM_TEMPERATURE` | 0 | Repeatable output. |
| `MIN_SALARY_SAMPLES` | 5 | Below 5, a median and quartiles are not meaningful. |
| `MIN_RELEVANT_FOR_OUTLOOK` | 5 | Below 5 matching postings the brief gives no outlook. |
| `HARD_TO_FILL_MIN_POSTINGS`, `HARD_TO_FILL_MIN_RECENT_7D` | 150, 0.4 | Outlook rule: a large volume, mostly posted in the last week, is hard to fill. |
| `COMPETITIVE_MIN_EMPLOYERS`, `COMPETITIVE_MIN_POSTINGS` | 15, 50 | Outlook rule: many employers or postings is competitive; below both, favourable. |
| `TOP_SKILLS` / `TOP_EMPLOYERS` / `TOP_TITLES` | 10 / 5 / 5 | Enough for a one-page brief. |
| `DEFAULT_MAX_DAYS_OLD` | 30 | "Currently open" market. Broadened to 60, then 90. |
| `MAX_REQUEST_CHARS` | 300 | Longer inputs are rejected with a message. |
| `MAX_CONCURRENT_RUNS` | 2 | Web app only. Bounds cost and memory on a small instance. |
| `RUN_TTL_DAYS` | 7 | Web run records and checkpoints are deleted after this, by a MongoDB TTL index. |

**Worst-case cost of one run** (all limits hit): about 30 Adzuna requests and about 50 LLM calls.
A typical clear run uses about 6 Adzuna requests and about 12 LLM calls.

## 7. Error handling

| Exception | Raised by | Caught by | Result |
|---|---|---|---|
| `ConfigError` | `load_settings`, Adzuna 401/403 | CLI before the run, or runner | Message naming the missing or wrong setting. Exit code 2. |
| `JobsApiError` | `AdzunaClient.search` after retries | `search_jobs` | Tool returns an error summary to the model. A `Note` is added. Never raised to the graph. |
| `pydantic.ValidationError` | LLM structured output | the node's retry wrapper | Retry, then fallback model, then the node's safe default (see [Edge Cases](07-EDGE-CASES.md)). |
| Any other exception | anywhere | `runner` | `RunResult(status="error")`, redacted log line. Exit code 1. |

## 8. Idempotency and retries

**Rule:** repeating any action, or retrying any step, gives the same final state as doing it once.

| Action that can repeat | Why it repeats | How we make it safe | Test |
|---|---|---|---|
| Resume with answers | Double-click, page refresh, CLI retry | `resume_run` first reads `graph.get_state(config)`. If the run is not paused at `clarify`, it returns the current result and sends nothing. Each pause carries its round number; an answer for an old round is ignored. | Resume twice: one set of answers in state, one search. |
| Node re-run on resume | LangGraph restarts the paused node from its first line | Code before `interrupt()` in `clarify` only reads state: no LLM call, no request, no write. | `clarify` called twice makes no LLM or HTTP call. |
| Node failure part-way | Exception inside a node | LangGraph saves a node's update only when the node finishes, so a failed node leaves no partial data. Postings are merged by a reducer keyed on posting ID, so the same posting added twice is stored once. | Feed the same postings twice: count unchanged. |
| HTTP retry | Timeout, 429, 5xx | Adzuna search is a read-only `GET`, so a retry cannot change anything. `tenacity` retries with backoff (§5.9). | 429 then 200: one page of postings. |
| Same tool call twice | The model repeats a search | Results are cached per run by the normalised arguments. A repeat returns the cached summary and uses no request budget. | Two identical calls: one HTTP request. |
| LLM retry or fallback | Malformed output, provider error | LLM calls have no side effects; only the validated answer is kept. | Bad output then good output: one extraction per posting. |
| Writing output files | Re-run, crash during write | Each file is written to a temporary file in the same folder, then moved into place with `os.replace`. The folder is named after the run ID, so a re-run overwrites the same files with the same content. | Interrupt a write: the old file is intact. |

**Where retries live.** Retries happen at the call level only: `tenacity` for HTTP, the validation-repair loop and
`with_fallbacks` for the LLM. We do not add LangGraph node-level `RetryPolicy`, because retrying a whole node would
repeat calls that already succeeded.

**Run IDs.** The thread ID is a UUID created by the runner, never taken from user input.

## 9. Logging

- Standard `logging`, one logger per module, level from `LOG_LEVEL` (default `INFO`).
- Every log line that can contain a URL or an exception message goes through `redact()`.
- `httpx` and `httpcore` loggers are set to `WARNING`, because at `INFO` they print full request URLs, which include the key.
- Node entry and exit are logged at `DEBUG` with the thread ID and timing.

## 10. Configuration

`.env` (never committed). `.env.example` is committed with the same names and empty values.

| Variable | Required | Example | Purpose |
|---|---|---|---|
| `ADZUNA_APP_ID` | yes | `abcd1234` | Adzuna application ID. |
| `ADZUNA_APP_KEY` | yes | `0123...` | Adzuna application key. |
| `OPENROUTER_API_KEY` | yes | `sk-or-...` | One key for both models. Set a credit limit on it in the OpenRouter dashboard. |
| `LLM_MODEL` | no | `openai/gpt-4o-mini` | Main model (default shown). |
| `FALLBACK_MODEL` | no | `google/gemini-3.5-flash` | Used when the main model fails after one repair attempt.. |
| `MONGODB_URI` | web app only | `mongodb+srv://scout_app:…@…/scout` | Checkpoints and run records. When empty, the CLI uses `MemorySaver`. |
| `LOG_LEVEL` | no | `INFO` | Logging level. |

Settings are loaded with `pydantic-settings`, so a missing or malformed value fails at start-up with the variable's name.

## 11. Test plan

| Test file | Covers | Network? |
|---|---|---|
| `test_stats.py` | Dedupe by ID and by key; salary midpoint; hourly, monthly and annual conversion; predicted, part-time and out-of-range exclusion; median and quartiles on a known list; fewer than 5 samples gives no salary stat; `Postgres` and `PostgreSQL` in one posting count once; confidence at 9, 10, 29 and 30. | No |
| `test_adzuna.py` | Parsing a saved response; missing fields; 429 then 200 (retry works); 401 (raises `ConfigError`); timeout after retries (tool returns an error summary); request budget stops at the cap; `redact()` masks keys. Uses `httpx.MockTransport`. | No |
| `test_routing.py` | Every row of every routing table in the [State Machine](03-STATE-MACHINE.md#5-transitions). | No |
| `test_graph.py` | With a fake LLM and fake tool: clear request never pauses; ambiguous request pauses and resumes on the same thread; vague answers stop after 2 rounds; 3 postings lead to exactly 2 broadens then analysis; 0 postings lead to a no-data brief; 120 postings give 3 batches and 120 extractions; invariants INV-1 to INV-9 hold at the end. | No |
| `test_brief.py` | Unknown evidence key is dropped; invented number is caught; unknown skill is replaced; Markdown renders every section; JSON round-trips. | No |
| `test_runner.py` | Input length limits; resume on an unknown thread; unexpected exception becomes `status="error"` with keys masked. | No |
| `test_cli.py` | Pre-supplied `--answer` values; no terminal means no waiting; exit codes 0, 1, 2. | No |
| `test_config.py` | Missing Adzuna or LLM settings raise `ConfigError` naming each missing variable. | No |
| `test_render.py` | Safe slug; existing output folder; write failure prints the brief to the screen. | No |
| `test_web.py` | FastAPI `TestClient` with `MemorySaver` and `mongomock`: start, poll, answer, done; second answer for the same round gets 409; bad UUID gets 422; oversized body rejected; third concurrent run gets 429; `running` record after restart becomes `error`; CSP header present. | No |
| Live smoke run | `python -m scout "Data Analyst, Bangalore"` and `"Engineer, Texas"`. Results saved to `samples/`. | Yes |

Run with `pytest -q`. All non-network tests must pass before every commit.

## 12. Dependencies

| Package | Why |
|---|---|
| `langgraph` | StateGraph, `interrupt`, `Command`, `Send`, `MemorySaver`, `ToolNode`. |
| `langchain-core` | `@tool`, messages, structured output interface. |
| `langchain-openai` | `ChatOpenAI` pointed at OpenRouter's OpenAI-compatible endpoint; works for both GPT and Gemini there. |
| `langgraph-checkpoint-mongodb` | `MongoDBSaver`, so web runs survive a restart. Brings `pymongo`, also used for the `runs` collection. |
| `pydantic` (v2), `pydantic-settings` | Data models, validation, settings from `.env`. |
| `httpx` | HTTP client with timeouts. |
| `tenacity` | HTTP retry with backoff and `Retry-After`, instead of a hand-written loop. |
| `fastapi`, `uvicorn` | Backend for the HTML/CSS/JS page. The page itself has no dependencies. |
| `pytest`, `pytest-cov`, `respx`, `mongomock`, `ruff` (dev) | Tests, coverage, HTTP mocking for `httpx`, lint and format. |

Every package above replaces code we would otherwise write and test, and each one can be explained in one sentence.

Exact versions are pinned in `pyproject.toml`.
