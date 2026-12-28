"""The exceptions the command line turns into a message instead of a traceback."""


class AxDemandError(Exception):
    """Something the person running the platform can act on."""


class ConfigError(AxDemandError):
    """A setting is missing or does not fit."""


class ContractError(AxDemandError):
    """A source does not have the tables, columns or types the platform expects."""


class SourceError(AxDemandError):
    """A source could not be read."""


class FolderError(AxDemandError):
    """A landed or published folder cannot be written."""


class LandingError(AxDemandError):
    """A night cannot be landed, or what was landed is damaged."""


class WrongNight(LandingError):
    """A night other than the present one was asked for: a mistake in the asking, not the data."""


class NightTaken(LandingError):
    """Another machine has landed meanwhile. What this night went on from is not the last now."""


class ChangesLost(LandingError):
    """SQL Server cannot tell all that changed since the last landing: the table is read whole."""


class BucketError(AxDemandError):
    """The bucket that holds the lake cannot be read or written."""


class NameTaken(BucketError):
    """An object is there already and holds something else. Nothing in the lake is ever replaced."""


class WarehouseError(AxDemandError):
    """dbt could not build the warehouse."""


class BigQueryError(WarehouseError):
    """BigQuery cannot be asked, or refuses."""


class RecordsError(AxDemandError):
    """Dagster cannot read or write its own records of what has run."""


class QualityError(AxDemandError):
    """An incident cannot be found or changed the way it was asked."""


class CatalogueError(AxDemandError):
    """A model breaks a rule of the catalogue, or a published contract would change."""


class DatasetError(AxDemandError):
    """A dataset cannot be published, or a published one is not what its manifest says."""


class SimulationError(AxDemandError):
    """The invented chain is not in the state a command needs."""


class ForecastError(AxDemandError):
    """A model or a forecast cannot be made or read."""


class TooLittleHistory(ForecastError):
    """There are not enough past promotions to learn from. A young chain has this for months."""
