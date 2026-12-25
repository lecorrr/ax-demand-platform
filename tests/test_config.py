"""Settings: a wrong one stops the start, and says which variable it is."""

from pathlib import Path

import pytest
from support import project_file

from axdemand.config import PREFIX, Settings, load_settings
from axdemand.errors import ConfigError


@pytest.fixture(autouse=True)
def nothing_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """The variables of whoever runs the tests are not part of them."""
    for name in {PREFIX + field.upper() for field in Settings.model_fields}:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    return tmp_path / ".env"


def test_without_settings_the_invented_chain_runs_inside_the_project(env_file: Path) -> None:
    settings = load_settings(env_file)
    assert (settings.clock, settings.carrier_url) == ("simulated", "")
    assert settings.data_dir == project_file("data")


@pytest.mark.parametrize(
    ("variables", "message"),
    [
        ({"AXD_CLOCK": "wall"}, "AXD_CLOCK: Input should be 'simulated' or 'system'"),
        ({"AXD_CARRIER_ULR": "http://x"}, "no such setting: AXD_CARRIER_ULR. See .env.example"),
    ],
)
@pytest.mark.parametrize("from_file", [False, True])
def test_a_wrong_setting_is_named(
    variables: dict[str, str],
    message: str,
    *,
    from_file: bool,
    env_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if from_file:
        env_file.write_text("".join(f"{name}={value}\n" for name, value in variables.items()))
    else:
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as caught:
        load_settings(env_file)
    assert message in str(caught.value)


def test_the_environment_wins_over_the_file(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file.write_text(
        "AXD_DATA_DIR=file\nAXD_CARRIER_URL=http://file\nCOMPOSE_PROJECT_NAME=axd\n"
    )
    monkeypatch.setenv("AXD_DATA_DIR", "shell")
    settings = load_settings(env_file)
    assert (settings.data_dir, settings.carrier_url) == (Path("shell"), "http://file")
