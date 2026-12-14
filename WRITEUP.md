# Talent Market Scout Agent: write-up

## Architecture

One LangGraph `StateGraph` over a typed state, `ScoutState`. It holds the request, the questions and answers, the
plan, the postings, the per-posting analysis, the statistics, run notes and the brief.

```mermaid
flowchart TD
    start([Hiring request]) --> intake["Step 1: intake"]
    intake -->|clear| plan["Step 3: plan"]
    intake -->|unclear| clarify[["Step 2: clarify<br/>pause: 1 to 3 questions"]]
    clarify -->|answers| intake
    intake -->|still unclear after 2 rounds<br/>and nothing usable| write_brief
    plan --> approve_plan[["Step 4: approve_plan<br/>optional pause: review plan"]]
    approve_plan -->|change asked| plan
    approve_plan -->|approved| fetch_agent["Step 5: fetch_agent"]
    fetch_agent -->|tool call| tools["Step 6: tools<br/>search_jobs @tool"]
    tools -->|results| fetch_agent
    fetch_agent -->|done searching| collect["Step 7: collect"]
    collect -->|under 30 postings,<br/>rounds left| broaden["Step 8: broaden"]
    broaden --> fetch_agent
    collect -->|Send: one batch<br/>per 20 new postings| analyse_batch["Step 9: analyse_batch<br/>batches run in parallel"]
    collect -->|no new postings| aggregate["Step 10: aggregate"]
    collect -->|no postings at all| write_brief["Step 11: write_brief"]
    analyse_batch --> aggregate
    aggregate -->|under 30 match the role,<br/>rounds left| broaden
    aggregate -->|enough| write_brief
    write_brief --> done([MarketBrief: JSON + Markdown])

    classDef pause fill:#fde68a,stroke:#b45309,color:#000
    class clarify,approve_plan pause
```

Yellow nodes are the human-in-the-loop pauses. A search widens at most twice.

1. **intake** turns the request into a `HiringRequest` (role, place, country, seniority, work mode, currency) and
   says whether it is clear.
2. **clarify** pauses with 1 to 3 questions when it is not, then sends the answers back to intake.
3. **plan** writes a `SearchPlan`.
4. **approve_plan** pauses for the user to approve or change the plan, only when they asked to review it.
5. **fetch_agent** is the model bound to the `search_jobs` `@tool`; it picks the searches.
6. **tools** runs the searches. It gives the model a short summary and passes the postings along separately, so the
   model never copies data.
7. **collect** removes duplicates.
8. **broaden** widens the search when fewer than 30 postings came back, or fewer than 30 match the role.
9. **analyse_batch** runs once per 20 postings, in parallel with `Send`. It marks each posting as on-role or not and
   lists its skills.
10. **aggregate** computes every number in plain Python.
11. **write_brief** rates the outlook with a fixed rule, asks the model only for wording, checks every number against
    the statistics, retries once, then builds the `MarketBrief`.

Why this shape: both decisions are routing functions on conditional edges, so they are easy to see and test. The
model does the parts that need language; code does every number, so each figure traces back to `postings.json`.

## Human-in-the-loop

When intake marks a request unclear ("Engineer, Texas"), `clarify` calls `interrupt()` with 1 to 3 questions. The
run is saved by the checkpointer (`MemorySaver` on the command line, MongoDB in the web app) under a thread id. The
CLI or the web page sends the answers back with `Command(resume={"answers": [...]})` on the same thread, and the
graph returns to intake with them. A vague answer gets one more round; after two rounds the agent goes ahead and
writes its assumptions into the run notes. Nothing before `interrupt()` has side effects, because LangGraph re-runs
the node on resume.

An optional second pause shows the search plan before anything is fetched. The user approves it or asks for a
change, and the agent re-plans. A LangGraph `Store` remembers the user's country and currency for later runs.

## Failure modes

- **Skills are undercounted.** Adzuna returns short snippets, not full job ads, so the counts are a lower bound.
- **Salary is often missing.** In Indian cities only 5 to 15% of postings show pay. Below 5 salaries there is no band.
- **The outlook sees demand only.** Postings say nothing about how many candidates exist, so the rating comes from
  posting volume, employers and recency.
- **Relevance is the model's call.** For a niche title, borderline postings can be kept in one run and dropped in
  the next.
- **Speed.** A run takes 1 to 3 minutes, because Adzuna calls are paced for the free plan.

## What's next

1. Keep the `Store` in MongoDB so saved preferences survive a restart.
2. Read full job descriptions, where the terms allow it, for better skill counts.
3. Add a supply signal, such as candidate counts, so the outlook looks at both sides.
4. A small set of requests with checked answers, run on every prompt change.
