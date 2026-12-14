# Talent Market Scout Agent: Design Documents

This folder holds the design of the Talent Market Scout Agent: how it works and why.

## 1. What the agent does

A Customer Success Manager (CSM) types a hiring request such as *"Data Analyst, Bangalore"*.
The agent asks the user a few questions if the request is unclear, collects real job postings from
the Adzuna jobs API, analyses them, and returns a short market brief. The brief says how many jobs
are open, what they pay, which skills employers want, and how hard the role will be to hire.

## 2. Document map

Read them in order; each one builds on the one before it.

| # | Document | Answers the question | Main readers |
|---|---|---|---|
| 1 | [High-Level Design](01-HLD.md) | What are we building, from which parts, and why? | Everyone |
| 2 | [Agent Workflow](02-AGENT-WORKFLOW.md) | What happens, step by step, during a run? | Everyone |
| 3 | [State Machine](03-STATE-MACHINE.md) | What data does the agent carry, and how does it move between steps? | Developers |
| 4 | [Low-Level Design](04-LLD.md) | Which modules, functions, data models and algorithms do we write? | Developers |
| 5 | [API Design](05-API-DESIGN.md) | Which interfaces exist: jobs API, tool, Python, CLI, output files? | Developers |
| 6 | [LLM Design](06-LLM-DESIGN.md) | Where do we call the language model, with which prompt and schema? | Developers, reviewers |
| 7 | [Edge Cases](07-EDGE-CASES.md) | What happens when input, data, or services go wrong? | Developers, testers |
| 8 | [Deployment](08-DEPLOYMENT.md) | How is the web app hosted on AWS, safely and for free? | Developers |

## 3. Document conventions

- **Requirement words:** *must* means required. *Should* means recommended. *May* means optional.
- **Numbers:** every limit and threshold is defined once, in [LLD §6 Constants](04-LLD.md#6-constants).
  Other documents link to it instead of repeating the value.
- **Diagrams:** written in Mermaid, so GitHub renders them and they stay editable as text.
- **IDs:** edge cases use `EC-xx`, design decisions `DD-xx`.

## 4. Glossary

| Term | Meaning |
|---|---|
| **Agent** | The program that takes a hiring request and produces a market brief. |
| **Brief** | The final output: summary, insights, recommendations, hiring outlook and run notes, in JSON and Markdown. |
| **CSM** | Customer Success Manager at Joveo. The main user of the brief. |
| **Graph** | The LangGraph `StateGraph` that defines the steps (nodes) and the paths between them (edges). |
| **Node** | One step in the graph, written as a Python function. |
| **Conditional edge** | A path between nodes that is chosen at run time by a routing function. |
| **State** | The typed data object that every node reads from and writes to. |
| **Interrupt** | A pause in the graph that waits for user input, created with `interrupt()`. |
| **Checkpointer** | The component that saves the state after each step, so a paused run can resume. |
| **Thread** | One run of the agent, identified by a `thread_id`. |
| **Tool** | A Python function the language model can decide to call. Here: `search_jobs`. |
| **Posting** | One job advert returned by the jobs API. |
| **Disclosed salary** | A salary written by the employer. Adzuna's own estimates are *not* disclosed salaries. |
| **P25 / P75** | The 25th and 75th percentile. The range between them is the "middle 50%". |
| **Confidence tag** | High, Medium or Low, set on every insight from the number of postings behind it. |
| **Broaden** | Widen a search (more titles, wider area, older postings) when too few postings are found. |
