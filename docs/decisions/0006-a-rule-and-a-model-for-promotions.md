# 6. A rule everywhere, a model for promotion weeks

2026-12-24

Most items sell a few pieces a month in a store. On such series a model has little to learn that a
planner's rule does not already say: units per day available, borrowed from all stores where one store
has too little and from the category where the item is new, times the season of the category. A model
that is a little better on average can still be worse where nobody looks.

**Decision.** The rule makes the forecast for every item and week. A LightGBM model corrects only weeks
with a promotion, where the rule knows nothing. Each training is judged on past Mondays with what was
known on them, against four simpler ways. The model is used only if it beats all of them, and a person
can overrule that with `axd model use` or `axd model rule`.

**Consequences.** Weeks with a promotion hold one unit in thirteen of what the demo chain sold in the
first quarter of each backtest, and only there does the model have a say. The forecast exists even when
nothing could be trained. A model for all weeks was tried first: it was as good as the rule and worse for
new items, so it was left out. The numbers in the rule (how fast it forgets, how much it borrows) were
set once on a few past dates and not searched for; searching them is the next thing to try.
