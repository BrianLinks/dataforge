"""Exception hierarchy shared by every DataForge package."""
from __future__ import annotations


class DataForgeError(Exception):
    """Base class for all expected, user-facing failures."""


class SchemaError(DataForgeError):
    """A schema definition is malformed or internally inconsistent."""


class ConfigError(DataForgeError):
    """A project, pipeline or check configuration is invalid."""


class IngestError(DataForgeError):
    """A source file could not be read."""


class RuleSyntaxError(DataForgeError):
    """A rule expression could not be parsed."""


class PathSecurityError(DataForgeError):
    """A path resolved outside its permitted base directory."""


class PipelineError(DataForgeError):
    """A transformation pipeline failed."""
