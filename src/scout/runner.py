"""start / resume a run. Used by the CLI and the web app (docs/05-API-DESIGN.md section 5)."""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Literal

from langgraph.types import Command

from scout.adzuna import redact
from scout.config import MAX_REQUEST_CHARS, ConfigError

log = logging.getLogger(__name__)


@dataclass
class RunResult:
    status: Literal["needs_input", "needs_approval", "done", "error"]
    thread_id: str
    questions: list[str] = field(default_factory=list)
    plan: dict | None = None
    brief: dict | None = None
    state: dict | None = None
    error: str | None = None


class Runner:
    def __init__(self, graph):
        self.graph = graph

    @staticmethod
    def new_thread_id() -> str:
        return str(uuid.uuid4())  # always ours, never user input

    def start(
        self, request_text: str, *, thread_id: str | None = None, debug: bool = False, on_node=None,
        review_plan: bool = False, user_id: str | None = None,
    ) -> RunResult:  # fmt: skip
        thread_id = thread_id or self.new_thread_id()
        text = (request_text or "").strip()
        if not 3 <= len(text) <= MAX_REQUEST_CHARS:
            return RunResult(
                "error", thread_id, error=f"Please enter a request of 3 to {MAX_REQUEST_CHARS} characters."
            )
        state = {"raw_request": text, "review_plan": review_plan}
        if user_id:
            state["user_id"] = user_id
        return self._run(state, thread_id, debug, on_node)

    def resume(self, thread_id: str, answers, *, debug: bool = False, on_node=None) -> RunResult:
        return self._continue(thread_id, {"answers": answers}, debug, on_node)

    def approve(self, thread_id: str, feedback: str = "", *, debug: bool = False, on_node=None) -> RunResult:
        """Answer the plan pause: empty feedback approves the plan, text asks for a changed plan."""
        return self._continue(thread_id, {"feedback": feedback}, debug, on_node)

    def _continue(self, thread_id: str, payload: dict, debug: bool, on_node) -> RunResult:
        try:
            paused = bool(self.graph.get_state(self._config(thread_id)).next)
        except Exception as e:  # noqa: BLE001 - interfaces must never see a stack trace
            return self._fail(thread_id, e, debug)
        if not paused:
            return RunResult("error", thread_id, error="No paused run found for this thread.")
        return self._run(Command(resume=payload), thread_id, debug, on_node)

    @staticmethod
    def _config(thread_id: str, on_node=None) -> dict:
        configurable = {"thread_id": thread_id, **({"on_node": on_node} if on_node else {})}
        return {"configurable": configurable, "max_concurrency": 4}

    def _run(self, payload, thread_id: str, debug: bool, on_node=None) -> RunResult:
        try:
            out = self.graph.invoke(payload, self._config(thread_id, on_node))
        except Exception as e:  # noqa: BLE001
            return self._fail(thread_id, e, debug)
        if out.get("__interrupt__"):
            value = out["__interrupt__"][0].value
            if "plan" in value:
                return RunResult("needs_approval", thread_id, plan=value["plan"])
            return RunResult("needs_input", thread_id, questions=value["questions"])
        return RunResult("done", thread_id, brief=out.get("brief"), state=out)

    @staticmethod
    def _fail(thread_id: str, e: Exception, debug: bool) -> RunResult:
        log.error("run failed: %s", redact(repr(e)), exc_info=debug)
        if isinstance(e, ConfigError):
            return RunResult("error", thread_id, error=str(e))
        return RunResult("error", thread_id, error="The run failed. Run again with --debug for details.")
