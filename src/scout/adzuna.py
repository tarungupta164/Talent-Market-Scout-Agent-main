"""Adzuna client and the search_jobs tool (docs/05-API-DESIGN.md sections 3 and 4)."""

import re
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool, tool
from pydantic import BaseModel
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_none

from scout.config import (
    DESCRIPTION_CHARS,
    HTTP_MAX_RETRIES,
    HTTP_TIMEOUT_SECONDS,
    MAX_API_REQUESTS_PER_RUN,
    MAX_PAGES_PER_CALL,
    MIN_SECONDS_BETWEEN_REQUESTS,
    RESULTS_PER_PAGE,
    ConfigError,
)
from scout.models import Note, Posting, SearchArtifact

BASE_URL = "https://api.adzuna.com/v1/api/jobs"
SUPPORTED_COUNTRIES = {
    "at", "au", "be", "br", "ca", "ch", "de", "es", "fr", "gb", "in", "it", "mx", "nl", "nz", "pl", "sg", "us", "za",
}  # fmt: skip


class JobsApiError(Exception):
    """The jobs service failed in a way the run can continue after."""


class _Retryable(Exception):
    def __init__(self, status: int | None, retry_after: float = 0):
        super().__init__(f"retryable status {status}")
        self.retry_after = retry_after


def redact(text: str) -> str:
    return re.sub(r"(app_id|app_key)=[^&\s]+", r"\1=***", text)


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{8,}\d")
_URL = re.compile(r"https?://\S+")
_TAG = re.compile(r"<[^>]+>")


def clean_text(text: str | None) -> str:
    """Strip HTML, mask personal contact details and links, defuse our own prompt tags, truncate."""
    text = _TAG.sub(" ", text or "")
    text = _EMAIL.sub("[email]", text)
    text = _URL.sub("[link]", text)
    text = _PHONE.sub("[phone]", text)
    return re.sub(r"\s+", " ", text).strip()[:DESCRIPTION_CHARS]


def _flag(value) -> bool:
    return str(value).strip().lower() in {"1", "true"}


def _date(value: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    d = d if d.tzinfo else d.replace(tzinfo=UTC)
    return None if d > datetime.now(UTC) + timedelta(days=1) else d


def parse_result(raw: dict, query: str) -> Posting | None:
    if not raw.get("id") or not (raw.get("title") or "").strip():
        return None
    return Posting(
        id=str(raw["id"]),
        title=clean_text(raw["title"]),
        company=clean_text((raw.get("company") or {}).get("display_name")) or None,
        location=clean_text((raw.get("location") or {}).get("display_name")) or None,
        created=_date(raw.get("created")),
        description=clean_text(raw.get("description")),
        salary_min=raw.get("salary_min"),
        salary_max=raw.get("salary_max"),
        salary_is_predicted=_flag(raw.get("salary_is_predicted")),
        contract_time=raw.get("contract_time"),
        url=raw.get("redirect_url") or "",
        query=query,
    )


class AdzunaPage(BaseModel):
    postings: list[Posting]
    total_count: int


class AdzunaClient:
    def __init__(
        self,
        app_id: str,
        app_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        min_interval: float = MIN_SECONDS_BETWEEN_REQUESTS,
        retry_wait: float = 2.0,
        max_requests: int = MAX_API_REQUESTS_PER_RUN,
    ):
        self._id, self._key = app_id, app_key
        self._http = httpx.Client(timeout=HTTP_TIMEOUT_SECONDS, transport=transport)
        self._min_interval, self._retry_wait, self._max_requests = min_interval, retry_wait, max_requests
        self._lock = threading.Lock()
        self._last = 0.0
        self.requests: dict[str, int] = {}  # per run
        self.cache: dict[tuple, tuple] = {}

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last + self._min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def _wait(self, state) -> float:
        exc = state.outcome.exception()
        hinted = getattr(exc, "retry_after", 0)
        return min(hinted or self._retry_wait * (2 ** (state.attempt_number - 1)), 30) if self._retry_wait else 0

    def search(self, what: str, where: str, country: str, max_days_old: int, page: int) -> AdzunaPage:
        @retry(
            retry=retry_if_exception(lambda e: isinstance(e, _Retryable | httpx.TransportError)),
            stop=stop_after_attempt(HTTP_MAX_RETRIES + 1),
            wait=self._wait if self._retry_wait else wait_none(),
            reraise=True,
        )
        def attempt() -> httpx.Response:
            self._throttle()
            resp = self._http.get(
                f"{BASE_URL}/{country}/search/{page}",
                params={
                    "app_id": self._id, "app_key": self._key, "what": what, "where": where,
                    "results_per_page": RESULTS_PER_PAGE, "max_days_old": max_days_old,
                    "content-type": "application/json",
                },
            )  # fmt: skip
            if resp.status_code in (401, 403):
                raise ConfigError("The Adzuna keys were rejected. Check ADZUNA_APP_ID and ADZUNA_APP_KEY.")
            if resp.status_code == 429 or resp.status_code >= 500:
                after = resp.headers.get("Retry-After", "")
                raise _Retryable(resp.status_code, float(after) if after.isdigit() else 0)
            if resp.status_code >= 400:
                raise JobsApiError(f"The jobs service rejected the query (HTTP {resp.status_code}).")
            return resp

        try:
            resp = attempt()
        except _Retryable as e:
            raise JobsApiError("The jobs service is busy or down.") from e
        try:
            data = resp.json()
            results = data["results"]
            total = int(data.get("count", len(results)))
        except (ValueError, KeyError, TypeError) as e:
            raise JobsApiError("The jobs service returned unreadable data.") from e
        postings = [p for r in results if (p := parse_result(r, what))]
        return AdzunaPage(postings=postings, total_count=total)


def make_search_tool(client: AdzunaClient) -> StructuredTool:
    """Build the search_jobs tool the fetch model is allowed to call."""

    @tool("search_jobs", response_format="content_and_artifact")
    def search_jobs(
        what: str,
        where: str,
        country: str,
        max_days_old: int = 30,
        config: RunnableConfig = None,  # noqa: RUF013
    ) -> tuple[str, SearchArtifact]:
        """Search real job postings. what: job title; where: city or region; country: Adzuna code such as in, us, gb;
        max_days_old: only postings newer than this (1-90)."""
        run = ((config or {}).get("configurable") or {}).get("thread_id", "default")
        country = country.lower().strip()
        days = max(1, min(int(max_days_old), 90))
        if country not in SUPPORTED_COUNTRIES:
            return f"Country '{country}' is not supported by the jobs service.", SearchArtifact()
        key = (run, what.lower().strip(), where.lower().strip(), country, days)
        if key in client.cache:
            return client.cache[key]
        postings, total, notes = [], 0, []
        for page in range(1, MAX_PAGES_PER_CALL + 1):
            if client.requests.get(run, 0) >= client._max_requests:
                return "Search budget used up. Stop searching and finish.", SearchArtifact(postings=postings)
            client.requests[run] = client.requests.get(run, 0) + 1
            try:
                got = client.search(what, where, country, days, page)
            except (JobsApiError, httpx.HTTPError) as e:
                notes.append(Note(kind="api_error", node="tools", text=redact(str(e))))
                if not postings:
                    summary = f"Search failed: {notes[-1].text} {len(postings)} postings fetched."
                    return summary, SearchArtifact(notes=notes)
                break
            postings += got.postings
            total = got.total_count
            if len(got.postings) < RESULTS_PER_PAGE:
                break
        out = (
            f"Found {total} matching postings in total; fetched {len(postings)}.",
            SearchArtifact(postings=postings, notes=notes, total_count=total),
        )
        client.cache[key] = out
        return out

    return search_jobs
