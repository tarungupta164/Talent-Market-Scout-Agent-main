# High-Level Design (HLD)


## 1. Purpose

This document describes the Talent Market Scout Agent at a high level: the problem, the users,
the main parts of the system, how data flows between them, and the key design decisions.
It does not describe code. See the [LLD](04-LLD.md) for that.

## 2. Problem statement

Every hiring campaign at Joveo starts with the same three client questions:

1. How competitive is this role in this location?
2. What should we pay?
3. Which skills should the job description lead with?

Today a CSM answers these by hand. It takes hours per role, and the answer is rarely backed by
evidence that someone else can check.

## 3. Goals and non-goals

### 3.1 Goals

| ID | Goal | How we measure it |
|---|---|---|
| G-1 | Turn a hiring request into a market brief without manual research. | One command produces a brief in JSON and Markdown. |
| G-2 | Every number in the brief can be traced to real postings. | Each insight names the statistic it uses and the number of postings behind it. Postings are saved with the brief. |
| G-3 | Ask the user only when the request is truly unclear. | A clear request runs with no questions. An ambiguous one gets 1 to 3 questions. |
| G-4 | Never crash or return a misleading brief. | Every edge case in [Edge Cases](07-EDGE-CASES.md) ends in a brief that explains its own limits. |
| G-5 | Be easy to explain. | Every routing decision is a small, pure function in the graph. |

### 3.2 Non-goals

- We do not measure candidate supply. Adzuna shows open jobs, not job seekers (see §9, Risk R-1).
- We do not convert currencies. One brief covers one country and uses its currency.
- We do not scrape websites. All data comes from the Adzuna API.
- We do not use any ready-made salary or labour-market product as the core of the analysis.
- We do not build user accounts, billing, or multi-user features.

## 4. Users and use cases

| User | Need | Use case |
|---|---|---|
| CSM at Joveo | A quick, defensible view of the market before a client call. | Types a role and location, answers any questions, shares the Markdown brief with the client. |
| Client (hiring employer) | A clear salary band and skill list for the job advert. | Reads the brief. Does not use the agent directly. |
| Team lead | To check a brief and run the agent on a role of their choice. | Clones the repo, adds keys, runs the CLI. |

## 5. System context

```mermaid
flowchart LR
    U([CSM / User]) -->|hiring request, answers| A[Talent Market<br/>Scout Agent]
    A -->|clarifying questions, brief| U
    A -->|search requests| Z[(Adzuna<br/>Jobs API)]
    Z -->|job postings| A
    A -->|prompts| L[(LLM Provider<br/>Gemini / Claude / OpenAI)]
    L -->|structured output, tool calls| A
    A -->|brief.json, brief.md, postings.json| F[(Local files)]
```

The agent has two external dependencies: the Adzuna Jobs API (data) and one LLM provider (language tasks).
Both are reached over HTTPS with keys read from a local `.env` file.

## 6. Architecture overview

### 6.1 Main components

```mermaid
flowchart TB
    subgraph Interface
        CLI[CLI<br/>cli.py]
        UI[Web page<br/>HTML/CSS/JS + FastAPI]
    end
    subgraph Core["Agent core (LangGraph)"]
        RUN[Runner<br/>start / resume]
        G[StateGraph<br/>nodes + routing]
        CP[(Checkpointer<br/>MongoDBSaver; MemorySaver<br/>for CLI and tests)]
    end
    subgraph Services
        LLM[LLM client<br/>OpenRouter: GPT-4o mini,<br/>Gemini 3.5 Flash fallback]
        TOOL[search_jobs tool]
        AZ[Adzuna client<br/>retries, throttle]
        ST[Stats engine<br/>pure Python]
        RD[Brief renderer<br/>JSON + Markdown]
    end
    CLI --> RUN
    UI --> RUN
    RUN --> G
    G <--> CP
    G --> LLM
    G --> TOOL --> AZ
    G --> ST
    G --> RD
```

| Component | Responsibility |
|---|---|
| **CLI** | Reads the request, shows questions, collects answers, writes output files. |
| **Web app** | One HTML, CSS and JS page with a small FastAPI backend. Uses the same Runner as the CLI ([API §8](05-API-DESIGN.md#8-web-app)). |
| **Runner** | Two functions, `start_run` and `resume_run`. Hides LangGraph details from the interfaces. |
| **StateGraph** | The agent itself: nodes, conditional edges, the pause, and the fan-out for batch analysis. |
| **Checkpointer** | Saves state after every node, so an interrupted run resumes on the same thread. |
| **LLM client** | One configured chat model, with retry and an optional fallback model. |
| **search_jobs tool** | The jobs API exposed to the model as a LangChain `@tool`. |
| **Adzuna client** | HTTP calls, timeouts, retries, a request throttle, and response parsing. |
| **Stats engine** | All numbers: counts, salary percentiles, skill counts, confidence tags. No LLM. |
| **Brief renderer** | Turns the validated brief object into Markdown. No LLM. |

### 6.2 The agent graph

```mermaid
flowchart TD
    START([Start]) --> intake
    intake -->|clear| plan
    intake -->|unclear| clarify
    intake -->|unusable after 2 rounds| write_brief
    clarify -.->|"pause: interrupt()<br/>resume: Command(resume=answers)"| intake
    plan --> fetch_agent
    fetch_agent -->|tool calls| tools
    tools --> fetch_agent
    fetch_agent -->|done or call limit| collect
    collect -->|enough postings,<br/>or retries used up| analyse_batch
    collect -->|too few| broaden
    aggregate -->|too few match the role| broaden
    broaden --> fetch_agent
    analyse_batch -->|"parallel, one per batch (Send)"| aggregate
    collect -->|zero postings| write_brief
    aggregate -->|enough, or retries used up| write_brief
    write_brief --> END([End: market brief])
```

The graph has two main decisions:

1. **Is the request clear?** If not, pause and ask the user, then read the request again with the answers.
2. **Are there enough postings?** If too few are fetched, or too few of them match the role after analysis, broaden
   the search and fetch again, at most twice. Then continue with what we have and say so in the brief.

Full detail is in the [State Machine](03-STATE-MACHINE.md).

## 7. Key design decisions

| ID | Decision | Alternatives considered | Why we chose it |
|---|---|---|---|
| DD-01 | **The LLM writes words. Code computes every number.** | Let the LLM read postings and report numbers. | LLMs miscount and invent figures. If the LLM never produces a number, no number in the brief can be invented. Every number traces back to real postings. |
| DD-02 | **Routing decisions are pure Python functions over state.** | Ask the LLM "is this enough data?" | Deterministic, testable without a network, and easy to explain live. The LLM gives inputs (for example "the request is unclear"); the code decides the path. |
| DD-03 | **Fetching is a model-and-tool loop inside the graph** (`fetch_agent` ⇄ `tools`). | One node that calls the API directly from a fixed plan. | The model decides how to use the tool. Keeping the loop in the graph makes every tool call visible and saved by the checkpointer. |
| DD-04 | **The tool returns a short summary to the model and the full postings as an artifact.** | Return full postings to the model. | Hundreds of postings would fill the model's context and cost tokens for no benefit. The model only needs counts and sample titles to decide its next search. |
| DD-05 | **Always analyse in batches of 20, in parallel with `Send`.** | Batch only above 200 postings. | One code path is simpler and easier to test. Smaller batches give more reliable structured output. Parallel runs are faster. |
| DD-06 | **Confidence tags are set by code from the evidence count.** | Let the LLM choose the tag. | The tag must mean the same thing in every brief. A fixed rule is explainable. |
| DD-07 | **The final brief is assembled by code from a validated LLM draft.** | Ask the LLM for the whole brief in one call. | Run notes, counts, salary band and confidence come from state, so they are always correct. The LLM only fills the parts that need language. |
| DD-08 | **Exclude Adzuna's predicted salaries.** | Use all salary values. | Predicted salaries are Adzuna's estimates, not employer data. Including them would overstate pay disclosure and blend a third-party model into our numbers. |
| DD-09 | **One gateway for both models**: OpenRouter with `ChatOpenAI`; GPT-4o mini main, Gemini 3.5 Flash fallback through `with_fallbacks`. | Two provider SDKs; OpenRouter's server-side model list. | One key and one client class; the fallback is visible in our code and testable with fake models; model names are config. |
| DD-10 | **`MongoDBSaver` for the web app; `MemorySaver` for the CLI and tests.** | `MemorySaver` everywhere; SQLite. | A web run waits for a person, so its checkpoint must survive a restart. The CLI and the tests stay free of any database, so a fresh clone runs in three commands. |

## 8. Data flow

1. **Request in.** The user types free text. The `intake` step turns it into a typed `HiringRequest`
   (role, location, country, seniority, work mode, currency).
2. **Clarify.** If the request is unclear, the graph pauses with 1 to 3 questions. The answers are saved in state.
3. **Plan.** The `plan` step writes a `SearchPlan`: title variants, location, country, date range and target count.
4. **Fetch.** The model calls `search_jobs` one or more times. The `collect` step removes duplicates.
5. **Broaden (if needed).** At most two more rounds with a wider search, when too few postings are fetched or too few
   match the role.
6. **Analyse.** Postings go to the LLM in batches of 20. For each posting it returns: is it relevant, and which skills it asks for.
7. **Aggregate.** Code computes demand, salary and skill statistics over relevant postings only.
8. **Write.** Code rates the outlook with a fixed rule. The LLM writes the summary, insights and the outlook reason from the statistics. Code validates and assembles the final brief.
9. **Output.** `brief.json`, `brief.md`, `run.json` (questions, answers, notes) and `postings.json` are written to disk.

## 9. Non-functional requirements

| Area | Requirement |
|---|---|
| **Reliability** | No unhandled exception reaches the user. Every failure ends in a brief or a clear error message with a next step. |
| **Traceability** | Every insight names its statistic and evidence count. The postings used are saved next to the brief. |
| **Performance** | A typical run finishes in under 2 minutes, excluding time the user spends answering questions. |
| **Cost** | Each run has a hard upper bound on API and LLM calls (see [LLD §6](04-LLD.md#6-constants)). |
| **Security** | No keys in the repo or logs. See §9.1. |
| **Portability** | Runs on Windows, macOS and Linux with Python 3.11 or newer. |
| **Explainability** | Each node does one job. Routing is plain code. Prompts live in one file. |

### 9.1 Security and privacy

- **Secrets.** API keys live only in `.env`, which is listed in `.gitignore`. The repo ships `.env.example` with empty values.
- **Key leaks in logs.** The Adzuna key travels in the URL query string. All logged URLs and error messages are passed through a redaction function that masks `app_id` and `app_key`. The HTTP library's own request logging is turned down to warnings.
- **Untrusted text.** Posting text is third-party content. It is treated as data in prompts, never as instructions.
- **Personal data.** The agent handles job adverts, not personal data about candidates.
- **File output.** Output folder names are built from the request text, so they are converted to a safe slug (letters, digits and hyphens only).
- **Cost abuse.** If the app is ever deployed publicly, anyone with the link could spend our API quota. A deployed version should sit behind a simple password. This is out of scope for the core.
- **Attribution.** Adzuna asks that its data be credited. The Markdown brief ends with a "Jobs data by Adzuna" line.
