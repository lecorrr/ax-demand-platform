"""The weekly work of data science: train a model, judge it, and use it if it is better."""

import json
import logging
from dataclasses import dataclass
from datetime import date

from axdemand.datasets import PublishedDataset
from axdemand.errors import TooLittleHistory
from axdemand.ml.backtest import (
    MODEL,
    PROMOTIONS,
    RULE,
    Backtest,
    backtest_dates,
    rows_known_on,
    run_backtest,
)  # fmt: skip
from axdemand.ml.design import FEATURES, read_dataset
from axdemand.ml.model import PARAMETERS, ROUNDS, PromotionModel
from axdemand.ml.registry import ModelRegistry, RegisteredModel

log = logging.getLogger(__name__)

SEED = 20260907


@dataclass(frozen=True)
class Training:
    """What came of a training. Without a model, the planner's rule makes the whole forecast."""

    registered: RegisteredModel | None
    backtest: Backtest | None
    # Whether forecasts are made with this model from now on, and why.
    is_used: bool
    decision: str


def train(
    dataset: PublishedDataset, as_of: date, registry: ModelRegistry, *, threads: int, code: str
) -> Training:
    """Train on a published dataset, record the run, and use the model if it earns its place.

    The backtest trains the same way as of past dates. When its models did not beat everything
    simpler, or there is too little to learn from, no model is used.
    """
    tables = read_dataset(dataset, as_of)
    try:
        known = rows_known_on(tables, as_of)
        model = PromotionModel.train(known, seed=SEED, threads=threads)
        backtest = run_backtest(tables, backtest_dates(tables), seed=SEED, threads=threads)
    except TooLittleHistory as error:
        registry.follow_backtest(None)
        return Training(None, None, is_used=False, decision=f"no model was trained: {error}")
    facts = {
        "dataset": f"{dataset.name} v{dataset.version} as of {as_of}",
        "dataset_digest": dataset.manifest(as_of).digest,
        "code": code,
        "rows": str(len(known)),
        "seed": str(SEED),
        "rounds": str(ROUNDS),
        "features": ", ".join([*FEATURES, "category"]),
        "parameters": json.dumps(PARAMETERS),
        "backtest_dates": ", ".join(day.isoformat() for day in backtest.dates),
    }
    registered = registry.register(f"as of {as_of}", facts, backtest, model)
    registry.follow_backtest(registered.version if backtest.model_is_better else None)
    decision = f"{registered.name} {_verdict(backtest)}"
    log.info("%s", decision)
    return Training(registered, backtest, backtest.model_is_better, decision)


def _verdict(backtest: Backtest) -> str:
    model, rule = (backtest.score(method, PROMOTIONS).wape for method in (MODEL, RULE))
    verdict = "is in use" if backtest.model_is_better else "is not used, the rule is as good"
    return f"{verdict}: error in promotion weeks {model:.3f}, planner's rule {rule:.3f}"
