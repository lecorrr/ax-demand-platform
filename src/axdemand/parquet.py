"""How a Parquet file is written here."""

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


def parquet_writer(path: Path, schema: pa.Schema) -> pq.ParquetWriter:
    """Writes files for readers that are not chosen yet, a warehouse in a cloud among them.

    Not every one knows data pages of version 2, which pyarrow writes since 27 unless told not to.
    """
    return pq.ParquetWriter(path, schema, compression="zstd", data_page_version="1.0")
