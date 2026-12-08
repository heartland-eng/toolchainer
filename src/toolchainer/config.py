"""Config loader: read a system YAML config, resolve ``extends`` and
``${ENV:VAR}`` substitution, and validate against ``schema/system.schema.json``
(DESIGN §3, §6).

Load order (DESIGN §6): ``--config <path>`` -> bundled ``configs/<name>.yaml``
-> error.  A config may ``extends`` another (shallow top-level merge, child
wins).  ``extends`` is not itself a schema field, so it is popped *before*
validation.
"""

from __future__ import annotations

import os
import re
import yaml
from pathlib import Path
from typing import Optional

try:
    import jsonschema
except ImportError:  # pragma: no cover - surfaced as a clean error below
    jsonschema = None

from .errors import ConfigError

# ``${ENV:VAR}`` (not ``${...}``) pulls a shell environment variable at load
# time (DESIGN §6).  The ``ENV:`` prefix disambiguates it from the template
# ``${token}`` language which is handled later, at render time.
_ENV_RE = re.compile(r"\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}")

# Try several locations so the schema is found both from a source checkout and
# from an installed wheel.
_SCHEMA_CANDIDATES = (
    # repo root (source checkout)
    Path(__file__).resolve().parent.parent.parent / "schema" / "system.schema.json",
    # bundled inside the package (installed)
    Path(__file__).resolve().parent / "schema" / "system.schema.json",
)


def _find_schema() -> Path:
    for cand in _SCHEMA_CANDIDATES:
        if cand.exists():
            return cand
    # Fall through to importlib.resources for zipped/non-extracted installs.
    try:
        from importlib import resources
        return resources.files("toolchainer") / "schema" / "system.schema.json"
    except Exception:
        pass
    raise ConfigError(
        "cannot locate schema/system.schema.json (searched " +
        ", ".join(str(c) for c in _SCHEMA_CANDIDATES) + ")"
    )


def load_schema() -> dict:
    if jsonschema is None:
        raise ConfigError("jsonschema is required to validate configs (pip install jsonschema)")
    import json
    with open(_find_schema(), "r", encoding="utf-8") as fh:
        return json.load(fh)


class Config:
    """A validated, resolved system config with convenience accessors."""

    def __init__(self, data: dict, source: str):
        self.data = data
        self.source = str(source)
        self.version = data["version"]
        self.metadata = data["metadata"]
        self.tools = data["tools"]
        self.tool_change = data.get("tool_change") or {}
        self.motion = data.get("motion") or {}
        self.temperature = data.get("temperature") or {}
        self.purge = data.get("purge") or {}
        self.wipe = data.get("wipe") or {}
        self.preamble = data.get("preamble")
        self.plugins = data.get("plugins") or []

    # -- convenience -----------------------------------------------------

    @property
    def firmware(self) -> str:
        return self.metadata.get("firmware", "klipper")

    @property
    def tool_by_index(self) -> dict:
        return {t["index"]: t for t in self.tools}

    def tool(self, index: int) -> Optional[dict]:
        return self.tool_by_index.get(index)

    @property
    def initial_mode(self) -> str:
        return self.tool_change.get("initial", "select_only")

    @property
    def explicit_sequence(self) -> Optional[list]:
        return self.tool_change.get("sequence")


def _load_yaml(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path}")
    except yaml.YAMLError as exc:
        raise ConfigError(f"config is not valid YAML ({path}): {exc}")
    if not isinstance(data, dict):
        raise ConfigError(f"config must be a YAML mapping, got {type(data).__name__} ({path})")
    return data


def _resolve_extends(data: dict, base_dir: Path) -> dict:
    """Pop ``extends`` and shallow-merge the parent's fields underneath.

    ``extends`` accepts a path or a bare system name (resolved under the
    ``configs/`` tree).  Merge is shallow at the top level: the child's keys
    replace the parent's wholesale (DESIGN §6).
    """
    parent_ref = data.pop("extends", None)
    if parent_ref is None:
        return data

    parent_path = _resolve_ref(parent_ref, base_dir)
    parent_data = _load_yaml(parent_path)
    parent_data = _resolve_extends(parent_data, parent_path.parent)

    merged = dict(parent_data)
    merged.update(data)
    return merged


def _resolve_ref(ref: str, base_dir: Path) -> Path:
    candidate = Path(ref)
    if not candidate.is_absolute():
        candidate = base_dir / candidate
    # Bare name -> configs/<name>.yaml (bundled and child dirs both looked at).
    guesses = [
        candidate,
        Path(str(candidate) + ".yaml") if not candidate.name.endswith(".yaml") else candidate,
        Path(str(candidate) + ".yml") if not candidate.name.endswith(".yml") else candidate,
    ]
    if candidate.name == ref and not candidate.exists():
        guesses.append(base_dir / "configs" / f"{ref}.yaml")
    for g in guesses:
        if g.exists():
            return g
    raise ConfigError(f"extends target not found: {ref} (searched: {', '.join(str(g) for g in guesses)})")


def _substitute_env(value):
    """Recursively replace ``${ENV:VAR}`` in string leaves (DESIGN §6)."""
    if isinstance(value, str):
        def _repl(match):
            var = match.group(1)
            if var not in os.environ:
                raise ConfigError(f"environment variable not set: {var} (from ${{ENV:{var}}})")
            return os.environ[var]
        return _ENV_RE.sub(_repl, value)
    if isinstance(value, dict):
        return {k: _substitute_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_env(v) for v in value]
    return value


def load_config(path) -> Config:
    """Load, resolve and validate a system config.

    Raises :class:`ConfigError` (exit 2) on any schema violation, missing
    ``extends`` target, or unset ``${ENV:VAR}``.
    """
    path = Path(path)
    data = _load_yaml(path)
    data = _resolve_extends(data, path.parent)
    data = _substitute_env(data)

    if jsonschema is None:
        raise ConfigError("jsonschema is required to validate configs (pip install jsonschema)")

    try:
        jsonschema.validate(data, load_schema())
    except jsonschema.ValidationError as exc:
        where = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ConfigError(f"config invalid ({path.name}, at {where}): {exc.message}")

    return Config(data, str(path))


def validate_config(path) -> None:
    """Validate a config, returning normally on success (raises on failure)."""
    load_config(path)
