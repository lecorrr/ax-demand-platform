"""The catalogue: the rules every model keeps, the published contract, and the page people read.

One fact, one grain, one owner. The rules are checked against dbt's own description of the project,
so a model that breaks one fails `make check` before anybody reviews it.
"""

import json
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from axdemand.errors import CatalogueError

GRAIN_TEST = "one_row_per"


@dataclass(frozen=True)
class CatalogueColumn:
    """A column as the model's contract describes it."""

    name: str
    data_type: str
    description: str


@dataclass(frozen=True)
class Model:
    """A model that others may read: a fact, a dimension or a published feature table."""

    name: str
    description: str
    owner: str
    access: str
    has_contract: bool
    fact: str
    grain: tuple[str, ...]
    measures: tuple[str, ...]
    columns: tuple[CatalogueColumn, ...]
    tested_grains: tuple[tuple[str, ...], ...]
    never_null: frozenset[str]
    checks: tuple[str, ...]
    read_by: tuple[str, ...]


def shared_models(manifest: dict[str, Any]) -> list[Model]:
    """Every model of the project that is not private or staging, in the order of its layers."""
    nodes = [
        node
        for node in manifest["nodes"].values()
        if node["resource_type"] == "model"
        and node["config"]["access"] != "private"
        and node["fqn"][1] != "staging"
    ]
    tests = _tests_by_model(manifest)
    readers = _readers_by_model(manifest)
    order = {"facts": 0, "features": 1}
    nodes.sort(key=lambda node: (order.get(node["fqn"][1], 2), node["name"]))
    return [_model(node, tests[node["unique_id"]], readers[node["unique_id"]]) for node in nodes]


def _tests_by_model(manifest: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found = defaultdict(list)
    for node in manifest["nodes"].values():
        if node["resource_type"] == "test":
            for parent in node["depends_on"]["nodes"]:
                found[parent].append(node)
    return found


def _readers_by_model(manifest: dict[str, Any]) -> dict[str, list[str]]:
    found = defaultdict(list)
    for exposure in manifest["exposures"].values():
        for parent in exposure["depends_on"]["nodes"]:
            found[parent].append(exposure["label"] or exposure["name"])
    return found


def _model(node: dict[str, Any], tests: list[dict[str, Any]], readers: list[str]) -> Model:
    config = node["config"]
    meta = config.get("meta", {})
    generic = [test["test_metadata"] for test in tests if test.get("test_metadata")]
    return Model(
        name=node["name"],
        description=" ".join(node["description"].split()),
        owner=config.get("group") or "",
        access=config["access"],
        has_contract=bool(config["contract"]["enforced"]),
        fact=str(meta.get("fact", "")),
        grain=tuple(meta.get("grain", ())),
        measures=tuple(meta.get("measures", ())),
        columns=tuple(
            CatalogueColumn(
                column["name"], column["data_type"] or "", " ".join(column["description"].split())
            )
            for column in node["columns"].values()
        ),
        tested_grains=tuple(
            tuple(test["kwargs"]["columns"]) for test in generic if test["name"] == GRAIN_TEST
        ),
        never_null=frozenset(
            test["kwargs"]["column_name"] for test in generic if test["name"] == "not_null"
        ),
        checks=tuple(sorted(test["name"] for test in tests if not test.get("test_metadata"))),
        read_by=tuple(sorted(readers)),
    )


def broken_rules(models: list[Model], owners: Iterable[str]) -> list[str]:
    """What is wrong with the models, one sentence each. Empty when every rule is kept."""
    return [
        *(problem for model in models for problem in _problems_of(model, set(owners))),
        *_shared_twice("fact", {model.name: [model.fact] for model in models if model.fact}),
        *_shared_twice("measure", {model.name: list(model.measures) for model in models}),
    ]


def _problems_of(model: Model, owners: set[str]) -> Iterator[str]:
    if model.owner not in owners:
        yield f"{model.name} has no owner: set `group` to one of {', '.join(sorted(owners))}"
    if not model.has_contract:
        yield f"{model.name} has no enforced contract"
    if not model.description:
        yield f"{model.name} has no description"
    if model.name.startswith("fct_") and not model.fact:
        yield f"{model.name} does not name its fact: set `meta.fact`"
    yield from _problems_of_grain(model)
    names = {column.name for column in model.columns}
    for missing in sorted({*model.grain, *model.measures} - names):
        yield f"{model.name}: `{missing}` is in its grain or measures and is not a column"
    for described in model.columns:
        if not described.description or not described.data_type:
            yield f"{model.name}.{described.name} needs a type and a description"


def _problems_of_grain(model: Model) -> Iterator[str]:
    if not model.grain:
        yield f"{model.name} does not say what one row is: set `meta.grain`"
    elif sorted(model.grain) not in [sorted(tested) for tested in model.tested_grains]:
        yield f"{model.name}: no `{GRAIN_TEST}` test on its grain ({', '.join(model.grain)})"
    for column in model.grain:
        if column not in model.never_null:
            yield f"{model.name}.{column} is part of the grain and has no not_null test"


def _shared_twice(kind: str, named: dict[str, list[str]]) -> Iterator[str]:
    """Names that more than one model claims."""
    homes = defaultdict(list)
    for model, names in named.items():
        for name in names:
            homes[name].append(model)
    for name, models in sorted(homes.items()):
        if len(models) > 1:
            yield f"the {kind} `{name}` has more than one home: {', '.join(sorted(models))}"


# The published contract -----------------------------------------------------------------------


@dataclass(frozen=True)
class DatasetContract:
    """What data science was promised: the version, and the tables with their columns and types."""

    version: int
    tables: dict[str, dict[str, str]]

    @classmethod
    def load(cls, path: Path) -> "DatasetContract":
        """The contract as it was last agreed."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return cls(version=int(raw["version"]), tables=dict(raw["tables"]))
        except (OSError, ValueError, KeyError) as error:
            raise CatalogueError(f"{path}: not a readable contract") from error

    def save(self, path: Path) -> None:
        """Write the contract down, one column a line, so that a review sees what changes."""
        text = json.dumps({"version": self.version, "tables": self.tables}, indent=2)
        path.write_text(text + "\n", encoding="utf-8")


def published_tables(models: list[Model]) -> dict[str, dict[str, str]]:
    """The tables data science reads, as the project describes them now."""
    return {
        model.name: {column.name: column.data_type for column in model.columns}
        for model in models
        if model.access == "public"
    }


def breaking_changes(agreed: DatasetContract, tables: dict[str, dict[str, str]]) -> list[str]:
    """What would break somebody who reads the dataset by its contract. New columns do not."""
    problems = []
    for name, columns in agreed.tables.items():
        if name not in tables:
            problems.append(f"{name} is gone")
            continue
        for column, data_type in columns.items():
            present = tables[name].get(column)
            if present is None:
                problems.append(f"{name}.{column} is gone")
            elif present != data_type:
                problems.append(f"{name}.{column} was {data_type} and is now {present}")
    return problems


# The page --------------------------------------------------------------------------------------


def catalogue_page(models: list[Model], manifest: dict[str, Any], version: int) -> str:
    """The catalogue as Markdown."""
    groups = {group["name"]: group["owner"] for group in manifest["groups"].values()}
    lines = [
        "# Catalogue",
        "",
        "Written by `axd catalogue write` from the dbt project. Change the project, not this page.",
        "",
        f"The dataset for data science is at version {version} of its contract"
        " (`warehouse/contracts/forecast_dataset.json`).",
        "",
        "| Model | One row is | Owner |",
        "| ----- | ---------- | ----- |",
    ]
    for model in models:
        owner = groups[model.owner]["name"]
        lines.append(f"| [{model.name}](#{model.name}) | {', '.join(model.grain)} | {owner} |")
    for model in models:
        owner = groups[model.owner]
        lines += ["", f"## {model.name}", "", model.description, ""]
        lines.append(f"- One row is: {', '.join(model.grain)}")
        lines.append(f"- Owner: {owner['name']}, {owner['email']}")
        if model.measures:
            lines.append(f"- Measures defined here and nowhere else: {', '.join(model.measures)}")
        if model.checks:
            lines.append(f"- Checks: {', '.join(model.checks)}")
        if model.read_by:
            lines.append(f"- Read by: {', '.join(model.read_by)}")
        lines += ["", "| Column | Type | Meaning |", "| ------ | ---- | ------- |"]
        lines += [
            f"| {column.name} | {column.data_type} | {column.description} |"
            for column in model.columns
        ]
    return "\n".join(lines) + "\n"


# What the commands do --------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogueFiles:
    """Where the agreed contract and the page are kept in the repository."""

    contract: Path
    page: Path


def check_catalogue(manifest: dict[str, Any], files: CatalogueFiles) -> None:
    """Raise CatalogueError with every rule that is broken and every file that is out of date."""
    models = shared_models(manifest)
    owners = [group["name"] for group in manifest["groups"].values()]
    agreed = DatasetContract.load(files.contract)
    tables = published_tables(models)
    problems = broken_rules(models, owners)
    broken = breaking_changes(agreed, tables)
    problems += [f"the published contract would break: {change}" for change in broken]
    if not problems and tables != agreed.tables:
        problems.append("the published contract has new columns: run `axd catalogue write`")
    if not problems:
        page = files.page.read_text(encoding="utf-8") if files.page.is_file() else ""
        if page != catalogue_page(models, manifest, agreed.version):
            problems.append(f"{files.page.name} is out of date: run `axd catalogue write`")
    if problems:
        raise CatalogueError("\n".join(problems))


def write_catalogue(
    manifest: dict[str, Any], files: CatalogueFiles, *, new_version: bool = False
) -> int:
    """Bring the page and the agreed contract up to date. Returns the version of the contract.

    A change that would break readers is refused, unless a new version is asked for.
    """
    models = shared_models(manifest)
    problems = broken_rules(models, [group["name"] for group in manifest["groups"].values()])
    if problems:
        raise CatalogueError("\n".join(problems))
    tables = published_tables(models)
    version = 1
    if files.contract.is_file():
        agreed = DatasetContract.load(files.contract)
        broken = breaking_changes(agreed, tables)
        if broken and not new_version:
            raise CatalogueError(
                "this would break whoever reads the dataset: " + "; ".join(broken)
                + ". Keep the columns, or publish a new version with `axd catalogue write"
                " --new-version` (docs/changing-models.md)."
            )  # fmt: skip
        version = agreed.version + int(new_version)
    files.contract.parent.mkdir(parents=True, exist_ok=True)
    DatasetContract(version, tables).save(files.contract)
    files.page.write_text(catalogue_page(models, manifest, version), encoding="utf-8")
    return version
