"""The catalogue: the rules every model keeps, and the published contract.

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
    order = {"facts": 0, "features": 1}
    nodes.sort(key=lambda node: (order.get(node["fqn"][1], 2), node["name"]))
    return [_model(node, tests[node["unique_id"]]) for node in nodes]


def _tests_by_model(manifest: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found = defaultdict(list)
    for node in manifest["nodes"].values():
        if node["resource_type"] == "test":
            for parent in node["depends_on"]["nodes"]:
                found[parent].append(node)
    return found


def _model(node: dict[str, Any], tests: list[dict[str, Any]]) -> Model:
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


def published_tables(models: list[Model]) -> dict[str, dict[str, str]]:
    """The tables data science reads, as the project describes them now."""
    return {
        model.name: {column.name: column.data_type for column in model.columns}
        for model in models
        if model.access == "public"
    }
