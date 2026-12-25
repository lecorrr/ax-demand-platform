# 8. What is landed and what is published never changes

2026-12-24

"Which data was this model trained on?" has no answer when tables are overwritten.

**Decision.** A landed night and a published dataset are folders of Parquet files with a manifest: rows,
columns, the hash of each file, and what it was made from. A folder appears complete or not at all, and
an existing one is never written again. A new column in the dataset is free; a removed or changed one
needs a new version of the contract, published beside the old one. Before publishing, every snapshot
that was published before is compared with what the warehouse says now. If one differs, nothing is
published.

**Consequences.** A model run names the dataset by date, version and hash, and can be repeated. The
warehouse can be deleted and rebuilt. Somebody who corrects a feature for the past has to say so with a
new version. Old folders have to be removed by a rule at some point; there is none yet, and a year of
the demo chain takes well under a gigabyte.
