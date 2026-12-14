# Agent Workflow


## 1. Purpose

This document walks through a run of the agent from start to finish, in the order things happen.
It shows what each step does, what the user sees, and what is saved. Two example runs are traced end to end:
one clear request and one ambiguous request.

## 2. The workflow in seven stages

| Stage | Graph node(s) | What happens | Uses LLM? | Can pause? |
|---|---|---|---|---|
| 1. Understand | `intake` | Turn free text into a typed request. Decide if it is clear. | Yes | No |
| 2. Clarify | `clarify` | Show 1 to 3 questions, wait for answers, go back to stage 1. | No | **Yes** |
| 3. Plan | `plan` | Choose title variants, location, date range and target count. | Yes | No |
| 4. Gather | `fetch_agent`, `tools`, `collect`, `broaden` | Model calls the jobs tool. Code removes duplicates. Broaden if too few. | Yes (tool choice) | No |
| 5. Analyse | `analyse_batch` (parallel) | For each posting: is it relevant, which skills does it ask for. | Yes | No |
| 6. Measure | `aggregate` | Compute demand, salary and skill statistics. | No | No |
| 7. Report | `write_brief` | Write summary, insights and outlook. Validate. Assemble and render the brief. | Yes | No |

## 3. Stage details

### 3.1 Understand (`intake`)

- **Input:** the raw request text, plus any earlier questions and answers.
- **Work:** the LLM fills an `IntakeResult`: role, location, country code, seniority, work mode, currency,
  a clear/unclear flag, up to 3 questions, and any assumptions it made.
- **Code checks after the LLM:** the country must be supported by Adzuna, and role and location must not be empty.
  If a check fails, code marks the request unclear and adds its own question.
- **Output:** a `HiringRequest` in state, and the list of pending questions.
- **Next:** `plan` if clear. `clarify` if unclear and a round is left. `plan` with logged assumptions if no rounds are left.

### 3.2 Clarify (`clarify`): the human-in-the-loop pause

- **Work:** the node calls `interrupt({"questions": [...]})`. The graph stops and the checkpointer saves the state.
- **User sees:** the questions, numbered, each with example options.
- **Resume:** the interface calls the graph again on the same `thread_id` with `Command(resume={"answers": [...]})`.
  The node runs again from its start. This time `interrupt()` returns the answers instead of pausing.
- **Output:** each question and answer is added to `qa`. `clarify_rounds` goes up by one.
- **Next:** always back to `intake`, which reads the request again with the new answers.
- **Limit:** at most 2 rounds. After that the agent stops asking, picks the most likely reading, and writes it down as an assumption.

### 3.3 Plan (`plan`)

- **Work:** the LLM writes a `SearchPlan`: 2 to 5 job-title variants that employers actually use,
  a location string the jobs API understands, the country code, how many days back to search, and a target count.
- **Output:** the plan in state, and a first instruction message for the fetch model.

### 3.4 Gather (`fetch_agent` ⇄ `tools` → `collect` → `broaden`)

- **`fetch_agent`:** the LLM, with the `search_jobs` tool attached, decides which searches to run.
  Usually one search per title variant.
- **`tools`:** LangGraph's `ToolNode` runs each tool call. The model gets back a short summary
  (count and five sample titles). The full postings travel as the tool message's artifact.
- **Loop:** the model may call the tool again after seeing results. The loop ends when the model stops calling tools,
  or when it reaches the per-round call limit.
- **`collect`:** code takes the postings from all tool artifacts in this round, merges them with earlier postings,
  removes duplicates, and counts a fetch attempt.
- **Decision, "enough postings?":** if the unique count reaches the minimum, go to analysis (only postings not
  analysed in an earlier round). If not and broadening rounds are left, go to `broaden`. If not and no rounds are left,
  go to analysis anyway and add a note to the brief.
- **Decision, "enough matching postings?":** after analysis, if fewer than the minimum postings match the role and
  broadening rounds are left, go to `broaden` as well. A search can return many postings for other jobs.
- **`broaden`:** code adds an instruction for the model that says what to widen in this round, and logs a note.
  Round 1 adds more title variants and looks back further. Round 2 also widens the location and drops seniority words.

### 3.5 Analyse (`analyse_batch`, in parallel)

- **Work:** the routing function splits postings into batches of 20 and sends each batch to its own
  `analyse_batch` run using LangGraph's `Send`. The runs happen in parallel.
- **Per posting, the LLM returns:** the posting ID, whether it matches the requested role, and the skills it asks for.
- **Output:** all extractions are merged into one list in state.

### 3.6 Measure (`aggregate`)

- **Work:** pure Python. Only relevant postings count.
- **Computes:** number of relevant postings, how recent they are, top employers, salary median and middle 50%,
  the share of postings that disclose pay, and the most-requested skills (each counted once per posting).
- **Output:** a `MarketStats` object. Every statistic has a key, a value, and the number of postings behind it.

### 3.7 Report (`write_brief`)

- **Work:** the LLM receives the statistics only, not the postings. It writes a 2 to 3 sentence summary,
  4 to 8 insights (each linked to one statistic key), a suggested job title, top skills, and the reason for the
  hiring outlook. The rating itself is set by a fixed rule in code.
- **Code then:** checks every statistic key exists, every skill is in the counted list, and no new numbers were invented.
  It adds the evidence count and confidence tag to each insight, fills the salary band and run notes from state,
  and renders Markdown.
- **Output:** the final `MarketBrief`.

## 4. Example run A: a clear request

**Request:** `Data Analyst, Bangalore`

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant C as CLI
    participant G as Graph
    participant L as LLM
    participant Z as Adzuna
    U->>C: "Data Analyst, Bangalore"
    C->>G: start_run(request, thread_id)
    G->>L: intake
    L-->>G: clear: role=Data Analyst, location=Bangalore, country=in, currency=INR
    G->>L: plan
    L-->>G: titles=[Data Analyst, Business Data Analyst, Junior Data Analyst], 30 days
    loop one call per title
        G->>L: fetch_agent
        L-->>G: tool call search_jobs(...)
        G->>Z: GET /jobs/in/search/1..3
        Z-->>G: postings
    end
    G->>G: collect: 240 unique, enough
    par 5 batches of up to 50
        G->>L: analyse_batch
        L-->>G: relevance + skills
    end
    G->>G: aggregate statistics
    G->>L: write_brief(stats)
    L-->>G: draft
    G->>G: validate, assemble, render
    G-->>C: brief
    C-->>U: brief.md, brief.json, postings.json
```

**What the user sees** (illustrative; counts depend on live data):

```text
$ python -m scout "Data Analyst, Bangalore"
Understanding request ........ ok  (Data Analyst · Bangalore, India · INR)
Planning search .............. ok  (3 title variants, last 30 days)
Fetching postings ............ ok  (240 unique postings, 3 searches)
Analysing .................... ok  (5 batches, 221 relevant)
Writing brief ................ ok

Outlook: Competitive · Salary band: 6,00,000 to 11,00,000 INR · Top skills: SQL, Python, Excel
Brief saved to samples/data-analyst-bangalore/
  brief.md · brief.json · run.json · postings.json
```

## 5. Example run B: an ambiguous request

**Request:** `Engineer, Texas`

"Engineer" could mean software, civil, mechanical or electrical. "Texas" could mean the whole state or one city.
Both change which jobs we search for, so the agent must ask.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant C as CLI
    participant G as Graph
    participant L as LLM
    participant Z as Adzuna
    U->>C: "Engineer, Texas"
    C->>G: start_run(request, thread_id=T)
    G->>L: intake
    L-->>G: unclear, 2 questions
    G-->>C: interrupt(questions)
    Note over G: State saved by checkpointer on thread T
    C-->>U: 1. Which kind of engineer? 2. All of Texas or one city?
    U->>C: "Software engineer", "Austin"
    C->>G: resume_run(T, answers)
    G->>L: intake (with answers)
    L-->>G: clear: Software Engineer, Austin TX, country=us, USD
    G->>L: plan
    Note over G,Z: Gather, analyse, measure and report as in run A
    G-->>C: brief
    C-->>U: brief with run notes listing both questions and answers
```

**What the user sees:**

```text
$ python -m scout "Engineer, Texas"
Understanding request ........ needs input

The request needs 2 answers before searching:
  1. Which kind of engineer do you mean? (for example: software, civil, mechanical, electrical)
     > Software engineer
  2. Should the search cover all of Texas, or one city? (for example: Austin, Houston, Dallas)
     > Austin

Understanding request ........ ok  (Software Engineer · Austin, TX, US · USD)
Planning search .............. ok
...
```

If the user answers vaguely (for example "any" for the city), the agent asks one more round. If the answer is
still vague, it continues with the most likely reading (here: the whole state) and records that assumption in the
run notes.

## 6. What is saved for every run

| File | Contents | Why |
|---|---|---|
| `brief.json` | The full `MarketBrief` object. | Machine-readable output. |
| `brief.md` | The brief as readable Markdown. | What the CSM shares with a client. |
| `run.json` | Request, questions and answers, search plan, fetch attempts, notes, timings. | Shows how the agent reached its result. |
| `postings.json` | Every posting used, with relevance flag and extracted skills. | Lets anyone trace a number back to the postings behind it. |

## 7. Run limits at a glance

Each run is bounded, so it always ends and its cost is predictable. Exact values are in
[LLD §6 Constants](04-LLD.md#6-constants).

| Limit | Purpose |
|---|---|
| Questions per round, clarify rounds | No endless questioning. |
| Tool calls per fetch round, broaden rounds | No runaway API use. |
| Total postings kept | Bounded analysis cost. |
| Batch size | Reliable structured output per LLM call. |
| LLM retries per call | Recover from malformed output without looping. |
