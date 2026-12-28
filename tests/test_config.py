"""Settings: a wrong one stops the start, and says which variable it is."""

from pathlib import Path

import pytest
from support import project_file

from axdemand.config import PREFIX, READ_ELSEWHERE, Settings, load_settings
from axdemand.errors import ConfigError
from axdemand.platform import Platform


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
    assert (settings.ax, settings.clock, settings.carrier_url) == ("replay", "simulated", "")
    assert settings.data_dir == project_file("data")
    assert settings.dbt_dir == project_file("warehouse")


def test_a_folder_is_the_projects_wherever_axd_is_started(
    env_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cron starts it in a home folder, and dbt runs in a folder of its own."""
    env_file.write_text("AXD_DATA_DIR=data/north\nAXD_DBT_DIR=warehouse\n")
    monkeypatch.chdir(tmp_path)
    settings = load_settings(env_file)
    assert settings.data_dir == project_file("data", "north")
    assert settings.dbt_dir == project_file("warehouse")
    monkeypatch.setenv("AXD_DATA_DIR", str(tmp_path / "elsewhere"))
    assert load_settings(env_file).data_dir == tmp_path / "elsewhere"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AXD_DATA_DIR", "~/lake")
    assert load_settings(env_file).data_dir == tmp_path / "lake"


def test_the_example_shows_the_settings_as_they_are_without_it(env_file: Path) -> None:
    """Whoever takes the mark off a line, and changes nothing, has changed nothing."""
    example = project_file(".env.example").read_text(encoding="utf-8")
    lines = [line[1:] for line in example.splitlines() if line.startswith(f"#{PREFIX}")]
    # The number of threads is the machine's.
    shown = [line for line in lines if not line.startswith("AXD_MODEL_THREADS=")]
    assert len(shown) > 15
    env_file.write_text("\n".join(shown), encoding="utf-8")
    assert load_settings(env_file) == Settings(_env_file=None)


@pytest.mark.parametrize(
    ("variables", "message"),
    [
        ({"AXD_AX": "oracle"}, "AXD_AX: Input should be 'replay' or 'sqlserver'"),
        ({"AXD_CLOCK": "wall"}, "AXD_CLOCK: Input should be 'simulated' or 'system'"),
        ({"AXD_AX_PORT": "0"}, "AXD_AX_PORT: Input should be greater than or equal to 1"),
        ({"AXD_AX_PORT": "65536"}, "AXD_AX_PORT: Input should be less than or equal to 65535"),
        ({"AXD_AX_PORT": "sql"}, "AXD_AX_PORT: Input should be a valid integer"),
        ({"AXD_AX_SERVER": ""}, "AXD_AX_SERVER: String should have at least 1 character"),
        ({"AXD_AX_DATABASE": ""}, "AXD_AX_DATABASE: String should have at least 1 character"),
        ({"AXD_AX_USER": ""}, "AXD_AX_USER: String should have at least 1 character"),
        ({"AXD_MODEL_THREADS": "0"}, "AXD_MODEL_THREADS: Input should be greater than"),
        ({"AXD_DAYS_BEFORE_FIRST_SNAPSHOT": "27"}, "AXD_DAYS_BEFORE_FIRST_SNAPSHOT: Input should"),
        ({"AXD_AX": "sqlserver"}, "AXD_AX=sqlserver needs AXD_AX_PASSWORD"),
        ({"AXD_CLOCK": "system"}, "AXD_AX=replay lives in the invented chain"),
        (
            {"AXD_AX": "sqlserver", "AXD_AX_PASSWORD": "x", "AXD_CLOCK": "system"},
            "AXD_CLOCK=system needs AXD_CARRIER_URL",
        ),
        ({"AXD_LAKE": "chain-lake"}, "AXD_LAKE: String should match pattern"),
        ({"AXD_LAKE": "gs://Chain_Lake"}, "AXD_LAKE: String should match pattern"),
        ({"AXD_LAKE": "gs://chain-lake/a b"}, "AXD_LAKE: String should match pattern"),
        (
            {"AXD_LAKE": "gs://chain-lake", "AXD_LAKE_ACCOUNT": "somebody@example.com"},
            "AXD_LAKE_ACCOUNT: String should match pattern",
        ),
        (
            {"AXD_LAKE_ACCOUNT": "axd-landing@chain-lake.iam.gserviceaccount.com"},
            "AXD_LAKE_ACCOUNT is for a bucket, and AXD_LAKE names none",
        ),
        ({"AXD_AX_SERVR": "ax-sql"}, "no such setting: AXD_AX_SERVR. See .env.example"),
        ({"AXD_WAREHOUSE": "oracle"}, "AXD_WAREHOUSE: Input should be 'duckdb' or 'bigquery'"),
        ({"AXD_WAREHOUSE": "bigquery"}, "AXD_WAREHOUSE=bigquery needs AXD_BIGQUERY_PROJECT, and"),
        (
            {"AXD_WAREHOUSE": "bigquery", "AXD_LAKE": "gs://chain-lake"},
            "AXD_WAREHOUSE=bigquery needs AXD_BIGQUERY_PROJECT, and",
        ),
        (
            {"AXD_WAREHOUSE": "bigquery", "AXD_BIGQUERY_PROJECT": "chain-lake"},
            "and AXD_LAKE in a bucket: that is where BigQuery takes the nights from",
        ),
        ({"AXD_BIGQUERY_PROJECT": "Chain"}, "AXD_BIGQUERY_PROJECT: String should match pattern"),
        ({"AXD_BIGQUERY_DATASET": "a-b"}, "AXD_BIGQUERY_DATASET: String should match pattern"),
        ({"AXD_BIGQUERY_LOCATION": "E U"}, "AXD_BIGQUERY_LOCATION: String should match pattern"),
        ({"AXD_BIGQUERY_ACCOUNT": "me@x.y"}, "AXD_BIGQUERY_ACCOUNT: String should match pattern"),
        ({"AXD_BIGQUERY_MAX_GB": "0"}, "AXD_BIGQUERY_MAX_GB: Input should be greater than or"),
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


@pytest.mark.parametrize("lake", ["gs://chain-lake", "gs://chain-lake/", "gs://a.b-1/demo/7.x"])
def test_the_lake_may_be_in_a_bucket(lake: str, tmp_path: Path) -> None:
    account = "axd-landing@chain-lake.iam.gserviceaccount.com"
    platform = Platform(Settings(data_dir=tmp_path, lake=lake, lake_account=account))
    assert platform.lake.address == lake.rstrip("/")
    assert platform.lake.root == tmp_path / "lake", "and there is its copy"


def test_the_warehouse_may_be_in_bigquery(tmp_path: Path) -> None:
    here = Platform(Settings(data_dir=tmp_path)).warehouse
    assert here.name == "warehouse.duckdb"
    settings = Settings(data_dir=tmp_path, lake="gs://chain-lake", warehouse="bigquery",
                        bigquery_project="chain-lake")  # fmt: skip
    there = Platform(settings).warehouse
    assert there.name == "chain-lake.axdemand in BigQuery"
    assert there.target == here.target / "bigquery", "what dbt says of one is not said of the other"


def test_every_wrong_setting_is_named_at_once(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXD_AX_PORT", "sql")
    monkeypatch.setenv("AXD_MODEL_THREADS", "many")
    with pytest.raises(ConfigError, match=r"AXD_AX_PORT: .*; AXD_MODEL_THREADS: "):
        load_settings(env_file)


def test_the_environment_wins_over_the_file(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file.write_text("AXD_AX_PORT=1500\nAXD_AX_DATABASE=FromFile\nCOMPOSE_PROJECT_NAME=axd\n")
    monkeypatch.setenv("AXD_AX_PORT", "1600")
    settings = load_settings(env_file)
    assert (settings.ax_port, settings.ax_database) == (1600, "FromFile")


def test_passwords_are_never_shown(env_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AXD_AX_PASSWORD", "hidden-one")
    monkeypatch.setenv("AXD_SIM_SA_PASSWORD", "hidden-two")
    assert "hidden" not in repr(load_settings(env_file))
    monkeypatch.setenv("AXD_AX_PORT", "hidden-three")
    with pytest.raises(ConfigError) as caught:
        load_settings(env_file)
    assert "hidden" not in str(caught.value)


def test_what_other_parts_read_is_no_mistake(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in READ_ELSEWHERE:
        monkeypatch.setenv(name, "value")
    assert load_settings(env_file).ax == "replay"
