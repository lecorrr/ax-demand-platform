# Changing a model

`make check` tells you what you broke, and `axd catalogue check` is the part of it about models. This
page is about the order to do things in.

## The rules

1. **One fact, one model.** `meta.fact` names what a `fct_` model is about, and no two may name the same.
2. **One measure, one home.** `meta.measures` lists the numbers a model defines. If you need a number
   that exists, join it; do not work it out again.
3. **One grain.** `meta.grain` says what one row is, and a test proves it.
4. **One owner.** The dbt `group`. They answer for the meaning, not only for the code.
5. Every column of a fact, a dimension or a feature has a type and a description that says something its
   name does not.
6. A model says the same in DuckDB and in BigQuery. What the two write differently is a macro in
   `warehouse/macros/dialect.sql`, and [bigquery.md](bigquery.md) has the rules for rounding. BigQuery refuses
   an outer join with nothing that is equal on both sides, and a cast to `numeric(18, 2)`: that is what the
   macros `money` and `rate` are for. It also works out a CTE anew wherever it is used, so what others build on
   several times is better a model of its own. `make check` looks at every query for all three, and
   `axd compare` shows whether their rows are the same.

## Add a column

1. Write a unit test with rows you can check by eye, and see it fail.
2. Add the column to the SQL and to the model's `.yml`, with a type, a description, and `measures` if it
   is a number of its own.
3. `make catalogue` brings `docs/catalogue.md` up to date. In a public model the column also enters
   `warehouse/contracts/forecast_dataset.json`: the diff of that file is what data science reviews.

## Add a feature

As above, in `demand_features`, and ask: **on which night was this known?** Take the value from rows
with `known_from <= as_of`, never from a present table. `tests/test_warehouse.py` builds old snapshots
again after later changes; if your feature knows the future, this is where it shows. The model does not
use a new column until it is named in `ml/design.sql` and `FEATURES`.

## Change what a number means

That is a new column. The old one stays until nobody reads it, and its description says what to use
instead. If data science has trained on it, publishing will refuse a change of meaning by itself, because
old snapshots come out different.

## Remove or change a published column

`axd catalogue write --new-version` raises the version of the contract. The next dataset goes to
`forecast_dataset/v2`; `v1` stays as it is and gets no new folders. Agree on the day with the readers
listed in the catalogue first.

## Add a source

For example, weather, or the plans of another warehouse:

1. A client in `src/axdemand/sources`, which knows how to ask and turns every failure into a
   `SourceError`. Everything it reads is checked there, once.
2. A landing in `landing.py` that writes one folder per night. Land the answer as it is; clean it later.
3. A step in `quality/steps.py` with an owner and a runbook section. Decide now whether the night can go
   on without it.
4. A stand-in for the tests, and one test that both the stand-in and the real thing have to pass.
5. A staging model with `known_from`. A source that only tells the present has no history: record it for
   a while before promising a feature.

## Reviewing somebody's change

- Is there a test that fails without the change?
- Does a join match more than one row on either side? Is there a test on the grain of the result?
- Can a number be null, and does the reader know what that means?
- Does a new filter drop rows in silence? It should be a check instead.
- Does it use a present table where the past was asked for?
- What happens to yesterday's snapshots?
