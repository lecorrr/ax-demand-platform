"""The documents beside what they describe: links, commands, settings, runbook, versions."""

import re
import shlex
from pathlib import Path

import duckdb
import pytest
from known_answer import LAST_SNAPSHOT, tables_with
from support import Chain, project_file

from axdemand.cli import _parser
from axdemand.config import PREFIX, READ_ELSEWHERE, Settings
from axdemand.datasets import Provenance, PublishedDataset
from axdemand.nights import landing_moment
from axdemand.quality.steps import STEPS

PAGES = sorted([*project_file().glob("*.md"), *project_file("docs").rglob("*.md")])
SETTINGS = {PREFIX + name.upper() for name in Settings.model_fields}
# What stands for a value in a command, and a value that would do.
EXAMPLES = {
    "STORE": "ST-S001",
    "ITEM": "AUD-00001",
    "DAY": "2026-11-08",
    "NUMBER": "1",
    "VERSION": "1",
}
AXD = re.compile(r"^(?:uv run |docker compose run --rm )?axd (.+)$")


def text_of(*parts: str) -> str:
    return project_file(*parts).read_text(encoding="utf-8")


def typed_in(page: Path) -> list[str]:
    """The lines of the blocks that are meant to be typed."""
    blocks = re.findall(r"^```bash\n(.*?)^```", page.read_text("utf-8"), re.DOTALL | re.MULTILINE)
    lines = [line.partition(" # ")[0].strip() for block in blocks for line in block.splitlines()]
    return [line for line in lines if line]


def named_in(page: Path) -> list[str]:
    """What stands between two backticks in the text."""
    text = re.sub(r"^```.*?^```", "", page.read_text("utf-8"), flags=re.DOTALL | re.MULTILINE)
    return re.findall(r"`([^`\n]+)`", text)


def anchors_of(page: Path) -> set[str]:
    """The names GitHub gives the headings of a page."""
    headings = re.findall(r"^#+ (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_every_link_inside_the_project_leads_somewhere(page: Path) -> None:
    broken = []
    for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
        if link.startswith(("http://", "https://")):
            continue
        name, _, anchor = link.partition("#")
        target = page.parent / name if name else page
        if not target.exists() or (anchor and anchor not in anchors_of(target)):
            broken.append(link)
    assert broken == []


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_every_file_a_page_names_is_there(page: Path) -> None:
    folders = ("src/", "tests/", "docs/", "warehouse/", ".github/")
    named = [name for name in named_in(page) if name.startswith(folders) and " " not in name]
    assert [name for name in named if not project_file(name.partition("#")[0]).exists()] == []


def refusal(command: str, capsys: pytest.CaptureFixture[str]) -> str:
    """What `axd` or `make` says against a command; empty when it would do."""
    if command.startswith("make "):
        targets = re.findall(r"^([a-z-]+):", text_of("Makefile"), re.MULTILINE)
        goals = [word for word in shlex.split(command)[1:] if "=" not in word]
        return ", ".join(f"no target {goal}" for goal in goals if goal not in targets)
    found = AXD.match(command)
    if found is None:
        return ""
    try:
        _parser().parse_args([EXAMPLES.get(word, word) for word in shlex.split(found[1])])
    except SystemExit:
        return capsys.readouterr().err
    return ""


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_every_command_in_a_page_can_be_typed(
    page: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = {command: refusal(command, capsys) for command in typed_in(page) + named_in(page)}
    # In the text a command may go by its name, without the values it needs.
    names = {command for command in named_in(page) if "are required" in refused[command]}
    wrong = {command: said for command, said in refused.items() if said and command not in names}
    assert wrong == {}


def test_every_command_the_code_names_can_be_typed(capsys: pytest.CaptureFixture[str]) -> None:
    """An error often ends with what to run next."""
    code = "\n".join(path.read_text("utf-8") for path in project_file("src").rglob("*.py"))
    refused = {command: refusal(command, capsys) for command in re.findall(r"`(axd [^`]+)`", code)}
    assert refused
    assert {command: said for command, said in refused.items() if said} == {}


def test_make_explains_every_target_it_has() -> None:
    makefile = text_of("Makefile")
    targets = set(re.findall(r"^([a-z-]+):", makefile, re.MULTILINE)) - {"help"}
    explained = re.findall(r'^\t@echo "([a-z, -]+?)  ', makefile, re.MULTILINE)
    assert {name for line in explained for name in line.split(", ")} == targets


def test_every_trouble_has_its_section_in_the_runbook(built: Chain) -> None:
    """And every section belongs to a trouble that can happen."""
    sections = set(re.findall(r"^### (.+)$", text_of("docs", "runbook.md"), re.MULTILINE))
    checks = built.platform.warehouse.manifest["nodes"].values()
    named = {node["config"].get("meta", {}).get("runbook") for node in checks} - {None}
    # The two that warehouse.py names itself.
    assert sections == named | {step.runbook for step in STEPS} | {
        "model-failed", "model-rule-broken",
    }  # fmt: skip


def test_every_setting_is_in_the_example_and_nothing_else() -> None:
    example = re.findall(r"^#([A-Z_]+)=", text_of(".env.example"), re.MULTILINE)
    in_docker = set(re.findall(r"\$\{([A-Z_]+)", text_of("compose.yaml"))) - {"COMMIT"}
    assert len(example) == len(set(example))
    assert set(example) == SETTINGS | in_docker


def test_every_variable_a_page_names_exists_and_the_others_are_explained_somewhere() -> None:
    everything = "\n".join(page.read_text(encoding="utf-8") for page in PAGES)
    named = set(re.findall(r"\bAXD_[A-Z_]+[A-Z]\b", everything))
    assert named - SETTINGS - READ_ELSEWHERE == set()
    assert {name for name in READ_ELSEWHERE if name not in everything} == set()


def test_the_changelog_begins_with_this_version(capsys: pytest.CaptureFixture[str]) -> None:
    newest = re.findall(
        r"^## ([\d.]+(?:a\d+)?) \([\d-]+\)$", text_of("CHANGELOG.md"), re.MULTILINE
    )[0]
    with pytest.raises(SystemExit):
        _parser().parse_args(["--version"])
    assert capsys.readouterr().out == f"{newest}\n"


def test_the_image_and_the_pipeline_use_the_same_versions() -> None:
    dockerfile, pipeline = text_of("Dockerfile"), text_of(".github", "workflows", "ci.yml")
    (uv,) = re.findall(r"astral-sh/uv:([\d.]+)@", dockerfile)
    assert re.findall(r'UV_VERSION: "([\d.]+)"', pipeline) == [uv]
    assert set(re.findall(r"FROM python:([\d.]+)-", dockerfile)) == {
        text_of(".python-version").strip()
    }


def test_the_mlflow_server_is_not_older_than_its_client() -> None:
    """It may not know yet what a newer client asks for."""
    (server,) = re.findall(r"mlflow/mlflow:v(\d+)\.(\d+)", text_of("compose.yaml"))
    (client,) = re.findall(r'name = "mlflow-skinny"\nversion = "(\d+)\.(\d+)', text_of("uv.lock"))
    assert tuple(map(int, server)) >= tuple(map(int, client))


def test_make_down_stops_every_service() -> None:
    down = text_of("Makefile").split("\ndown:\n")[1]
    # Compose leaves out what is in a profile that nobody names. What `tools` runs ends by itself.
    profiles = set(re.findall(r"profiles: \[(\w+)\]", text_of("compose.yaml"))) - {"tools"}
    assert set(re.findall(r"--profile (\w+)", down)) == profiles


def test_every_image_is_pinned_by_its_digest() -> None:
    images = re.findall(r"^\s*image: (?!ax-demand-platform)(\S+)$", text_of("compose.yaml"), re.M)
    images += re.findall(r"^FROM (\S+)", text_of("Dockerfile"), re.MULTILINE)
    assert len(images) == 7
    assert [image for image in images if not re.search(r"@sha256:[0-9a-f]{64}$", image)] == []


def test_the_guide_enables_what_terraform_uses() -> None:
    """By hand and before the first plan, since Terraform cannot switch on what it needs to run."""
    services = r"\b[a-z]+\.googleapis\.com\b"
    everything = re.findall(services, text_of("infra", "project.tf"))
    guide = text_of("docs", "google-cloud.md")
    for_a_new_project, for_an_older_one = (
        re.findall(services, command) for command in re.findall("gcloud services enable .*", guide)
    )
    assert for_a_new_project == everything
    assert set(for_an_older_one) < set(everything)


def test_the_example_for_data_science_runs(tmp_path: Path) -> None:
    """On a published dataset, and with no week of a series twice."""
    dataset = PublishedDataset(tmp_path, "forecast_dataset", 1)
    dataset.publish(LAST_SNAPSHOT, tables_with(1.0), Provenance(landing_moment(LAST_SNAPSHOT), {}))
    (example,) = re.findall(r"```sql\n(.*?)```", text_of("docs", "forecast-dataset.md"), re.DOTALL)
    with duckdb.connect() as connection:
        connection.execute(f"set file_search_path = '{dataset.folder_of(LAST_SNAPSHOT)}'")
        rows = connection.sql(example)
        keys = rows.aggregate("count(*), count(distinct (as_of, location_id, item_id, week_start))")
        ((count, distinct),) = keys.fetchall()
    assert (count > 1000, distinct) == (True, count)
