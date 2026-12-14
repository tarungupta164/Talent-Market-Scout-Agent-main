# State Machine


## 1. Purpose

This document defines the agent as a state machine: the data it carries (the **state**), the steps that change
that data (the **nodes**), and the rules that choose the next step (the **transitions**). It also explains
how the run pauses for the user and resumes, and which rules must always hold.

## 2. State diagram

```mermaid
stateDiagram-v2
    [*] --> intake
    intake --> clarify: unclear and rounds left
    intake --> plan: clear, or no rounds left
    intake --> write_brief: unusable after all rounds
    clarify --> intake: resumed with answers
    plan --> fetch_agent
    fetch_agent --> tools: model asked for tool calls
    fetch_agent --> collect: model made no tool calls
    tools --> fetch_agent: turns left in this round
    tools --> collect: turn limit reached
    collect --> broaden: too few and rounds left
    collect --> analyse_batch: enough, or rounds used up (one Send per batch of new postings)
    collect --> aggregate: no new postings to analyse
    collect --> write_brief: zero postings
    broaden --> fetch_agent
    analyse_batch --> aggregate: all batches done
    aggregate --> broaden: too few match the role and rounds left
    aggregate --> write_brief: enough match, or rounds used up
    write_brief --> [*]

    state clarify {
        [*] --> paused: interrupt(questions)
        paused --> [*]: Command(resume=answers)
    }
```

## 3. State schema

The state is a `TypedDict` called `ScoutState`. Each field has one owner (the node that writes it), except fields
with a **reducer**. A reducer tells LangGraph how to merge a new value into the old one. We use `operator.add`
(append) where several nodes, or several parallel batches, add items to the same list.

| Field | Type | Written by | Read by | Reducer | Purpose |
|---|---|---|---|---|---|
| `raw_request` | `str` | caller | `intake` | replace | The text the user typed. Never changed. |
| `request` | `HiringRequest \| None` | `intake` | `plan`, `analyse_batch`, `write_brief` | replace | Parsed role, location, country, seniority, work mode, currency. |
| `is_clear` | `bool` | `intake` | routing | replace | `True` when the request is good enough to search. |
| `questions` | `list[str]` | `intake` | `clarify` | replace | Questions for the current round (0 to 3). |
| `qa` | `list[QA]` | `clarify` | `intake`, `write_brief` | append | Every question asked and the answer given. Goes into run notes. |
| `clarify_rounds` | `int` | `clarify` | routing, `intake` | replace | How many times we have paused. Caps the question loop. |
| `plan` | `SearchPlan \| None` | `plan` | `fetch_agent`, `broaden` | replace | Title variants, location, country, days back, target count. |
| `messages` | `list[AnyMessage]` | `plan`, `fetch_agent`, `tools`, `broaden` | `fetch_agent`, `collect` | `add_messages` | The fetch model's conversation, including tool calls and tool results. |
| `agent_turns` | `int` | `fetch_agent`, `broaden` | routing | replace | Model turns in the current fetch round. Reset by `broaden`. |
| `fetch_attempts` | `int` | `collect` | routing, `broaden`, `write_brief` | replace | Fetch rounds finished. 1 after the first round. |
| `postings` | `list[Posting]` | `collect` | routing, `analyse_batch`, `aggregate` | replace | Unique postings. `collect` rebuilds the whole list each time. |
| `extractions` | `list[PostingExtraction]` | `analyse_batch` | `aggregate` | append | Relevance and skills per posting, merged from all parallel batches. |
| `stats` | `MarketStats \| None` | `aggregate` | `write_brief` | replace | All computed numbers, each with its evidence count. |
| `brief` | `MarketBrief \| None` | `write_brief` | caller | replace | The final output. |
| `notes` | `list[Note]` | any node | `write_brief` | append | Assumptions, broadening steps, API errors, retries, data issues. Goes into run notes. |

**Why `postings` has no reducer.** Duplicates must be removed across all rounds. If `collect` appended, a reducer
could not remove duplicates. Instead, `collect` reads every tool result in `messages`, removes duplicates, and
writes the full list. Running it twice gives the same result.

**Input to a parallel batch.** `analyse_batch` does not receive the full state. Each `Send` passes a small
`BatchInput`: `{"batch": list[Posting], "batch_index": int, "request": HiringRequest}`.

## 4. Nodes

| Node | Type | Reads | Writes | Side effects |
|---|---|---|---|---|
| `intake` | LLM, structured output | `raw_request`, `qa`, `clarify_rounds` | `request`, `is_clear`, `questions`, `notes` | LLM call |
| `clarify` | Pause | `questions` | `qa`, `clarify_rounds`, `questions` (cleared) | `interrupt()` |
| `plan` | LLM, structured output | `request`, `qa` | `plan`, `messages` (first instruction), `agent_turns = 0` | LLM call |
| `fetch_agent` | LLM with tools bound | `messages`, `plan` | `messages` (AI message), `agent_turns + 1` | LLM call |
| `tools` | LangGraph `ToolNode` | last AI message | `messages` (tool messages) | Adzuna HTTP calls |
| `collect` | Pure code | `messages` | `postings`, `fetch_attempts + 1`, `notes` | None |
| `broaden` | Pure code | `fetch_attempts`, `postings`, `plan` | `messages` (broaden instruction), `agent_turns = 0`, `notes` | None |
| `analyse_batch` | LLM, structured output | `BatchInput` | `extractions`, `notes` | LLM call |
| `aggregate` | Pure code | `postings`, `extractions`, `request` | `stats`, `notes` | None |
| `write_brief` | LLM, structured output, then code | `request`, `stats`, `qa`, `notes`, `plan`, `fetch_attempts` | `brief` | LLM call (skipped when there is no data) |

## 5. Transitions

All routing functions are pure: they read state and return the name of the next node. They make no calls.
Limit names refer to [LLD §6 Constants](04-LLD.md#6-constants).

### 5.1 `route_after_intake`

| Condition (checked in order) | Next |
|---|---|
| `is_clear` is `True` | `plan` |
| `clarify_rounds < MAX_CLARIFY_ROUNDS` | `clarify` |
| `request` is usable (role, location and a supported country are known) | `plan` (with assumptions in `notes`) |
| otherwise | `write_brief` (a brief that explains why no search was possible) |

### 5.2 `route_after_fetch_agent`

| Condition | Next |
|---|---|
| The last AI message contains tool calls | `tools` |
| otherwise | `collect` |

`fetch_agent` itself makes sure the first turn of every round has tool calls: if the model returns none, the node
builds them from the plan ([LLD §3.6](04-LLD.md#36-nodespy)). It also keeps at most `MAX_TOOL_CALLS_PER_ROUND` calls
from one message. So a round never ends without a search, and never runs away.

A 401 or 403 from Adzuna raises `ConfigError` inside `tools`. It is the one error that leaves the graph: the runner
returns `status="error"` with *"The Adzuna keys were rejected. Check ADZUNA_APP_ID and ADZUNA_APP_KEY."*

### 5.3 `route_after_tools`

| Condition | Next |
|---|---|
| `agent_turns < MAX_AGENT_TURNS_PER_ROUND` | `fetch_agent` |
| otherwise | `collect` |

Routing after `tools` (not before) means every tool call the model made is always answered by a tool result.
The conversation never ends on an unanswered tool call, which most LLM providers reject.

### 5.4 `route_after_collect`, the "enough postings?" decision

| Condition (checked in order) | Next |
|---|---|
| `len(postings) == 0` and `fetch_attempts > MAX_BROADEN_ROUNDS` | `write_brief` (no-data brief) |
| `len(postings) < MIN_POSTINGS` and `fetch_attempts <= MAX_BROADEN_ROUNDS` | `broaden` |
| every posting already analysed in an earlier round | `aggregate` |
| otherwise | one `Send("analyse_batch", ...)` per batch of postings not yet analysed |

### 5.4.1 `route_after_aggregate`, the "enough matching postings?" decision

| Condition | Next |
|---|---|
| `stats.relevant_postings < MIN_POSTINGS` and `fetch_attempts <= MAX_BROADEN_ROUNDS` | `broaden` |
| otherwise | `write_brief` (a "limited data" note when fewer than `MIN_POSTINGS` match) |

With `MAX_BROADEN_ROUNDS = 2`, the agent fetches at most 3 rounds: the first round plus two broadened rounds.

### 5.5 Fixed edges

| From | To |
|---|---|
| `START` | `intake` |
| `clarify` | `intake` |
| `plan` | `fetch_agent` |
| `broaden` | `fetch_agent` |
| `analyse_batch` | `aggregate` (LangGraph waits for all parallel batches before running it) |
| `write_brief` | `END` |

## 6. Pause and resume

### 6.1 How the pause works

1. `clarify` calls `interrupt({"questions": questions, "round": clarify_rounds + 1})`.
2. LangGraph stops the run and the checkpointer saves the state under the run's `thread_id`.
3. The caller receives the interrupt payload and shows the questions.

### 6.2 How the resume works

1. The caller invokes the graph again with the **same** `thread_id` and `Command(resume={"answers": [...]})`.
2. LangGraph loads the saved state and runs `clarify` **again from its first line**.
3. This time `interrupt()` returns the resume value instead of pausing.
4. `clarify` pairs each question with its answer, appends them to `qa`, adds 1 to `clarify_rounds`, and clears `questions`.
5. The graph continues to `intake`.

### 6.3 Rules for code in `clarify`

Because the node runs twice, the code **before** `interrupt()` must have no side effects: no LLM calls, no API calls,
no state changes that depend on running once. In our design the only thing before `interrupt()` is reading
`questions` from state.

### 6.4 Resume payload rules

| Payload received | Behaviour |
|---|---|
| `{"answers": [...]}` with one answer per question | Normal case. |
| Fewer answers than questions | Missing answers are stored as `""` (no preference). |
| A single string instead of a list | Used as the answer to every question in this round. |
| Empty, wrong type, or unreadable | All answers stored as `""` and a note is added. The run continues. |

An empty answer counts as "no preference". `intake` then picks the most common reading and records it as an assumption.

### 6.5 Thread and checkpointer

- Every run gets a new `thread_id` (a UUID) unless the caller passes one.
- The web app uses `MongoDBSaver`: a paused run survives a restart and can be resumed from any request.
  The CLI and the tests use `MemorySaver` unless `MONGODB_URI` is set, so pause and resume happen in one process.
- The thread ID is always created by the runner (a UUID), never taken from user input.
- `graph.get_state(config)` tells the caller whether the run is paused (it has pending interrupts) or finished.

### 6.6 Optional second pause (plan approval)

If the run is started with `review_plan=True` (CLI `--review-plan`, or the checkbox on the page), the `approve_plan`
node sits between `plan` and `fetch_agent`. It calls `interrupt({"plan": plan})` and the caller resumes with
`{"feedback": "..."}`. Empty feedback approves the plan. Text sends the graph back to `plan`, which writes a new plan
that takes the change into account, and the pause shows again. After `MAX_PLAN_REVISIONS` (2) changes the plan runs as
it is. The run status for this pause is `needs_approval`.

## 7. Invariants

These rules must hold at every checkpoint. Tests check them.

| ID | Invariant |
|---|---|
| INV-1 | `clarify_rounds <= MAX_CLARIFY_ROUNDS`. |
| INV-2 | `len(questions) <= MAX_QUESTIONS`. |
| INV-3 | `fetch_attempts <= MAX_BROADEN_ROUNDS + 1`. |
| INV-4 | `agent_turns <= MAX_AGENT_TURNS_PER_ROUND`. |
| INV-5 | Posting IDs in `postings` are unique, and `len(postings) <= MAX_POSTINGS`. |
| INV-6 | Every `extraction.posting_id` exists in `postings`. |
| INV-7 | Every AI message with tool calls is followed by a tool message for each call. |
| INV-8 | `brief` is set only by `write_brief`, and only once. |
| INV-9 | Every insight in `brief` has an `evidence_key` that exists in `stats`. |

## 8. Termination

Every path ends. The proof is the set of counters that only go up and have a cap:

- The clarify loop ends because `clarify_rounds` rises each pause and is capped.
- Each fetch round ends because `agent_turns` rises each model turn and is capped.
- The broaden loop ends because `fetch_attempts` rises each round and is capped.
- Analysis runs once, over a finite list of batches.

The worst case therefore has a fixed maximum number of LLM calls and API requests. See
[LLD §6](04-LLD.md#6-constants) for the numbers.
