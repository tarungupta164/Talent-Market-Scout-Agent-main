# Talent Market Scout Agent - https://16-176-87-111.sslip.io

Give it a hiring request such as "Data Analyst, Bangalore". If the request is unclear it asks you 1 to 3 questions,
then it pulls live job postings from Adzuna, reads them, and writes a short market brief:

- **Summary**: 2 to 3 sentences on the market for the role and place.
- **Insights**: each finding has a High, Medium or Low confidence tag and the number of postings behind it.
- **Recommendations**: a job title to advertise, a salary band and the skills to lead the job description with.
- **Hiring outlook**: Favourable, Competitive or Hard to fill, with a one-line reason.
- **Run notes**: the questions asked and the answers given, how many postings were read and used, and every
  assumption.

The brief is saved as JSON and Markdown. The model writes the wording; every number is computed by code from the
postings, and a sentence whose numbers do not match the data is removed.

A one-page summary of the design is in [WRITEUP.md](WRITEUP.md).

![Home page](docs/screenshots/01-home.jpg)

## Live demo

**https://16-176-87-111.sslip.io**

The page asks for a username and password. They are shared with the submission, not here, because every brief
calls paid APIs. A brief takes 2 to 3 minutes. Try "Engineer, Texas" to see the follow-up questions, or tick
"Let me review the search plan" to approve the plan before it runs.

## Contents

- [Live demo](#live-demo)
- [Quick start](#quick-start)
- [Walkthrough](#walkthrough): each flow below was run in a browser against live Adzuna data
- [How it works](#how-it-works)
- [Features](#features)
- [Edge cases](#edge-cases)
- [Output files and samples](#output-files-and-samples)
- [Tests](#tests)
- [Known limitations](#known-limitations)
- [Deploy](#deploy)

## Quick start

You need Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Spraveen8-chary/Talent-Market-Scout-Agent.git
cd Talent-Market-Scout-Agent
uv sync
cp .env.example .env     # then fill in the keys below
```

| Key | Where to get it |
|---|---|
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Free at https://developer.adzuna.com/ |
| `OPENROUTER_API_KEY` | https://openrouter.ai/ (default model `openai/gpt-4o-mini`) |
| `GEMINI_API_KEY` | https://aistudio.google.com/ (used for any `gemini-*` model, and as the default fallback) |

`LLM_MODEL` picks the main model and `FALLBACK_MODEL` the one used when the main model fails. Keys live only in
`.env`, which git ignores.

**Web page**

```bash
uv run uvicorn scout.server:make_app --factory --port 8000
```

Open http://localhost:8000. Set `MONGODB_URI` in `.env` to keep paused runs across server restarts.

**Command line**

```bash
uv run python -m scout "Data Analyst, Bangalore"
uv run python -m scout "Engineer, Texas" --answer "Software engineer" --answer "Austin"
uv run python -m scout "Data Analyst, Pune" --review-plan
```

Without `--answer`, the questions are asked in the terminal. `--review-plan` shows the search plan and waits for you
to approve or change it. Files go to `runs/<request>/` (change with `--out`).

## Walkthrough

### 1. A clear request goes straight through

"Data Analyst, Bangalore" is clear, so there is no pause. The page shows which step the agent is on while it works.

![Progress steps](docs/screenshots/02-progress.jpg)

The brief opens with the hiring outlook and the headline numbers.

![Outlook and headline numbers](docs/screenshots/03-clear-outlook.jpg)

Recommendations and the charts behind them. Salaries are in INR per year; the band is the middle half of postings
that list pay.

![Recommendations and charts](docs/screenshots/04-clear-recommendations.jpg)

Each brief ends with cards for the postings behind the findings, each linking to the original ad, and the run notes.

![Posting cards and run notes](docs/screenshots/05-clear-cards-notes.jpg)

### 2. An ambiguous request pauses and asks

"Engineer, Texas" could mean software, civil or mechanical, and Texas could mean the whole state or one city. The
graph pauses with `interrupt()` and the page shows the questions.

![Clarifying questions](docs/screenshots/06-ambiguous-questions.jpg)

![Answers entered](docs/screenshots/07-ambiguous-answers.jpg)

**Continue** resumes the same thread with `Command(resume={"answers": [...]})`. The agent read 347 postings (more
than 200, so they were analysed in parallel batches of 20) and kept 287 that matched the role.

![Brief for Software Engineer, Austin](docs/screenshots/08-ambiguous-brief.jpg)

![Summary and findings with confidence tags](docs/screenshots/09-ambiguous-findings.jpg)

The run notes record both questions and both answers.

![Run notes with questions and answers](docs/screenshots/10-ambiguous-notes.jpg)

### 3. A vague answer gets one more question

"Accountant, Richmond" exists in the US, the UK, Canada and Australia. The agent asks which one.

![Which Richmond?](docs/screenshots/11-vague-question.jpg)

The answer "not sure" is still vague, so the agent asks a narrower follow-up. After two rounds it stops asking and
continues with its best reading, which it records as an assumption.

![Follow-up question](docs/screenshots/12-vague-followup.jpg)

### 4. Optional: approve or change the search plan

With **Let me review the search plan before it runs** ticked (or `--review-plan`), the graph pauses a second time,
before any posting is fetched.

![Search plan](docs/screenshots/13-plan-review.jpg)

Type a change and the agent writes a new plan and asks again (up to twice). Leave the field empty to run the plan.

![Asking for a change](docs/screenshots/14-plan-change.jpg)

![Revised plan](docs/screenshots/15-plan-revised.jpg)

The resulting brief had only 29 relevant postings, so the outlook carries a "directional" note (shown below 30).

![Limited data brief](docs/screenshots/16-limited-data.jpg)

### 5. Long-term memory

A LangGraph `Store` keeps the country and currency from your last run, keyed by a random id your browser creates.
Here the Richmond answers gave no country, so the agent used the one saved from an earlier US run and says so in
the run notes.

![Saved country in the run notes](docs/screenshots/17-memory-note.jpg)

### 6. A niche role with almost no postings

"Perfumer, Kochi, India" returns postings for other jobs. The agent widened the search twice (the limit), then
continued with what it had. No posting matched the role, so it says there is no market data instead of inventing an
outlook from zero evidence.

![No market data](docs/screenshots/18-niche-no-data.jpg)

### 7. Jobs API errors

A wrong Adzuna key stops the run with a plain message and exit code 2. The key never appears in the logs.

```text
$ ADZUNA_APP_KEY=wrong-key uv run python -m scout "Data Analyst, Bangalore"
The Adzuna keys were rejected. Check ADZUNA_APP_ID and ADZUNA_APP_KEY.
```

Rate limits (HTTP 429) are retried with backoff, timeouts are reported back to the model as text, and malformed
responses are treated as errors rather than crashes. These paths are covered by `tests/test_adzuna.py`.

## How it works

One LangGraph `StateGraph` over a typed state (`ScoutState` in [src/scout/models.py](src/scout/models.py)), saved by
a checkpointer (`MemorySaver` for the command line, MongoDB for the web app when `MONGODB_URI` is set).

```mermaid
flowchart TD
    A[intake] -->|clear| P[plan]
    A -->|unclear, max 2 rounds| C[clarify: interrupt]
    C -->|resume with answers| A
    A -->|no usable role or place| W
    P --> R[approve_plan: optional interrupt]
    R -->|change asked| P
    R --> F[fetch_agent: model + search_jobs tool]
    F <--> T[tools]
    F --> L[collect + dedupe]
    T --> L
    L -->|fewer than 30, max 2 times| B[broaden]
    B --> F
    L -->|enough, or retries used up| S[analyse_batch x N via Send]
    S --> G[aggregate: code only]
    G -->|fewer than 30 match the role, max 2 times| B
    G --> W[write_brief: Pydantic output + number check]
```

| Node | What it does |
|---|---|
| `intake` | Turns the request into a `HiringRequest` (role, location, country, seniority, work mode, currency) and decides whether it is clear. Fills a missing country from the `Store`. |
| `clarify` | Pauses with `interrupt({"questions": [...]})`; the answers are added to state on resume. |
| `plan` | Writes a `SearchPlan`: title variants, place, days back, target number of postings. |
| `approve_plan` | Optional pause showing the plan; feedback sends the graph back to `plan`. |
| `fetch_agent` / `tools` | The model is bound to the `search_jobs` `@tool` (Adzuna) and decides which searches to run. |
| `collect` | Merges and removes duplicate postings (same Adzuna id, or same title, employer and city, ignoring suffixes such as Inc or Ltd). |
| `broaden` | Widens titles, place and date range when too few postings are fetched or too few match the role; at most twice. |
| `analyse_batch` | One per batch of 20 postings, run in parallel with `Send`. Marks relevance and lists skills named in the text. |
| `aggregate` | Plain Python: counts, recency, top employers, salary median and middle 50%, skills counted once per posting. |
| `write_brief` | Code rates the outlook with a fixed rule; the model drafts the wording as a `BriefDraft`; code checks every number, retries once, then builds the `MarketBrief`. |

More detail: [docs/](docs/README.md).

## Features

**Core**

| What | Where in the code |
|---|---|
| Typed graph state, explained field by field | `ScoutState` in [models.py](src/scout/models.py) |
| Clarifying pause with `interrupt()`, resumed with `Command(resume=...)` | `clarify` in [nodes.py](src/scout/nodes.py), [runner.py](src/scout/runner.py) |
| Checkpointer, so a paused run resumes on the same thread | `MemorySaver` in [graph.py](src/scout/graph.py), `MongoDBSaver` in [server.py](src/scout/server.py) |
| Conditional edges: clarify or skip, enough postings or fetch again | `route_after_intake`, `route_after_collect`, `route_after_aggregate` in [nodes.py](src/scout/nodes.py) |
| Jobs API as a LangChain `@tool` bound to the model | `search_jobs` in [adzuna.py](src/scout/adzuna.py), `bind_tools` in [llm.py](src/scout/llm.py) |
| Brief built from Pydantic models, not parsed from free text | `BriefDraft`, `MarketBrief` in [models.py](src/scout/models.py) |

**Extras**

| What | Where in the code |
|---|---|
| Web page that handles both pauses | [web/](web/), [web.py](src/scout/web.py) |
| Second pause to approve or edit the search plan | `approve_plan` in [nodes.py](src/scout/nodes.py) |
| Parallel batch analysis with `Send` | `route_after_collect` in [nodes.py](src/scout/nodes.py) |
| Repair retry and a fallback model when the output is malformed | [llm.py](src/scout/llm.py) |
| Long-term memory: a LangGraph `Store` remembers country and currency | `_remember` in [nodes.py](src/scout/nodes.py) |
| Docker and AWS deployment files | [Dockerfile](Dockerfile), [compose.yaml](compose.yaml), [Caddyfile](Caddyfile) |

**Safeguards**

- **Numbers come from code.** The model only writes words. Each number it writes is checked against the computed
  statistics, and a sentence with a wrong number is dropped.
- **Only matching postings count.** Each posting is marked as matching the role or not, and only matching ones go
  into the statistics. If fewer than 30 match, the search is widened.
- **Duplicates are removed** by Adzuna id, then by title, employer and city. "Acme Corp" and "Acme, Inc." count as
  one employer.
- **Salaries are made comparable.** Hourly and monthly pay is converted to yearly in one currency. Adzuna's own
  salary estimates are left out, because employers did not publish them.
- **The tool always gets called.** If the model makes no search, the agent runs the plan's searches itself.
- **API use is capped.** Calls are paced for the free plan, repeated searches are cached, and each run has a
  request budget.
- **Secrets and personal data stay out.** API keys are masked in logs and errors. Emails and phone numbers in
  postings are removed before the model sees them.
- **Posting text is data, not instructions.** It is wrapped in tags, and the output must fit a fixed schema.
- **Safe to retry.** Answering the same question twice gets a 409, not a second run. Inputs have length limits, and
  the page uses a strict Content Security Policy.

**Confidence tags** depend on how many postings are behind a finding: **High** at 30 or more, **Medium** at 10 to
29, **Low** below 10. Thirty is roughly where a share or a median stops moving much when a few postings change.

**Hiring outlook** is set by a fixed rule, so the same numbers always give the same answer:

| Rating | Rule |
|---|---|
| Hard to fill | 150 or more matching postings, and at least 40% posted in the last 7 days |
| Competitive | 15 or more employers, or 50 or more matching postings |
| Favourable | Anything else |

The model then writes a one-line reason for that rating. Below 5 matching postings there is no rating at all.

## Edge cases

| Case | What happens | Shown in |
|---|---|---|
| More than 200 postings | Analysed in batches of 20, four at a time, then merged. | Walkthrough 2 |
| Niche role or small place | Search widened at most twice, then the brief says the data is limited, or that there is none. | Walkthrough 4 and 6 |
| Vague request | 1 to 3 questions, then resume. | Walkthrough 2 and 3 |
| Vague or empty answer | One more round, then continue with stated assumptions. | Walkthrough 3 |
| Hourly, monthly or missing salary | Converted to one currency per year; Adzuna's estimated salaries are excluded; no band below 5 salaries. | `tests/test_stats.py` |
| Jobs API errors | Retries on 429, timeouts reported to the model, bad keys stop the run with a clear message. | Walkthrough 7, `tests/test_adzuna.py` |
| Bad model output | One repair retry with the validation error, then the fallback model. Invented numbers are removed. | `tests/test_llm.py`, `tests/test_brief.py` |
| Text in a posting that tries to instruct the model | Treated as data; the run and the Markdown are unaffected. | `tests/test_safety.py` |

## Output files and samples

Each command-line run writes to `runs/<request>/`:

- `brief.json`: the full brief.
- `brief.md`: the same brief as readable Markdown.
- `run.json`: how the run went.
- `postings.json`: every posting used, so each number can be checked.

On the web page, **brief.json** and **brief.md** download the same files.

[samples/](samples/) holds two real runs:

- [data-analyst-bangalore](samples/data-analyst-bangalore/brief.md): a clear request, no questions.
- [engineer-texas](samples/engineer-texas/brief.md): an ambiguous request. The agent asked what kind of engineer and
  where in Texas; the questions and answers are in the run notes.

## Tests

```bash
uv run pytest        # no network or keys needed
uv run ruff check .
```

138 tests, using scripted stand-ins for the model and the jobs API. They cover the graph and both pauses, routing,
retries, the statistics, brief checking, prompt-injection text in postings, and the web API.

## Known limitations

- Adzuna returns short description snippets, so skill counts are a lower bound, and broad tags such as "AI" can rank
  high.
- Many postings do not publish a salary. The brief says how many did, and shows no band below 5.
- The outlook is rated by a fixed rule from demand only (posting volume, employers, recency). There is no data on
  how many candidates exist.
- Saved preferences (the `Store`) are kept in memory and are lost when the server restarts.
- A run takes 1 to 3 minutes: Adzuna calls are paced for the free plan, and large searches need several model calls.

## Deploy

[docs/08-DEPLOYMENT.md](docs/08-DEPLOYMENT.md) describes running it on a small AWS instance behind Caddy with
`docker compose up -d --build`.

Jobs data by [Adzuna](https://www.adzuna.com).
