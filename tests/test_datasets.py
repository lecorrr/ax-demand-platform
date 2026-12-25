"""Published files: complete, and never changed."""

from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pytest

from axdemand.datasets import Provenance, PublishedDataset, check_published
from axdemand.errors import DatasetError
from axdemand.nights import landing_moment

MONDAY = date(2026, 3, 2)
SOLD = {"sold": pa.table({"item_id": ["A", "B"], "units": [3, 0]})}


def provenance(by: str) -> Provenance:
    return Provenance(landing_moment(MONDAY), {"by": by})


@pytest.fixture
def published(tmp_path: Path) -> PublishedDataset:
    return PublishedDataset(tmp_path, "sales", 1)


def test_a_date_that_is_published_stays_as_it_is(published: PublishedDataset) -> None:
    first = published.publish(MONDAY, SOLD, provenance("one"))
    other = {"sold": pa.table({"item_id": ["A"], "units": [99]})}
    assert published.publish(MONDAY, other, provenance("another")) == first
    assert published.read(MONDAY, "sold")["units"].to_pylist() == [3, 0]
    later = published.publish(MONDAY + timedelta(days=7), other, provenance("another"))
    assert (published.newest(), published.manifest(published.newest())) == (later.as_of, later)


def test_a_file_that_was_changed_is_not_read(published: PublishedDataset) -> None:
    published.publish(MONDAY, SOLD, provenance("test"))
    assert check_published(published) == 1
    path = published.folder_of(MONDAY) / "sold.parquet"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(DatasetError, match=r"sold\.parquet is not the file that was"):
        published.read(MONDAY, "sold")
    with pytest.raises(DatasetError, match=r"sold\.parquet is not the file that was"):
        check_published(published)


def test_what_was_never_published_is_named(published: PublishedDataset) -> None:
    with pytest.raises(DatasetError, match="no sales has been published yet"):
        published.newest()
    with pytest.raises(DatasetError, match="sales as of 2026-03-02 has not been"):
        published.read(MONDAY, "sold")
    published.publish(MONDAY, SOLD, provenance("test"))
    with pytest.raises(DatasetError, match="has no table wishes"):
        published.read(MONDAY, "wishes")


def test_the_same_rows_have_the_same_digest_wherever_they_are_published(tmp_path: Path) -> None:
    digests = {
        PublishedDataset(tmp_path / name, "x", 1).publish(MONDAY, SOLD, provenance(name)).digest
        for name in ("one", "two")
    }
    assert len(digests) == 1
