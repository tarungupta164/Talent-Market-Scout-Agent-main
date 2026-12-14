# Edge Cases: Scenarios and Behaviours


## 1. Purpose

This document lists every unusual situation we expect the agent to meet, and states exactly how the agent behaves
in each one. The rule behind every row is the same:

> **The agent never crashes and never hides a problem.** It either recovers, or it finishes with a brief that says
> clearly what went wrong and how much the result can be trusted.

Each case has an ID, so tests and code comments can refer to it.

## 2. How to read the tables

| Column | Meaning |
|---|---|
| **Scenario** | What happens in the real world. |
| **Detected by** | The node or function that notices it. |
| **Behaviour** | What the agent does. |
| **User sees** | What appears in the CLI or in the brief. |
| **Test** | The automated test that proves the behaviour. |

## 3. Request and input

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-01 | Clear request, for example "Data Analyst, Bangalore". | `intake` | No pause. Straight to `plan`. | Progress lines, then the brief. Run notes: "No questions asked." | `test_graph::clear_request_no_pause` |
| EC-02 | Role word covers several professions, for example "Engineer". | `intake` (LLM) | Pause with a question that lists options. | "Which kind of engineer do you mean? (software, civil, mechanical, electrical)" | `test_graph::ambiguous_pauses_and_resumes` |
| EC-03 | Location is a whole state or region, for example "Texas". | `intake` (LLM) | Pause and ask whole region or one city. | "Should the search cover all of Texas, or one city? (Austin, Houston, Dallas)" | same as EC-02 |
| EC-04 | No location, for example "Software Engineer". | `intake` (LLM and code check) | Pause and ask for a location. | "Where should we search? (city and country)" | `test_routing::missing_location` |
| EC-05 | No role, for example "Bangalore". | `intake` (code check) | Pause and ask for the role. | "Which role are you hiring for?" | `test_routing::missing_role` |
| EC-06 | Country not supported by Adzuna, for example a city in an unsupported country. | `intake` (code check against `SUPPORTED_COUNTRIES`) | Ask the user to pick a supported country. If still unsupported after the last round, skip the search. | A brief that says the country is not covered by the data source and lists supported countries. | `test_routing::unsupported_country` |
| EC-07 | Remote role with no country, for example "Python Developer, remote". | `intake` | Ask which country's market to analyse. Set `work_mode="remote"`. | "Which country's job market should we look at? (India, United States, United Kingdom)" | intake eval set |
| EC-08 | Several locations, for example "Bangalore or Hyderabad". | `intake` (LLM) | Ask the user to choose one; one brief covers one location. On the final round, use the first one and record the assumption. | "This brief covers one location. Which one first? (Bangalore, Hyderabad)" | intake eval set |
| EC-09 | Request too long (over `MAX_REQUEST_CHARS`) or too short (under 3 characters). | `runner.start_run` | Reject before any LLM call. | "Please describe the role and location in under 300 characters." Exit code 1. | `test_runner::input_length` |
| EC-10 | Different spelling or typo, for example "Bengaluru", "Data Analist". | `intake` and `plan` (LLM) | The LLM normalises to common spellings. If a search still finds nothing, broadening widens it. | Normalised role and location in the progress line. | intake eval set |
| EC-11 | User asks for a currency that differs from the country's currency, for example "Bangalore, in USD". | `intake` | Report in the country's currency (INR). No conversion. | Assumption in run notes: "Salary data is in INR as published. No currency conversion was applied." | intake eval set |
| EC-12 | Request is gibberish, for example "asdf". | `intake` | Ask for role and location. After 2 rounds with no usable answer, skip the search. | A short brief: "We could not identify a role and location to search." Exit code 0. | `test_graph::unusable_request` |

## 4. Clarifying questions (human in the loop)

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-13 | Vague answer, for example "any" or "not sure". | `intake` on the next pass | Ask one more, more specific round (round 2 of 2). | A follow-up question with options. | `test_graph::vague_answer_second_round` |
| EC-14 | Still vague after the last round. | `route_after_intake` (`clarify_rounds == MAX_CLARIFY_ROUNDS`) | Stop asking. Use the most common reading. | Assumptions in run notes, for example "Assumed the whole of Texas because no city was chosen." | `test_graph::stops_after_two_rounds` |
| EC-15 | Empty answer (user presses Enter). | `clarify` | Stored as `""`, meaning "no preference". | Same as EC-13 or EC-14. | `test_graph::empty_answer` |
| EC-16 | Answer changes the request, for example the location changes from Texas to London. | `intake` | The latest answer wins. The change is recorded. | Assumption in run notes: "Location changed to London by the user's answer." | intake eval set |
| EC-17 | Fewer answers than questions, a single string, or an unreadable resume payload. | `clarify` | Normalise as in [State Machine §6.4](03-STATE-MACHINE.md#64-resume-payload-rules). Never fail. | Nothing unusual; missing answers count as "no preference". | `test_graph::resume_payload_shapes` |
| EC-18 | CLI runs without a terminal (for example in a script) and an answer is needed. | CLI | Use pre-supplied `--answer` values, else empty answers. Never wait for input. | Run continues with assumptions. | `test_cli::non_interactive` |
| EC-19 | User presses Ctrl+C while the run is paused. | CLI | Exit cleanly. Nothing is written. | "Cancelled." Exit code 130. | manual |
| EC-20 | `resume_run` called with an unknown or finished thread. | `runner.resume_run` | Do not start a new run. | `status="error"`, "No paused run found for this thread." | `test_runner::bad_thread` |
| EC-21 | Process stops while paused. | runner, web app | Web app: the checkpoint is in MongoDB, so the run resumes after the restart. CLI with `MemorySaver`: the paused run is lost (R-7). | Web: nothing changes for the user. CLI: run the request again. | `test_web::resume_after_restart` |

## 5. Fetching postings

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-22 | Too few postings (niche role or small town). | `route_after_collect` | Broaden up to 2 times (more titles and older postings, then a wider area). Then continue with what we have. | Run notes list each broadening step. Insights are tagged Low or Medium. Warning: "Only 18 postings were found after 2 broadened searches." | `test_graph::too_few_broadens_twice` |
| EC-23 | Zero postings after all rounds, and the API worked. | `route_after_collect` | Skip analysis. No-data brief. | "No postings matched this role and location in the last 90 days." Suggestions: wider area, more common title. | `test_graph::zero_postings_no_data_brief` |
| EC-24 | Zero postings because the API kept failing. | `collect` (from `api_error` notes) | Skip analysis. No-data brief that names the cause. It must **not** say there is no demand. | "The jobs service was unavailable, so no market data could be collected. Please try again later." | `test_graph::api_down_brief` |
| EC-25 | More than 200 postings. | `route_after_collect` | Split into batches of 20 and analyse them in parallel (`Send`). | Progress: "Analysing (5 batches)". | `test_graph::many_postings_batched` |
| EC-26 | More than `MAX_POSTINGS` found. | `collect` | Keep the first 400. | Warning: "Analysed 400 of 1,234 matching postings." | `test_stats::cap` |
| EC-27 | Same job returned by several searches or reposted on several boards. | `stats.dedupe` | Remove duplicates by ID, then by title, employer and city. Company suffixes such as Inc, Corp and Ltd are ignored, so "Acme Corp" and "Acme, Inc." are one employer. | Run notes: Adzuna's total matches vs unique postings read. | `test_stats::dedupe` |
| EC-28 | Adzuna returns 429 (rate limit). | `AdzunaClient` | Retry with backoff, honouring `Retry-After`. | Nothing, unless retries run out (then EC-29). | `test_adzuna::retry_429` |
| EC-29 | Timeout, connection error or 5xx that lasts through all retries. | `AdzunaClient` | The tool returns an error summary to the model; a note is added. Other searches continue. | Warning in run notes: "1 of 4 searches failed (timeout)." | `test_adzuna::timeout_summary` |
| EC-30 | Adzuna keys missing or wrong (401/403). | `load_settings` at start, or the first request | Stop the run before more spend. | "Adzuna rejected the API key. Check ADZUNA_APP_ID and ADZUNA_APP_KEY in .env." Exit code 2. | `test_adzuna::bad_key` |
| EC-31 | Per-run request budget reached. | `search_jobs` | No more requests. The tool tells the model to stop. | Warning: "Search stopped at the request limit for one run." | `test_adzuna::budget_cap` |
| EC-32 | Model keeps calling the tool (loop). | `route_after_tools` (`agent_turns` cap) | End the round after `MAX_AGENT_TURNS_PER_ROUND` turns. | Nothing unusual. | `test_routing::turn_cap` |
| EC-33 | Model makes no tool call in a round. | `fetch_agent` | Use the plan-driven fallback: code creates one search per title variant. | Note: "Searches were created from the plan." | `test_graph::no_tool_call_fallback` |
| EC-34 | Model sends bad tool arguments (empty title, unsupported country). | `search_jobs` argument checks | No request. Error summary to the model so it can correct itself. | Nothing, unless the round ends with no postings. | `test_adzuna::bad_args` |
| EC-35 | Model repeats an identical search. | `search_jobs` cache | Return the cached result. No new request. | Nothing. | `test_adzuna::cache` |
| EC-58 | Adzuna returns HTTP 200 with unreadable JSON or no `results` list. | `AdzunaClient.search` | Treat it as a failed request: retry, then an `api_error` note. Never crash. | Run notes: "One search returned unreadable data and was skipped." | `test_adzuna::malformed_json` |
| EC-59 | Daily Adzuna limit used up (429 keeps coming back). | `AdzunaClient` | Honour `Retry-After` up to 30 s, then stop searching for this run. Continue with what was fetched; with nothing, a no-data brief. | "The jobs service limit for today has been reached. Try again tomorrow." | `test_adzuna::quota_exhausted` |
| EC-60 | The model asks for many searches in one message, or keeps searching. | `fetch_agent`, request budget | Keep the first `MAX_TOOL_CALLS_PER_ROUND` calls; the per-run budget stops the rest. | Run notes: "Extra searches skipped (limit)." | `test_graph::tool_call_cap` |
| EC-61 | The model makes no search in a round. | `fetch_agent` | Build the searches from the plan, one per title variant. | Nothing. A `data` note records it. | `test_graph::plan_fallback` |

## 6. Data quality

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-36 | No posting discloses a salary. | `stats.salary_summary` | No salary statistics. Salary band is empty with a reason. | "Salary band: Not enough data. 0 of 120 postings disclose pay." | `test_stats::no_salary` |
| EC-37 | Fewer than `MIN_SALARY_SAMPLES` disclosed salaries. | `stats.salary_summary` | No median or band. Disclosure share is still reported. | "Not enough data: only 3 postings disclose pay." | `test_stats::few_salaries` |
| EC-38 | Only Adzuna-predicted salaries. | `stats.annual_salary` | Excluded. Disclosure share counts only real salaries. | "Salary band: Not enough data. Adzuna estimates were excluded." | `test_stats::predicted_excluded` |
| EC-39 | Hourly or monthly salaries mixed with annual ones. | `stats.annual_salary` | Convert to annual using the currency table. Count each conversion. | Run notes: "6 hourly and 4 monthly salaries were converted to annual." | `test_stats::period_conversion` |
| EC-40 | Extreme or wrong salary values. | `stats.annual_salary` (valid range) | Exclude and count them. | Run notes: "2 salaries outside the expected range were excluded." | `test_stats::out_of_range` |
| EC-41 | Part-time postings with salaries. | `stats.annual_salary` | Excluded from salary statistics; still counted for demand. | Run notes: count of part-time postings excluded from pay. | `test_stats::part_time` |
| EC-42 | Missing company name or posting date. | `stats.demand_summary` | Left out of employer or recency statistics only. The evidence count shows the smaller base. | Evidence count on the insight. | `test_stats::missing_fields` |
| EC-43 | Postings for a different job that shares words, for example "Sales Engineer". | `analyse_batch` (`relevant=false`) | Excluded from all statistics. | Run notes: "14 postings were for other roles and were excluded." | `test_graph::off_role_excluded` |
| EC-44 | Most postings turn out to be off-role, leaving fewer relevant postings than `MIN_POSTINGS`. | `route_after_aggregate` | Broaden and fetch again while rounds are left; only new postings are analysed. Then continue, with confidence following the smaller count; below 5 matching postings the brief gives no outlook. | Run notes list each broadening step. | `test_graph::many_postings_but_few_relevant` |
| EC-45 | The same skill written in different ways (Postgres, PostgreSQL). | `stats.canonical_skill` | Merged into one skill, counted once per posting. | One line per skill in the brief. | `test_stats::skill_aliases` |
| EC-46 | HTML tags or entities in titles and descriptions. | `adzuna.parse_result` | Stripped before storage. | Clean text. | `test_adzuna::html_stripped` |
| EC-47 | A posting contains text that tries to instruct the model. | `analyse_batch` prompt and schema | Treated as data. Output limited to the schema. Numbers never come from the LLM. | Nothing. See [LLM Design §8](06-LLM-DESIGN.md#8-safety-and-prompt-injection). | `test_graph::injection_posting` |
| EC-62 | `salary_is_predicted` arrives as `"1"`/`"0"` strings or as numbers. | `adzuna.parse_result` | Read `1`, `"1"` and `true` as true; anything else as false. | Nothing. | `test_adzuna::predicted_flag_forms` |
| EC-63 | Posting date has no timezone, or is in the future. | `adzuna.parse_result` | Parse as UTC. A date more than one day ahead is dropped, so the posting is left out of recency shares only. | Nothing. | `test_adzuna::future_date` |
| EC-64 | Fewer than 3 skills appear in the postings. | `write_brief` validation | Recommend only the skills that were counted; never invent one to reach 3. | "Only 2 skills appeared often enough to recommend." | `test_brief::few_skills` |
| EC-65 | No usable salary and no skills at all. | `write_brief` | The brief is built from demand statistics; pay and skills say "Not enough data"; the outlook reason uses demand only. | A shorter brief with Low or Medium confidence and a clear note. | `test_brief::demand_only` |
| EC-66 | Posting text contains emails, phone numbers or HTML. | `adzuna.clean_text` | Mask emails and phones, strip tags, before storage and before the LLM. | `[email]`, `[phone]` in `postings.json`. | `test_adzuna::clean_text` |

## 7. Language model

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-48 | Output does not match the schema. | Pydantic validation | Retry once with the error, then the fallback model, then the call's safe default ([LLM Design §7](06-LLM-DESIGN.md#7-failure-handling-per-call)). | Usually nothing. A note if a safe default was used. | `test_graph::malformed_output_retry` |
| EC-49 | A batch answer misses or invents posting IDs. | `analyse_batch` ID check | Retry the missing IDs once. Still missing: keep them as relevant with no skills, marked "unanalysed". Unknown IDs are dropped. | Run notes: count of unanalysed postings. | `test_graph::batch_missing_ids` |
| EC-50 | The brief cites a statistic that does not exist, or writes a number that is not in the statistics. | `write_brief` validation | Retry with the exact errors. Still wrong: drop that insight. | Fewer insights; a warning if any were dropped. | `test_brief::invented_number` |
| EC-51 | The brief recommends a skill that was not counted. | `write_brief` validation | Replace it with the next most counted skill. | Nothing. | `test_brief::unknown_skill` |
| EC-52 | LLM provider down or rate-limited. | LLM client | Client retries, then fallback model, then safe defaults per call. | If safe defaults were used: "Parts of this brief were written automatically because the language model was unavailable." | `test_graph::llm_down` |
| EC-53 | LLM key missing. | `load_settings` | Stop before the run. | "OPENROUTER_API_KEY is missing in .env." Exit code 2. | `test_config::missing_llm_key` |
| EC-67 | OpenRouter credit limit reached (HTTP 402). | LLM client | No retry. The fallback uses the same key, so the run stops with a clear message. | "The language model account is out of credit. Top up OpenRouter or raise the key limit." Exit code 2. | `test_graph::llm_out_of_credit` |
| EC-68 | The summary or outlook reason contains a number that is not a computed statistic. | `write_brief` validation | Remove that sentence; if nothing is left, use a template sentence. | Nothing, or a warning if text was removed. | `test_brief::invented_number_summary` |

## 8. Output and runtime

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-54 | Output folder already exists. | `render.write_outputs` | Default folders include a timestamp, so they never collide. With `--out`, the four output files are replaced and a line says so. | "Replaced existing brief in samples/engineer-texas/." | `test_render::existing_folder` |
| EC-55 | Request text has characters that are unsafe in a folder name. | `render.safe_slug` | Slug keeps only letters, digits and hyphens. | A clean folder name. | `test_render::slug` |
| EC-56 | Files cannot be written (no permission, disk full). | `render.write_outputs` | Print the Markdown brief to the screen so the work is not lost. | "Could not write files to <dir>: <reason>. The brief is printed below." Exit code 1. | `test_render::write_fails` |
| EC-57 | Unexpected exception anywhere. | `runner` | Catch, log with keys masked, return a short error. | "The run failed: <short reason>. Run again with --debug for details." Exit code 1. | `test_runner::unexpected_error` |

## 9. Web app

| ID | Scenario | Detected by | Behaviour | User sees | Test |
|---|---|---|---|---|---|
| EC-69 | **Continue** clicked twice, or answers sent twice. | `POST /answers` | Atomic status change in MongoDB; the second request gets `409`; the graph resumes once. | The page shows the run's current state. | `test_web::double_submit` |
| EC-70 | A third run is started while two are working. | `POST /api/runs` | Reject with `429`. | "Two runs are already working. Try again in a minute." | `test_web::concurrency_limit` |
| EC-71 | The server restarts during a run, or while it waits for answers. | web app start-up | Working runs are marked `error`; paused runs resume from their MongoDB checkpoint. | "The server restarted during this run. Please start it again." Paused runs: nothing changes. | `test_web::restart` |
| EC-72 | The user closes the tab while paused and opens the link again. | `web/app.js` | The run ID is kept in the page URL; the page reloads the run and shows its questions. | The same questions. | manual |
| EC-73 | MongoDB is unreachable. | web app | Start and resume return `503`; the CLI is not affected. | "Storage is unavailable. Please try again shortly." | `test_web::db_down` |
| EC-74 | Unknown run ID, or one past its 7-day expiry. | `GET /api/runs/{id}` | `404`. | "This run was not found or has expired." | `test_web::unknown_run` |

## 10. Coverage check

The main edge-case groups map to rows above:

| Edge-case group | Covered by |
|---|---|
| A large number of postings (more than 200) | EC-25, EC-26 |
| Niche roles or small locations with very few postings | EC-22, EC-23, EC-44 |
| A vague request, or a vague answer to a clarifying question | EC-02 to EC-08, EC-12 to EC-15 |
| Missing or inconsistent salary data (hourly vs annual, no salary at all) | EC-36 to EC-41, EC-62, EC-65 |
| Jobs API rate limits, timeouts and errors | EC-24, EC-28 to EC-31, EC-58, EC-59 |
