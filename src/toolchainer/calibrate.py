"""`toolchainer calibrate` — measure tool positions / purge / temps, write YAML.

The interactive guided routine (and the full stdin/JSON non-interactive path)
lands in a follow-up task.  This module provides the contract surface and the
``--non-interactive`` JSON path so scripting/CI can drive calibration, writing
a schema-valid config.  It always validates the result against
``schema/system.schema.json`` before writing (DESIGN §5.4).
"""

from __future__ import annotations

import json
import sys

from .config import load_config
from .errors import ConfigError


def run(args) -> None:
    if args.non_interactive:
        _non_interactive(args)
    else:
        print(
            "The interactive guided calibration routine is implemented in a "
            "follow-up task.\n"
            "For now, drive it non-interactively: "
            "`toolchainer calibrate --non-interactive < measurements.json`.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def _non_interactive(args) -> None:
    data = json.load(sys.stdin)

    if args.config:
        out_path = args.config
        base = load_config(args.config).data
        merged = _deep_merge(base, data)
    elif args.from_template:
        base = load_config(args.from_template).data
        merged = _deep_merge(base, data)
        out_path = args.output or (args.from_template + ".calibrated")
    else:
        if "version" not in data or "metadata" not in data or "tools" not in data:
            raise ConfigError(
                "non-interactive calibrate from scratch requires a full config "
                "(version, metadata, tools, tool_change) in the JSON"
            )
        merged = data
        out_path = args.output or "toolchainer.yaml"

    # Ensure the merged result is schema-valid before writing.
    import jsonschema
    from .config import load_schema
    try:
        jsonschema.validate(merged, load_schema())
    except jsonschema.ValidationError as exc:
        raise ConfigError(f"calibrated config invalid (at "
                          f"{'/'.join(str(p) for p in exc.absolute_path) or '<root>'}): {exc.message}")

    import yaml
    with open(out_path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(merged, fh, sort_keys=False, default_flow_style=False)

    print(f"wrote calibrated config: {out_path}")


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = val
    return result
