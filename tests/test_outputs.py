import json
from datetime import UTC, datetime

from scout.brief import no_data_brief
from scout.models import HiringRequest
from scout.outputs import save_run, slugify


def test_slugify_is_safe():
    assert slugify("../../Data Analyst, Bangalore!") == "data-analyst-bangalore"
    assert slugify("???") == "run"


def test_save_run_writes_files_atomically(tmp_path):
    brief = no_data_brief(
        HiringRequest(role="X", location="Y", country="in"),
        notes=[],
        qa=[],
        plan=None,
        fetch_rounds=1,
        now=datetime.now(UTC),
    ).model_dump(mode="json")
    folder = save_run(brief, [], tmp_path, "Data Analyst, Bangalore")
    assert folder.parent == tmp_path
    assert json.loads((folder / "brief.json").read_text("utf-8"))["no_data"] is True
    assert "No market data available" in (folder / "brief.md").read_text("utf-8")
    assert (folder / "postings.json").exists() and (folder / "run.json").exists()
    assert not list(folder.glob("*.tmp"))
