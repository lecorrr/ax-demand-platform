"""The documents beside what they describe: links and settings."""

import re
from pathlib import Path

import pytest
from support import project_file

from axdemand.config import PREFIX, Settings

PAGES = sorted([*project_file().glob("*.md"), *project_file("docs").rglob("*.md")])
SETTINGS = {PREFIX + name.upper() for name in Settings.model_fields}


def text_of(*parts: str) -> str:
    return project_file(*parts).read_text(encoding="utf-8")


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


def test_make_explains_every_target_it_has() -> None:
    makefile = text_of("Makefile")
    targets = set(re.findall(r"^([a-z-]+):", makefile, re.MULTILINE)) - {"help"}
    explained = re.findall(r'^\t@echo "([a-z, -]+?)  ', makefile, re.MULTILINE)
    assert {name for line in explained for name in line.split(", ")} == targets


def test_every_setting_is_in_the_example_and_nothing_else() -> None:
    example = re.findall(r"^#([A-Z_]+)=", text_of(".env.example"), re.MULTILINE)
    in_docker = set(re.findall(r"\$\{([A-Z_]+)", text_of("compose.yaml"))) - {"COMMIT"}
    assert len(example) == len(set(example))
    assert set(example) == SETTINGS | in_docker


def test_the_mlflow_server_is_not_older_than_its_client() -> None:
    """It may not know yet what a newer client asks for."""
    (server,) = re.findall(r"mlflow/mlflow:v(\d+)\.(\d+)", text_of("compose.yaml"))
    (client,) = re.findall(r'name = "mlflow-skinny"\nversion = "(\d+)\.(\d+)', text_of("uv.lock"))
    assert tuple(map(int, server)) >= tuple(map(int, client))
