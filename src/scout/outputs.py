"""Write a finished run to disk: brief.json, brief.md, postings.json."""

import json
import os
import re
from pathlib import Path

from scout.brief import to_markdown
from scout.models import MarketBrief, Posting


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "run"


def _write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)  # atomic: a reader never sees half a file


def save_run(brief: dict, postings: list[Posting], out_dir: Path, request_text: str, thread_id: str = "") -> Path:
    folder = Path(out_dir) / slugify(request_text)
    folder.mkdir(parents=True, exist_ok=True)
    model = MarketBrief.model_validate(brief)
    _write(folder / "brief.json", model.model_dump_json(indent=2))
    _write(folder / "brief.md", to_markdown(model, postings))
    run = {"schema_version": "1.0", "thread_id": thread_id, **model.run_notes.model_dump(mode="json")}
    _write(folder / "run.json", json.dumps(run, indent=2))
    _write(folder / "postings.json", json.dumps([p.model_dump(mode="json") for p in postings], indent=2))
    return folder
