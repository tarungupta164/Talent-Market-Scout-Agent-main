"use strict";
const $ = (id) => document.getElementById(id);
const STEP_OF = {
  intake: "understand", clarify: "understand", plan: "understand",
  fetch_agent: "find", tools: "find", collect: "find", broaden: "find",
  analyse_batch: "read", aggregate: "compute", write_brief: "write",
};
const ORDER = ["understand", "find", "read", "compute", "write"];
const MESSAGES = {
  understand: "Understanding your request",
  find: "Fetching live job postings (paced to respect the jobs API)",
  read: "Reading each posting for relevance and skills",
  compute: "Computing counts and salary figures",
  write: "Writing the brief and checking every number against the data",
};
const LIMITED = 30; // below this many relevant postings the brief is directional

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function link(text, url, cls) {
  const a = el("a", text, cls);
  if (/^https:\/\//.test(url)) a.href = url; // never javascript: or other schemes
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}
async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail
      : "Enter a role and a place, for example \"Data Analyst, Bangalore\".");
  }
  return data;
}

// ---- progress ----
function setStep(step) {
  $("progress").hidden = false;
  const at = ORDER.indexOf(step);
  document.querySelectorAll("#steps li").forEach((li) => {
    const i = ORDER.indexOf(li.dataset.step);
    li.className = i < at ? "done" : i === at ? "now" : "";
  });
  $("status").textContent = MESSAGES[step] || "Working";
}
function showError(message) {
  $("progress").hidden = true;
  $("error").textContent = message;
  $("error").hidden = false;
  $("go").disabled = false;
}

async function poll(runId) {
  for (;;) {
    const run = await api(`/api/runs/${runId}`);
    if (run.status === "running") {
      setStep(STEP_OF[run.stage] || "understand");
    } else if (run.status === "needs_input") {
      return showQuestions(runId, run.questions);
    } else if (run.status === "needs_approval") {
      return showPlan(runId, run.plan);
    } else if (run.status === "done") {
      $("progress").hidden = true;
      $("go").disabled = false;
      return showBrief(run);
    } else {
      throw new Error(run.error || "The run failed. Try again in a minute.");
    }
    await new Promise((r) => setTimeout(r, 1200));
  }
}

// ---- clarifying questions ----
function showQuestions(runId, questions) {
  $("progress").hidden = true;
  const box = $("questions");
  box.replaceChildren();
  questions.forEach((q, i) => {
    const wrap = el("div", undefined, "q");
    const label = el("label", q);
    label.htmlFor = `a${i}`;
    const input = el("input");
    input.id = `a${i}`;
    input.maxLength = 200;
    wrap.append(label, input);
    box.append(wrap);
  });
  const form = $("ask");
  form.hidden = false;
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const answers = [...box.querySelectorAll("input")].map((i) => i.value.trim());
    form.hidden = true;
    setStep("understand");
    try {
      await api(`/api/runs/${runId}/answers`, { answers });
      await poll(runId);
    } catch (e) { showError(e.message); }
  };
  box.querySelector("input").focus();
}

// ---- plan review (optional) ----
function showPlan(runId, plan) {
  $("progress").hidden = true;
  const view = $("plan-view");
  view.replaceChildren();
  [["Job titles", plan.title_variants.join(", ")], ["Place", `${plan.where} (${plan.country.toUpperCase()})`],
   ["Posted within", `${plan.max_days_old} days`], ["Target", `about ${plan.target_postings} postings`]]
    .forEach(([k, v]) => view.append(el("dt", k), el("dd", v)));
  const form = $("plan");
  form.hidden = false;
  $("feedback").value = "";
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const feedback = $("feedback").value.trim();
    form.hidden = true;
    setStep("understand");
    try {
      await api(`/api/runs/${runId}/plan`, { feedback });
      await poll(runId);
    } catch (e) { showError(e.message); }
  };
  $("feedback").focus();
}

// ---- brief ----
const fmtFor = (cur) => new Intl.NumberFormat(cur === "INR" ? "en-IN" : "en-US", { maximumFractionDigits: 0 });

function bars(title, rows, label, { percent = false, green = false } = {}) {
  const box = el("div");
  box.append(el("h3", title));
  if (!rows.length) { box.append(el("p", "Not enough postings to show this.", "none")); return box; }
  const max = percent ? 100 : Math.max(...rows.map((r) => r.count));
  const ul = el("ul", undefined, green ? "bars green" : "bars");
  rows.forEach((r) => {
    const li = el("li"), row = el("div", undefined, "row");
    row.append(el("span", label(r)), el("b", percent ? `${r.count}%` : String(r.count)));
    const track = el("div", undefined, "track"), fill = el("div", undefined, "fill");
    fill.style.width = `${Math.max(3, (r.count / max) * 100)}%`;
    track.append(fill);
    li.append(row, track);
    ul.append(li);
  });
  box.append(ul);
  return box;
}

function kpi(value, label) {
  const d = el("div", undefined, "kpi");
  d.append(el("b", value), el("span", label));
  return d;
}

function rec(title, content, note) {
  const d = el("div", undefined, "rec");
  d.append(el("h4", title), content);
  if (note) d.append(el("small", note));
  return d;
}

function salaryRec(r, stat, cur) {
  if (!r.salary_band) {
    const samples = stat["pay.samples"] ? stat["pay.samples"].value : 0;
    return rec("Salary band", el("div", "Too few salaries", "big muted-big"),
      `Only ${samples} posting${samples === 1 ? "" : "s"} published a usable salary; a band needs at least 5.`);
  }
  const fmt = fmtFor(cur), band = r.salary_band, box = el("div");
  box.append(el("div", `${fmt.format(band.low)} to ${fmt.format(band.high)}`, "big"));
  const median = stat["pay.median"] && stat["pay.median"].value;
  if (median) {
    const top = band.high * 1.25, pos = (v) => Math.min(100, (v / top) * 100);
    const track = el("div", undefined, "range"), fill = el("div", undefined, "band"), mid = el("div", undefined, "med");
    fill.style.left = `${pos(band.low)}%`;
    fill.style.width = `${pos(band.high) - pos(band.low)}%`;
    mid.style.left = `${pos(median)}%`;
    track.append(fill, mid);
    box.append(track, el("div", `Median ${fmt.format(median)}`, "range-lab"));
  }
  return rec("Salary band", box, `${band.currency} a year, middle half of ${band.sample_size} postings that list pay.`);
}

function postingCard(p, cur) {
  const card = el("li", undefined, "card");
  card.append(link(p.title, p.url, "card-title"));
  const meta = el("p", undefined, "card-meta");
  meta.append(el("span", p.company || "Employer not named"));
  if (p.location) meta.append(el("span", p.location));
  card.append(meta);
  const foot = el("div", undefined, "card-foot");
  if (p.salary) {
    const f = fmtFor(cur), [lo, hi] = p.salary;
    foot.append(el("span", lo === hi ? f.format(lo) : `${f.format(lo)} to ${f.format(hi)}`, "pay"));
  }
  if (p.posted) foot.append(el("span", `Posted ${new Date(p.posted).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`, "date"));
  foot.append(link("Open posting", p.url, "open"));
  card.append(foot);
  return card;
}

function section(title, ...children) {
  const s = el("section", undefined, "block");
  s.append(el("h3", title, "section-title"), ...children);
  return s;
}

function showBrief(run) {
  const b = run.brief, out = $("brief"), n = b.run_notes;
  const stat = (run.stats && run.stats.stats) || {}, cur = (run.stats && run.stats.currency) || "USD";
  const fmt = fmtFor(cur);
  out.replaceChildren();

  // heading
  const head = el("div", undefined, "report-head"), title = el("div");
  title.append(el("h2", `${b.role}${b.location ? ", " + b.location : ""}`));
  title.append(el("p", b.no_data
    ? (n.unique_postings_fetched ? `${n.unique_postings_fetched} postings read from Adzuna, ${n.postings_relevant || "none"} matched the role` : "No postings could be analysed.")
    : `${n.postings_relevant} relevant postings out of ${n.unique_postings_fetched} read from Adzuna`));
  const dl = el("div", undefined, "dl");
  const file = (name, text, type) => {
    const a = el("a", name);
    a.href = URL.createObjectURL(new Blob([text], { type }));
    a.download = name;
    return a;
  };
  dl.append(file("brief.json", JSON.stringify(b, null, 2), "application/json"), file("brief.md", run.markdown, "text/markdown"));
  head.append(title, dl);
  out.append(head);

  if (b.no_data) {
    const v = el("div", undefined, "verdict none");
    const lead = el("div", undefined, "lead");
    lead.append(el("p", "No market data", "rating"), el("p", b.summary, "reason"));
    v.append(lead);
    out.append(v);
  } else {
    // verdict + headline numbers
    const kind = { "Favourable": "fav", "Competitive": "comp", "Hard to fill": "hard" }[b.outlook.rating];
    const v = el("div", undefined, `verdict ${kind}`), lead = el("div", undefined, "lead");
    lead.append(el("p", "Hiring outlook", "kicker"), el("p", b.outlook.rating, "rating"), el("p", b.outlook.reason, "reason"));
    const scale = el("div", undefined, "scale");
    ["Hard to fill", "Competitive", "Favourable"].forEach((x) => scale.append(el("span", x, x === b.outlook.rating ? "on" : "")));
    lead.append(scale);
    if (n.postings_relevant < LIMITED) {
      lead.append(el("p", `Based on only ${n.postings_relevant} relevant postings, so treat it as directional.`, "limited"));
    }
    const samples = stat["pay.samples"] ? stat["pay.samples"].value : 0;
    const kp = el("div", undefined, "kpis");
    kp.append(
      kpi(String(n.postings_relevant), "relevant postings"),
      kpi(String(stat["demand.distinct_employers"] ? stat["demand.distinct_employers"].value : 0), "employers hiring"),
      stat["pay.median"]
        ? kpi(fmt.format(stat["pay.median"].value), `median pay, ${cur} a year`)
        : kpi(String(samples), samples === 1 ? "posting lists a usable salary" : "postings list a usable salary"),
      kpi(`${Math.round((stat["pay.disclosure_share"] ? stat["pay.disclosure_share"].value : 0) * 100)}%`, "of postings show pay"),
    );
    v.append(lead, kp);
    out.append(v);

    // recommendations
    const r = b.recommendations, recs = el("div", undefined, "recs");
    const chips = el("div", undefined, "chips");
    r.top_skills.forEach((x) => chips.append(el("span", x)));
    recs.append(
      rec("Job title to advertise", el("div", r.job_title, "big"), "The most common title in matching postings."),
      salaryRec(r, stat, cur),
      rec("Skills to lead with", r.top_skills.length ? chips : el("div", "Too few skills named", "big muted-big"),
        r.top_skills.length ? "Named most often in the postings." : "Posting snippets rarely list skills for this role."),
    );
    out.append(section("Recommendations", recs));

    // charts
    const sk = stat["skills.top"] ? stat["skills.top"].value.filter((x) => x.count >= 2).slice(0, 6) : [];
    const em = stat["demand.top_employers"] ? stat["demand.top_employers"].value : [];
    const fresh = [];
    const s7 = stat["demand.recent_7d_share"], s30 = stat["demand.recent_30d_share"];
    if (s7) fresh.push({ label: "Last 7 days", count: Math.round(s7.value * 100) });
    if (s30 && s30.value < 0.99) fresh.push({ label: "Last 30 days", count: Math.round(s30.value * 100) });
    const charts = el("div", undefined, "charts");
    charts.append(
      bars("Skills named in postings", sk, (x) => x.skill),
      bars("Employers hiring most", em, (x) => x.employer, { green: true }),
      bars("Share of postings that are new", fresh, (x) => x.label, { percent: true }),
    );
    out.append(section("What the postings show", charts));

    // summary + findings
    const two = el("div", undefined, "two"), left = el("div"), right = el("div");
    left.append(el("h3", "Summary", "section-title"), el("p", b.summary, "summary"));
    right.append(el("h3", "Key findings", "section-title"));
    const list = el("ul", undefined, "findings");
    b.insights.forEach((i) => {
      const li = el("li");
      li.append(el("span", i.finding, "finding"));
      const conf = el("span", undefined, `conf ${i.confidence.toLowerCase()}`);
      conf.append(el("b", i.confidence), el("span", `${i.evidence_postings} postings`));
      li.append(conf);
      list.append(li);
    });
    right.append(list);
    two.append(left, right);
    const block = el("section", undefined, "block");
    block.append(two);
    out.append(block);

    // postings behind the brief
    if (run.postings && run.postings.length) {
      const cards = el("ul", undefined, "cards");
      run.postings.forEach((p) => cards.append(postingCard(p, cur)));
      out.append(section("Postings behind these findings", cards));
    }
  }

  // run notes
  const ul = el("ul", undefined, "notes");
  ul.append(el("li", `Adzuna lists ${n.adzuna_total_matches} matches. ${n.unique_postings_fetched} unique postings were read, `
    + `${n.postings_relevant} matched the role and ${n.salary_samples} published a usable salary.`));
  n.questions_and_answers.forEach((q) => ul.append(el("li", `Asked: "${q.question}" Answer: "${q.answer || "no preference"}".`)));
  n.assumptions.forEach((a) => ul.append(el("li", `Assumption: ${a}`)));
  n.warnings.forEach((w) => ul.append(el("li", w)));
  out.append(section("How this brief was made", ul), el("p", "Jobs data by Adzuna (adzuna.com).", "credit"));
  out.hidden = false;
  out.scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---- start ----
function userId() { // random, stays in this browser; lets the server remember your country between runs
  let id = localStorage.getItem("scout_user");
  if (!id) { id = crypto.randomUUID(); localStorage.setItem("scout_user", id); }
  return id;
}
$("start").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  document.body.classList.add("active");
  $("brief").hidden = true;
  $("ask").hidden = true;
  $("plan").hidden = true;
  $("error").hidden = true;
  $("go").disabled = true;
  setStep("understand");
  try {
    const { run_id } = await api("/api/runs", { request: $("request").value.trim(), review_plan: $("review").checked, user_id: userId() });
    await poll(run_id);
  } catch (e) { showError(e.message); }
});

document.querySelectorAll("[data-example]").forEach((b) => b.addEventListener("click", () => {
  $("request").value = b.dataset.example;
  $("request").focus();
}));
