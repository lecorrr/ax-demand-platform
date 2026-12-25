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


class SimulationError(AxDemandError):
    """The invented chain is not in the state a command needs."""
