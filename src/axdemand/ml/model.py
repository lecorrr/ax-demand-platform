"""The model: LightGBM learns how much more is sold in a promotion week than the rule says."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

import lightgbm as lgb
import numpy as np

from axdemand.errors import ForecastError, TooLittleHistory
from axdemand.ml.design import FEATURES, Floats, Rows

FEWEST_ROWS = 500
ROUNDS = 150
# Few, wide leaves: the rows are the same few hundred promotions seen from different stores and
# weeks ahead, so there is less to learn from than their number suggests.
PARAMETERS: dict[str, float | int | str | bool] = {
    "objective": "poisson",
    "learning_rate": 0.05,
    "num_leaves": 8,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.7,
    "bagging_freq": 1,
    "lambda_l2": 10.0,
    "deterministic": True,
    "force_row_wise": True,
    "verbose": -1,
}


@dataclass(frozen=True)
class PromotionModel:
    """A trained correction and the categories it knows."""

    booster: lgb.Booster
    categories: tuple[str, ...]

    @classmethod
    def train(cls, rows: Rows, *, seed: int, threads: int) -> "PromotionModel":
        """Learn from promotion weeks that are over.

        A week counts by the days on which the item could be bought, and an empty shelf does not
        teach the model that nobody wanted it.
        """
        if len(rows) < FEWEST_ROWS:
            raise TooLittleHistory(
                f"{len(rows)} promotion weeks are too few to train on, {FEWEST_ROWS} needed"
            )
        categories = tuple(sorted(rows.table["category_id"].unique().to_pylist()))
        data = lgb.Dataset(
            rows.matrix(categories),
            label=rows.column("units_if_available"),
            weight=rows.column("available_days") / 7,
            init_score=np.log(rows.rule_units),
            feature_name=[*FEATURES, "category"],
            categorical_feature=[len(FEATURES)],
        )
        parameters = {
            **PARAMETERS,
            "min_data_in_leaf": max(50, len(rows) // 50),
            "seed": seed,
            "num_threads": threads,
        }
        return cls(lgb.train(parameters, data, num_boost_round=ROUNDS), categories)

    def forecast(self, rows: Rows) -> Floats:
        """Units a week if the item can be bought all week: the rule, corrected in promotions."""
        promoted = rows.is_promoted
        correction = np.zeros(len(rows))
        if promoted.any():
            matrix = rows.where(promoted).matrix(self.categories)
            correction[promoted] = np.asarray(self.booster.predict(matrix, raw_score=True))
        return np.asarray(rows.rule_units * np.exp(correction))

    def importance(self) -> dict[str, float]:
        """The share of the improvement each feature brought in training."""
        gains = self.booster.feature_importance("gain")
        total = max(float(gains.sum()), 1e-12)
        names = self.booster.feature_name()
        return {name: float(gain) / total for name, gain in zip(names, gains, strict=True)}

    def save(self, folder: Path) -> None:
        """Two text files: what LightGBM needs, and the categories. Nothing that runs on loading.

        LightGBM adds how many threads it had. That changes nothing in the model, and is left out:
        the same training gives the same files on every machine.
        """
        folder.mkdir(parents=True, exist_ok=True)
        model = re.sub(r"(?m)^\[num_threads: \d+\]\n", "", self.booster.model_to_string())
        (folder / "model.txt").write_text(model, encoding="utf-8")
        text = json.dumps({"categories": self.categories, "features": FEATURES}, indent=2)
        (folder / "model.json").write_text(text + "\n", encoding="utf-8")

    @classmethod
    def load(cls, folder: Path) -> "PromotionModel":
        """The model saved in a folder. Refuses one made for other features than this code has."""
        try:
            about = json.loads((folder / "model.json").read_text(encoding="utf-8"))
            booster = lgb.Booster(model_str=(folder / "model.txt").read_text(encoding="utf-8"))
            features, categories = tuple(about["features"]), tuple(about["categories"])
        except (OSError, ValueError, KeyError, lgb.basic.LightGBMError) as error:
            raise ForecastError(f"{folder}: not a saved model") from error
        if features != FEATURES:
            raise ForecastError(f"{folder}: the model was trained on other features")
        return cls(booster, categories)


def learned_uplift(rows: Rows) -> float:
    """One number instead of a model: how much a unit of promotion strength adds to the rule."""
    weight = rows.column("available_days") / 7
    rule = rows.rule_units
    missing = ((rows.column("units_if_available") - rule) * weight).sum()
    return float(missing / (rule * rows.column("promotion_strength") * weight).sum())


def with_uplift(rows: Rows, uplift: float) -> Floats:
    """The rule with that one number applied."""
    return np.asarray(
        rows.rule_units * np.maximum(0, 1 + uplift * rows.column("promotion_strength"))
    )
