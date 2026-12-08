"""Exception types bound to the stable exit-code contract (DESIGN §5.7).

Exit codes:
    0  success
    1  usage / argument error
    2  config invalid (schema violation, unknown token at load, bad index)
    3  input G-code unreadable or no tool change detected
    4  substitution error (unknown ``${token}`` at render time)
    5  printer unreachable (detect/calibrate degraded path)
"""

from __future__ import annotations


class ToolChainerError(Exception):
    """Base class; ``exit_code`` is the process exit code the CLI returns."""

    exit_code = 1


class ConfigError(ToolChainerError):
    """A system YAML config is invalid (schema violation, bad index, etc.)."""

    exit_code = 2


class InputError(ToolChainerError):
    """The input G-code is unreadable or contains no tool-change boundary."""

    exit_code = 3


class SubstitutionError(ToolChainerError):
    """A template references an unknown ``${token}`` at render time."""

    exit_code = 4


class PrinterUnreachableError(ToolChainerError):
    """A live printer (Klipper/Moonraker or RRF) could not be reached."""

    exit_code = 5
