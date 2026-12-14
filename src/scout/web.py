"""Web app: a small JSON API plus the static page in web/ (docs/08-DEPLOYMENT.md)."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from scout.brief import to_markdown
from scout.config import MAX_REQUEST_CHARS
from scout.models import MarketBrief
from scout.runner import Runner

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
MAX_RUNNING = 3
MAX_KEPT = 100
CSP = "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'"


class NewRun(BaseModel):
    request: str = Field(min_length=3, max_length=MAX_REQUEST_CHARS)
    review_plan: bool = False
    user_id: str | None = Field(default=None, max_length=64, pattern=r"^[\w-]+$")  # random id from the browser


class PlanReply(BaseModel):
    feedback: str = Field(default="", max_length=300)


class Answers(BaseModel):
    answers: list[str] = Field(max_length=3)


def sample_postings(brief: dict, postings: list, limit: int = 6) -> list[dict]:
    """The postings behind the findings, for the evidence cards. Only https links are passed on."""
    by_id = {p.id: p for p in postings}
    ids = dict.fromkeys(i for ins in brief.get("insights", []) for i in ins["evidence_posting_ids"])
    cards = []
    for i in ids:
        p = by_id.get(i)
        if p is None or not p.url.startswith("https://"):
            continue
        pay = None
        if p.salary_min and not p.salary_is_predicted:
            pay = [p.salary_min, p.salary_max or p.salary_min]
        cards.append({
            "title": p.title, "company": p.company, "location": p.location, "url": p.url,
            "posted": p.created.date().isoformat() if p.created else None, "salary": pay,
        })  # fmt: skip
        if len(cards) == limit:
            break
    return cards


def create_app(runner: Runner) -> FastAPI:
    app = FastAPI(title="Talent Market Scout", docs_url=None, redoc_url=None)
    pool = ThreadPoolExecutor(max_workers=MAX_RUNNING)
    runs: dict[str, dict] = {}
    lock = threading.Lock()

    def execute(run_id: str, call):
        def on_node(name: str):
            runs[run_id]["stage"] = name

        result = call(on_node)
        view = {"status": result.status, "stage": "", "questions": result.questions, "plan": result.plan,
                "error": result.error}  # fmt: skip
        if result.status == "done":
            postings = (result.state or {}).get("postings", [])
            view["brief"] = result.brief
            stats = (result.state or {}).get("stats")
            view["postings"] = sample_postings(result.brief, postings)
            view["stats"] = stats.model_dump(mode="json") if stats else None
            view["markdown"] = to_markdown(MarketBrief.model_validate(result.brief), postings)
        with lock:
            runs[run_id].update(view)
            finished = [k for k, r in runs.items() if r["status"] in ("done", "error")]
            for k in finished[:-MAX_KEPT]:  # ponytail: in-memory views, MongoDB keeps the checkpoints
                runs.pop(k, None)

    def submit(run_id: str, call):
        runs[run_id].update(status="running", stage="")
        pool.submit(execute, run_id, call)

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/api/runs", status_code=202)
    def create_run(body: NewRun):
        with lock:
            if sum(r["status"] == "running" for r in runs.values()) >= MAX_RUNNING:
                raise HTTPException(429, "Busy. Please try again in a minute.")
            run_id = runner.new_thread_id()
            runs[run_id] = {"status": "running"}
        submit(run_id, lambda cb: runner.start(
            body.request, thread_id=run_id, on_node=cb,
            review_plan=body.review_plan, user_id=body.user_id))  # fmt: skip
        return {"run_id": run_id}

    @app.post("/api/runs/{run_id}/answers", status_code=202)
    def answer(run_id: str, body: Answers):
        with lock:
            run = runs.get(run_id)
            if run is None:
                raise HTTPException(404, "Unknown run.")
            if run["status"] != "needs_input":
                raise HTTPException(409, "This run is not waiting for answers.")
            run["status"] = "running"
        submit(run_id, lambda cb: runner.resume(run_id, body.answers, on_node=cb))
        return {"run_id": run_id}

    @app.post("/api/runs/{run_id}/plan", status_code=202)
    def reply_to_plan(run_id: str, body: PlanReply):
        with lock:
            run = runs.get(run_id)
            if run is None:
                raise HTTPException(404, "Unknown run.")
            if run["status"] != "needs_approval":
                raise HTTPException(409, "This run is not waiting for a plan review.")
            run["status"] = "running"
        submit(run_id, lambda cb: runner.approve(run_id, body.feedback, on_node=cb))
        return {"run_id": run_id}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        run = runs.get(run_id)
        if run is None:
            raise HTTPException(404, "Unknown run.")
        return run

    @app.get("/healthz")
    def health():
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/", StaticFiles(directory=WEB_DIR), name="static")
    return app
