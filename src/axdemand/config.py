"""The settings: environment variables that start with AXD_, or a `.env` file in the project."""

import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from axdemand.errors import ConfigError

# The checkout.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"
PREFIX = "AXD_"


class Settings(BaseSettings):
    """Everything that differs between one installation and another. See `.env.example`."""

    model_config = SettingsConfigDict(env_prefix=PREFIX, extra="ignore")

    # The lake.
    data_dir: Path = PROJECT_ROOT / "data"
    # `simulated` is the invented chain's calendar. A real AX needs `system`.
    clock: Literal["simulated", "system"] = "simulated"
    # Empty: the invented carrier answers inside the process.
    carrier_url: str = ""


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    """Read the settings, or raise ConfigError naming every variable that is wrong."""
    known = {PREFIX + name.upper() for name in Settings.model_fields}
    given = {**dotenv_values(env_file), **os.environ}
    unknown = sorted(name for name in given if name.startswith(PREFIX) and name not in known)
    if unknown:
        raise ConfigError(f"no such setting: {', '.join(unknown)}. See .env.example")
    try:
        return Settings(_env_file=env_file)
    except ValidationError as error:
        problems = [
            f"{PREFIX}{'_'.join(map(str, issue['loc'])).upper()}: {issue['msg']}"
            for issue in error.errors(include_input=False)
        ]
        raise ConfigError("; ".join(problems)) from None
