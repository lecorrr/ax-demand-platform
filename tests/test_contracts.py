"""What the platform expects of AX: one file says it, and everything else follows from it."""

import re

import pytest
import yaml
from support import project_file

from axdemand.contracts import Column, ax_tables, parse_table
from axdemand.errors import ContractError

GOOD: dict[str, object] = {"load": "full", "about": "Items.", "columns": {"ITEMID": "text:20"}}


def test_every_table_has_what_ax_puts_into_all_of_them() -> None:
    for name, table in ax_tables().items():
        names = [column.name for column in table.columns]
        assert names[:3] == ["RECID", "RECVERSION", "PARTITION"], name
        assert len(names) == len(set(names)), name
        assert table.about, name


def test_a_table_shared_by_the_companies_has_no_company() -> None:
    own = parse_table("OWN", GOOD)
    shared = parse_table("SHARED", {**GOOD, "shared": True})
    assert {column.name for column in own.columns} - {column.name for column in shared.columns} == {
        "DATAAREAID"
    }


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ({**GOOD, "lod": "full"}, "unknown keys ['lod']"),
        ({**GOOD, "load": "sometimes"}, "needs load = full or changes"),
        ({"load": "full"}, "needs load = full or changes, and columns"),
        ({**GOOD, "columns": {"ITEMID": "varchar"}}, "column ITEMID: unknown type 'varchar'"),
        ({**GOOD, "columns": {"ITEMID": "text"}}, "column ITEMID: unknown type 'text'"),
    ],
)
def test_a_mistake_in_the_contract_is_named(entry: dict[str, object], problem: str) -> None:
    with pytest.raises(ContractError, match=re.escape(problem)):
        parse_table("INVENTTABLE", entry)


def test_a_type_of_the_contract_is_one_type_everywhere() -> None:
    assert Column("QTY", "numeric").sql == "numeric(32,16)"
    assert str(Column("QTY", "numeric").arrow) == "decimal128(32, 16)"
    assert Column("ITEMID", "text:20").sql == "nvarchar(20)"


def test_dbt_reads_exactly_the_tables_that_are_landed() -> None:
    text = project_file("warehouse", "models", "staging", "_sources.yml").read_text("utf-8")
    sources = {source["name"]: source for source in yaml.safe_load(text)["sources"]}
    named = {table["name"] for table in sources["ax"]["tables"]}
    assert named == {*ax_tables(), "landed_tables"}
