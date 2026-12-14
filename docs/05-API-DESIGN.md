# API Design


## 1. Purpose

This document defines every interface of the agent: the external jobs API we call, the tool the model calls,
the Python functions other code calls, the command line, and the files the agent writes. For each one it states
the inputs, the outputs, and what happens on error.

## 2. Interfaces at a glance

| # | Interface | Direction | Used by |
|---|---|---|---|
| 1 | Adzuna Search API | Agent → Adzuna | `AdzunaClient` |
| 2 | `search_jobs` tool | LLM → Agent | `fetch_agent` node through `ToolNode` |
| 3 | Python runner API | Interface → Agent | CLI, web app, tests |
| 4 | Command line (CLI) | User → Agent | CSM, reviewers |
| 5 | Output files | Agent → disk | CSM, reviewers, `samples/` |

## 3. Adzuna Search API (external)

### 3.1 Request

```text
GET https://api.adzuna.com/v1/api/jobs/{country}/search/{page}
```

| Parameter | In | Required | Our value | Notes |
|---|---|---|---|---|
| `country` | path | yes | from `SearchPlan.country`, for example `in`, `us`, `gb` | Must be a supported Adzuna country. |
| `page` | path | yes | `1` to `MAX_PAGES_PER_CALL` | Pages start at 1. |
| `app_id` | query | yes | `ADZUNA_APP_ID` | Secret. Masked in logs. |
| `app_key` | query | yes | `ADZUNA_APP_KEY` | Secret. Masked in logs. |
| `results_per_page` | query | no | `50` | Maximum page size. |
| `what` | query | no | a job title, for example `data analyst` | Keywords searched in title and description. |
| `where` | query | no | a place, for example `Bangalore` | Omitted for country-wide searches. |
| `max_days_old` | query | no | `30`, then `60`, then `90` | Only postings newer than this. |
| `content-type` | query | no | `application/json` | Asks for a JSON response. |

### 3.2 Response fields we use

| Adzuna field | Type | Our field (`Posting`) | Handling |
|---|---|---|---|
| `count` | int | (tool summary) | Total matches. Shown to the model. |
| `results[].id` | string | `id` | Required. Results without it are skipped. |
| `results[].title` | string | `title` | Required. HTML tags removed. |
| `results[].company.display_name` | string | `company` | Optional. |
| `results[].location.display_name` | string | `location` | Optional. |
| `results[].created` | ISO 8601 string | `created` | Parsed to `datetime`. Unparseable becomes `None`. |
| `results[].description` | string | `description` | HTML removed. Cut to `DESCRIPTION_CHARS`. |
| `results[].salary_min` / `salary_max` | number | `salary_min` / `salary_max` | Optional. |
| `results[].salary_is_predicted` | `"0"` or `"1"` | `salary_is_predicted` | `"1"` means Adzuna's estimate. Excluded from salary statistics. |
| `results[].contract_time` | string | `contract_time` | `full_time`, `part_time`, or missing. |
| `results[].redirect_url` | string | `url` | Kept so every posting can be opened and checked. |

Synthetic example (not real data):

```json
{
  "count": 1234,
  "results": [{
    "id": "4567890123",
    "title": "Data Analyst",
    "company": {"display_name": "Example Corp"},
    "location": {"display_name": "Bangalore, Karnataka"},
    "created": "2026-12-01T10:15:00Z",
    "description": "We are looking for a data analyst with strong SQL and Python ...",
    "salary_min": 600000,
    "salary_max": 900000,
    "salary_is_predicted": "0",
    "contract_time": "full_time",
    "redirect_url": "https://www.adzuna.in/details/4567890123"
  }]
}
```

### 3.3 Errors and limits

| Response | Meaning | Our behaviour |
|---|---|---|
| 200 | Success | Parse results. |
| 400 | Bad parameters | No retry. The tool tells the model the search was invalid. |
| 401 / 403 | Wrong or missing keys | No retry. `ConfigError`: "Check ADZUNA_APP_ID and ADZUNA_APP_KEY in .env." |
| 429 | Too many requests | Retry with backoff, honouring `Retry-After`. |
| 5xx, timeout, connection error | Server or network problem | Retry with backoff, then report to the model. |

The free plan has per-minute and per-day call limits. We stay under them with a throttle and a per-run request cap
([LLD §5.9](04-LLD.md#59-http-throttle-and-retry)). Adzuna data is credited in every brief ("Jobs data by Adzuna").

## 4. `search_jobs` tool (LLM-facing)

### 4.1 What the model sees

```python
@tool(response_format="content_and_artifact")
def search_jobs(
    what: str,
    where: str = "",
    country: str = "in",
    max_days_old: int = 30,
) -> tuple[str, list[Posting]]:
    """Search live job postings on Adzuna.

    Args:
        what: One job title to search for, for example "data analyst". Use one title per call.
        where: City or region, for example "Bangalore" or "Texas". Leave empty for the whole country.
        country: Two-letter Adzuna country code, for example "in", "us", "gb".
        max_days_old: Only return postings newer than this many days (1 to 90).
    """
```

The docstring and argument descriptions are what the model reads. They are written as instructions to the model.

### 4.2 What the tool returns

| Part | Goes to | Contents |
|---|---|---|
| `content` (string) | The model | A short summary, shown below. |
| `artifact` (`list[Posting]`) | State, through `collect` | Every parsed posting. The model never sees these. |

Content on success:

```text
Found 312 matching postings in total; fetched 100.
Query: what="data analyst", where="Bangalore", country=in, max_days_old=30.
Sample titles: Data Analyst; Senior Data Analyst; Business Data Analyst; Data Analyst - SQL; Junior Data Analyst.
```

Content on failure (no exception is raised):

```text
Search failed after 3 attempts: the jobs service timed out. 0 postings fetched.
You may try a different query, or finish if you already have results.
```

Content when the per-run request budget is used up:

```text
Search budget used up. Stop searching and finish.
```

### 4.3 Argument checks

| Check | Action |
|---|---|
| `what` empty or longer than 100 characters | Return an error summary. No request. |
| `country` not supported | Return an error summary listing supported codes. No request. |
| `max_days_old` outside 1 to 90 | Clamp to the range. |
| Same arguments already searched in this run | Return the cached result. No new request. |

## 5. Python runner API

```python
from scout.runner import start_run, resume_run

result = start_run("Engineer, Texas")
while result.status == "needs_input":
    answers = [input(q + "\n> ") for q in result.questions]
    result = resume_run(result.thread_id, answers)

if result.status == "done":
    print(result.brief.summary)
else:
    print(result.error)
```

| Function | Input | Output |
|---|---|---|
| `start_run(request_text: str, *, thread_id: str \| None = None)` | The hiring request, 3 to `MAX_REQUEST_CHARS` characters. | `RunResult` |
| `resume_run(thread_id: str, answers: list[str] \| str)` | The thread to resume and the answers, in question order. | `RunResult` |

```python
@dataclass
class RunResult:
    status: Literal["needs_input", "done", "error"]
    thread_id: str
    questions: list[str]  # filled when status == "needs_input"
    brief: MarketBrief | None  # filled when status == "done"
    state: dict | None  # final state, used to write run.json and postings.json
    error: str | None  # short, user-facing message when status == "error"
```

`resume_run` on an unknown or finished thread returns `status="error"` with
"No paused run found for this thread." It never starts a new run by mistake.

## 6. Command line (CLI)

### 6.1 Usage

```text
python -m scout "<hiring request>" [options]

Options:
  --out DIR          Folder for output files. Default: runs/<request-slug>-<YYYYMMDD-HHMMSS>/
  --answer TEXT      Pre-supply an answer to a clarifying question. Repeat for several answers,
                     in order. Any question without a pre-supplied answer is asked interactively.
  --debug            Show full error details (still with keys masked).
  -h, --help         Show help.
```

### 6.2 Examples

```text
python -m scout "Data Analyst, Bangalore" --out samples/data-analyst-bangalore
python -m scout "Engineer, Texas" --out samples/engineer-texas
python -m scout "Engineer, Texas" --answer "Software engineer" --answer "Austin"
```

### 6.3 Exit codes

| Code | Meaning |
|---|---|
| 0 | Brief written (it may still contain warnings, for example low data). |
| 1 | The run failed. A short reason is printed. |
| 2 | Configuration problem, for example a missing key. Nothing was run. |
| 130 | The user pressed Ctrl+C. |

### 6.4 What the user sees in each state

| State | What the CLI shows |
|---|---|
| **Working** | One line per stage, updated in place, with a counter where a stage has parts: `Fetching postings ... search 2 of 3`, `Analysing ... batch 3 of 5`. |
| **Needs input** | `The request needs N answers before searching:` then numbered questions, each with example options, and a `>` prompt. The first prompt adds: `(press Enter for no preference)`. |
| **Success** | A one-line headline, then the output folder and file names. Headline example: `Outlook: Competitive · Salary band: 6,00,000 to 11,00,000 INR · Top skills: SQL, Python, Excel`. |
| **Success with warnings** | The success lines, plus `Finished with 2 warnings. See "How this brief was made" in brief.md.` |
| **No data** | `No market data: <cause>. A brief explaining this was saved to <folder>.` Exit code 0. |
| **Error** | One line with the problem and the fix, for example `Adzuna rejected the API key. Check ADZUNA_APP_ID and ADZUNA_APP_KEY in .env.` Exit code 1 or 2. |

Output is plain text. Colour, if used, is only an extra; every state is also clear from its words. The CLI
does not use colour when the `NO_COLOR` environment variable is set or the output is not a terminal.

### 6.5 Non-interactive use

If standard input is not a terminal and an answer is needed but not pre-supplied, the CLI uses an empty answer
("no preference") and the run continues with assumptions. It never hangs waiting for input.

## 7. Output files

All files are UTF-8. JSON is pretty-printed with 2-space indentation.

| File | Schema | Notes |
|---|---|---|
| `brief.json` | `MarketBrief` ([LLD §4.4](04-LLD.md#44-brief)), which includes `"schema_version": "1.0"` | The main output. |
| `brief.md` | Template below | For people. |
| `run.json` | `{schema_version, thread_id, request_text, qa, plan, fetch_attempts, notes, timings_ms}` | How the result was produced. |
| `postings.json` | List of `Posting` plus `relevant` and `skills` from extraction | Evidence. Every statistic can be recomputed from this file. |

### 7.1 `brief.json` example

Illustrative only. The values are not real market data.

```json
{
  "schema_version": "1.0",
  "role": "Data Analyst",
  "location": "Bangalore, India",
  "summary": "Demand for data analysts in Bangalore is high, with 221 relevant postings from 96 employers in the last 30 days. ...",
  "insights": [
    {
      "dimension": "skills",
      "finding": "SQL is the most requested skill, named in 64% of postings.",
      "evidence_key": "skills.top",
      "evidence_postings": 221,
      "confidence": "High"
    }
  ],
  "recommendations": {
    "job_title": "Data Analyst",
    "salary_band": {"low": 600000, "high": 1100000, "currency": "INR", "period": "annual", "sample_size": 41},
    "salary_band_note": null,
    "top_skills": ["SQL", "Python", "Excel", "Power BI", "Tableau"]
  },
  "outlook": {"rating": "Competitive", "reason": "96 employers posted this role in 30 days, so candidates have many options."},
  "run_notes": {
    "request_text": "Data Analyst, Bangalore",
    "questions_and_answers": [],
    "fetch_rounds": 1,
    "adzuna_total_matches": 1184,
    "unique_postings_fetched": 240,
    "postings_relevant": 221,
    "salary_samples": 41,
    "assumptions": ["Currency set to INR from the country."],
    "warnings": ["Skill counts come from short description snippets and are a lower bound."],
    "data_source": "Adzuna Jobs API",
    "generated_at": "2026-12-12T10:30:00Z"
  }
}
```

### 7.2 `brief.md` template

The client asks three questions: how hard is this hire, what should we pay, which skills should the advert lead
with. The brief answers all three in the first block, so a reader who stops after ten seconds still has the answer.
The order below is fixed:

1. **At a glance:** the three answers and the job title.
2. **Summary:** the market in 2 to 3 sentences.
3. **Key findings:** the evidence, each with its confidence.
4. **How this brief was made:** request, questions, search, data limits. For anyone who wants to check the work.

```markdown
# Talent Market Brief: {role}, {location}
{date} · Based on {postings_relevant} job postings from the last {max_days_old} days · Jobs data by Adzuna

> **Limited data.** {one sentence, for example "Only 18 matching postings were found, so treat these figures as directional."}

## At a glance
| | |
|---|---|
| **Hiring outlook** | **{rating}**. {reason} |
| **Salary band** | {low} to {high} {currency} per year (middle 50% of {sample_size} published salaries) |
| **Lead skills** | {skill 1}, {skill 2}, {skill 3}, {skill 4}, {skill 5} |
| **Job title to advertise** | {job_title} |

## Summary
{summary}

## Key findings
| Finding | Confidence | Based on |
|---|---|---|
| {finding} | {High / Medium / Low} | {evidence_postings} postings |

## How this brief was made
- **Request:** "{request_text}"
- **Questions asked:** {each question and its answer, or "None. The request was clear."}
- **Search:** {title variants} in {where}, postings from the last {max_days_old} days, {fetch_rounds} search round(s). {broadening steps, if any}
- **Postings:** Adzuna lists {adzuna_total_matches} matches; we read {unique_postings_fetched} unique postings, {relevant} matched the role, {salary_samples} published a salary.
- **Assumptions:** {list, or "None."}
- **Limits of this data:** Salary figures use only salaries published by employers; the job site's own estimates are left out. Skill counts come from short job-ad extracts, so real figures may be higher. The hiring outlook reflects employer demand only, not the number of available candidates.

<sub>Confidence: High = based on 30 or more postings. Medium = 10 to 29. Low = fewer than 10, directional only.</sub>
```

**Formatting rules**

| Rule | Detail |
|---|---|
| Limited-data banner | Shown only when there is a warning that changes how far the figures can be trusted: fewer than `MIN_POSTINGS` relevant postings, a safe default used for the brief text, or searches that failed. One sentence. |
| Missing salary band | The row reads: "Not enough published salaries to give a band ({n} of {relevant} postings publish pay)." |
| Money | Currency code after the number ("12,00,000 INR"). INR uses Indian digit grouping (12,00,000); other currencies use international grouping (120,000). |
| Percentages | Whole numbers ("64%"). |
| Confidence | Always written as a word, never shown by colour alone, so it survives printing, email and screen readers. |
| Tables | At most 3 columns, so they stay readable in email and on narrow screens. |
| Text from the LLM | Escaped before rendering, so no raw HTML or links can be injected into the brief. |

### 7.3 No-data brief

Used when no search could run, or when no postings were found. It never shows empty tables or zero values.

```markdown
# Talent Market Brief: {role}, {location}
{date} · Jobs data by Adzuna

## No market data available
{one cause sentence, chosen by code:}
- "No job postings matched this role and location in the last 90 days."
- "The jobs service was unavailable, so no market data could be collected. Please try again later."
- "We could not identify a role and location to search."
- "This country is not covered by the jobs data source. Covered countries: {list}."

**What you can try**
- Search a wider area, for example {country name} instead of {city}.
- Use a more common job title, for example "{most common variant}".

## How this brief was made
{same section as the full brief}
```

## 8. Web app

A single page written in plain HTML, CSS and JavaScript (no framework, no build step), served by a small FastAPI
backend. The backend calls the same `start_run` and `resume_run` functions as the CLI.

### 8.1 Files

| File | Job |
|---|---|
| `src/scout/web.py` | FastAPI app: the JSON endpoints below, plus static files. About 100 lines. |
| `web/index.html` | One page with three views: request form, questions form, brief. |
| `web/app.js` | Calls the endpoints, polls while a run is working, shows the right view. About 150 lines. |
| `web/styles.css` | Layout and the confidence and outlook colours. |

### 8.2 Endpoints

| Method and path | Body | Response | Notes |
|---|---|---|---|
| `POST /api/runs` | `{"request": "Engineer, Texas"}` | `202 {"run_id": "<uuid>", "status": "running"}` | Starts the run in the background. The server creates the UUID. |
| `GET /api/runs/{run_id}` | | `200 RunView` (below) | The page polls this every 2 seconds while `status` is `running`. |
| `POST /api/runs/{run_id}/answers` | `{"round": 1, "answers": ["Software", "Whole state"]}` | `202 {"status": "running"}` | Accepted only if the run is waiting on that round; otherwise `409` with the current `RunView`. |
| `GET /api/runs/{run_id}/brief.md` | | Markdown file download | `404` until the run is done. |
| `GET /api/runs/{run_id}/brief.json` | | JSON file download | `404` until the run is done. |
| `GET /healthz` | | `200 {"ok": true}` | For the deploy smoke check; no database or LLM call. |

```json
// RunView
{
  "run_id": "6f1c…",
  "status": "running | needs_input | done | error",
  "round": 1,
  "questions": ["Which kind of engineer: software, civil or mechanical?"],
  "brief": { "...": "MarketBrief, only when done" },
  "error": "Only when status is error: a short message with a next step."
}
```

### 8.3 How a run is tracked

- Each run has one record in the MongoDB collection `runs`: `_id` (the run ID), `status`, `round`, `questions`,
  `brief`, `error`, `created_at`, `updated_at`. LangGraph's own state lives in the checkpoint collections of the
  same database (`MongoDBSaver`).
- **Double-submit safety.** The answers endpoint moves the record from waiting to working in one atomic step:
  `find_one_and_update({"_id": id, "status": "needs_input", "round": r}, {"$set": {"status": "running"}})`.
  A second click finds no matching record and gets `409`, so the graph is resumed once only.
- **Limits.** At most `MAX_CONCURRENT_RUNS` (2) runs work at a time; a third start gets `429` with
  *"Two runs are already working. Try again in a minute."* Bodies over 2 KB are rejected.
- **Restart.** After a server restart, a record left at `running` is marked `error` with
  *"The server restarted during this run. Please start it again."* A run waiting for answers resumes normally,
  because its checkpoint is in MongoDB.
- **Retention.** A TTL index removes run records and checkpoints after 7 days.

### 8.4 Security

- The page writes server data with `textContent` and `createElement` only, never `innerHTML`. The brief is built
  from `brief.json` fields, so no Markdown or HTML parser is needed in the browser.
- Responses carry `Content-Security-Policy: default-src 'self'`, so no inline or third-party script can run.
- `run_id` is typed as `UUID` in FastAPI. Bodies are Pydantic models with the same length limits as the CLI, so no
  raw user value reaches a MongoDB query.
- Caddy puts the whole site behind a password and HTTPS ([Deployment](08-DEPLOYMENT.md)).
- Error responses never include stack traces, keys or URLs.

### 8.5 What the user sees

| State | View |
|---|---|
| Start | One text box ("Role and location, e.g. Data Analyst, Bangalore") and a **Scout the market** button. |
| Working | The button is disabled; a status line shows the current step ("Searching postings…", "Analysing 2 of 4 batches…"). |
| Needs input | The questions, each with its own text box, and **Continue**. The button is disabled after one click. |
| Done | Outlook and salary band at the top, then the summary, findings with confidence tags and posting links, recommendations, and run notes; buttons to download Markdown and JSON. |
| Error | The message and a **Start again** button. |

The page works with a keyboard alone, uses labels on every input, and keeps colour contrast at WCAG AA. Confidence
and outlook are shown as words, not only as colours.
