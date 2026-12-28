"""The settings: environment variables that start with AXD_, or a `.env` file in the project."""

import os
from pathlib import Path
from typing import Literal, Self

from dotenv import dotenv_values
from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from axdemand.errors import ConfigError

# The checkout, or the folder the container image keeps the dbt project in.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"
PREFIX = "AXD_"
# Read by the tests.
READ_ELSEWHERE = {
    "AXD_TEST_SQLSERVER", "AXD_TEST_SQLSERVER_PASSWORD", "AXD_TEST_BIGQUERY", "AXD_TEST_MLFLOW",
    "AXD_TEST_STORAGE", "AXD_TEST_LAKE", "AXD_TEST_LAKE_ACCOUNT", "AXD_TEST_DATASET",
    "AXD_TEST_DATASET_ACCOUNT",
}  # fmt: skip
SERVICE_ACCOUNT = r"^([a-z0-9-]+@[a-z0-9.-]+\.gserviceaccount\.com)?$"


class Settings(BaseSettings):
    """Everything that differs between one installation and another. See `.env.example`."""

    model_config = SettingsConfigDict(env_prefix=PREFIX, extra="ignore")

    # The lake, the warehouse, the published files, the incidents and Dagster's own records.
    data_dir: Path = PROJECT_ROOT / "data"
    dbt_dir: Path = PROJECT_ROOT / "warehouse"

    # Empty: the lake is in the data folder and nowhere else. gs://BUCKET/PATH: it is there, and
    # the data folder has a copy.
    lake: str = Field(
        default="", pattern=r"^(gs://[a-z0-9][a-z0-9._-]{1,220}[a-z0-9](/[\w.=-]+)*/?)?$"
    )
    # The service account to land as. Empty: whoever is signed in on this machine.
    lake_account: str = Field(default="", pattern=SERVICE_ACCOUNT)

    # Where the tables of the models are: in a DuckDB file in the data folder, or in BigQuery.
    warehouse: Literal["duckdb", "bigquery"] = "duckdb"
    bigquery_project: str = Field(default="", pattern=r"^([a-z][a-z0-9-]{4,28}[a-z0-9])?$")
    # What the names of its datasets begin with.
    bigquery_dataset: str = Field(default="axdemand", pattern=r"^[A-Za-z0-9_]{1,1000}$")
    # Where the bucket is.
    bigquery_location: str = Field(default="us-central1", pattern=r"^[A-Za-z0-9-]+$")
    # The service account to build as. Empty: whoever is signed in on this machine.
    bigquery_account: str = Field(default="", pattern=SERVICE_ACCOUNT)
    # What a build may be billed for, in GB (10^9 bytes). A night of the demo's chain takes 3.
    bigquery_max_gb: int = Field(default=10, ge=1)

    # Where AX is: `replay` is the invented chain without a database, `sqlserver` a real one.
    ax: Literal["replay", "sqlserver"] = "replay"
    ax_server: str = Field(default="127.0.0.1", min_length=1)
    ax_port: int = Field(default=1433, ge=1, le=65535)
    ax_database: str = Field(default="MicrosoftDynamicsAX", min_length=1)
    # AX keeps its companies in the same tables, told apart by DATAAREAID. This is the chain's.
    ax_company: str = Field(default="ua01", min_length=1, max_length=4)
    ax_user: str = Field(default="axd_reader", min_length=1)
    ax_password: SecretStr = SecretStr("")
    ax_trust_certificate: bool = False
    # Only for the stand-in: `axd sim load-sqlserver` makes its database as the administrator.
    sim_sa_password: SecretStr = SecretStr("")

    # `simulated` is the invented chain's calendar. A real AX needs `system`.
    clock: Literal["simulated", "system"] = "simulated"
    # Empty: the invented carrier answers inside the process, for the invented chain only.
    carrier_url: str = ""

    # Empty: a SQLite file in the data folder.
    mlflow_tracking_uri: str = ""
    # What DuckDB may take of the machine. What needs more goes on in files, and more slowly.
    memory_limit: str = Field(default="4GB", pattern=r"^[1-9][0-9]*(MB|GB)$")
    # LightGBM is slowest when it has to share its cores, so half of them is the default.
    model_threads: int = Field(default=max(1, (os.cpu_count() or 2) // 2), ge=1)

    # Which commit this is, for the record of published files. The image is built with it.
    commit: str = ""

    # The first features are made when this many days of history are behind them.
    days_before_first_snapshot: int = Field(default=364, ge=28)

    @field_validator("data_dir", "dbt_dir")
    @classmethod
    def _in_the_project(cls, folder: Path) -> Path:
        """The folder a relative path means, wherever `axd` and the programs it starts are run."""
        return PROJECT_ROOT / folder.expanduser()

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.lake_account and not self.lake:
            raise ValueError("AXD_LAKE_ACCOUNT is for a bucket, and AXD_LAKE names none")
        if self.warehouse == "bigquery" and not (self.lake and self.bigquery_project):
            raise ValueError(
                "AXD_WAREHOUSE=bigquery needs AXD_BIGQUERY_PROJECT, and AXD_LAKE in a bucket: that"
                " is where BigQuery takes the nights from"
            )
        if self.ax == "sqlserver" and not self.ax_password.get_secret_value():
            raise ValueError("AXD_AX=sqlserver needs AXD_AX_PASSWORD")
        if self.ax == "replay" and self.clock == "system":
            raise ValueError("AXD_AX=replay lives in the invented chain, so AXD_CLOCK is simulated")
        if self.clock == "system" and not self.carrier_url:
            raise ValueError(
                "AXD_CLOCK=system needs AXD_CARRIER_URL: the invented carrier knows only the"
                " invented chain"
            )
        return self


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    """Read the settings, or raise ConfigError naming every variable that is wrong."""
    known = {PREFIX + name.upper() for name in Settings.model_fields} | READ_ELSEWHERE
    given = {**dotenv_values(env_file), **os.environ}
    unknown = sorted(name for name in given if name.startswith(PREFIX) and name not in known)
    if unknown:
        raise ConfigError(f"no such setting: {', '.join(unknown)}. See .env.example")
    try:
        return Settings(_env_file=env_file)
    except ValidationError as error:
        problems = [
            f"{PREFIX}{'_'.join(map(str, issue['loc'])).upper()}: {issue['msg']}"
            if issue["loc"]
            else str(issue["msg"])
            for issue in error.errors(include_input=False)
        ]
        raise ConfigError("; ".join(problems)) from None
