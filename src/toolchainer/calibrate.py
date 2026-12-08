"""`toolchainer calibrate` — measure tool positions / purge / temps, write YAML.

Two entry paths (DESIGN §5.4):

* Interactive (default) — a guided routine that walks the measurer through
  tool count/names, per-tool park X/Y/Z, per-tool nozzle offsets, a dock/undock
  dry-run check, purge amounts, and idle temperature, then writes a
  schema-valid config.  Because it never assumes a live printer, every
  "test this on the printer" step prints the exact G-code to run and asks for a
  pass/fail, which is the graceful-degraded behaviour by design.
* ``--non-interactive`` — read measurements as JSON from stdin, merge onto an
  existing config or template, validate, and write (for scripting / CI).

The result is always validated against ``schema/system.schema.json`` before it
is written (DESIGN §5.4); a schema violation raises ``ConfigError`` (exit 2).
"""

from __future__ import annotations

import json
import sys

import jsonschema
import yaml

from .config import load_config, load_schema
from .errors import ConfigError

# Separator line used between workflow sections.
_RULE = "-" * 64


def run(args) -> None:
    if args.non_interactive:
        _non_interactive(args)
    else:
        _interactive(args)


# --------------------------------------------------------------------------
# template / base resolution
# --------------------------------------------------------------------------

def resolve_template(name: str) -> str:
    """Resolve a bare system name (``stealthchanger``) or path to a config file."""
    from pathlib import Path
    from .cli import _find_configs

    p = Path(name)
    if p.is_file():
        return str(p)
    for cand in _find_configs():
        stem = Path(cand).stem
        if stem == name or stem == (name + ".yaml") or stem == (name + ".yml"):
            return str(cand)
    raise ConfigError(
        f"template not found: {name!r} (run `toolchainer list` to see bundled systems, "
        f"or pass a path to a YAML config)"
    )


# --------------------------------------------------------------------------
# non-interactive path
# --------------------------------------------------------------------------

def _non_interactive(args) -> None:
    data = json.loads(sys.stdin.read() or "{}")

    if args.config:
        out_path = args.config
        base = load_config(args.config).data
        merged = _deep_merge(base, data)
    elif args.from_template:
        template = resolve_template(args.from_template)
        base = load_config(template).data
        merged = _deep_merge(base, data)
        out_path = args.output or _default_output(template)
    else:
        _require_full(data)
        merged = data
        out_path = args.output or "toolchainer.yaml"

    _write_validated(merged, out_path)
    print(f"wrote calibrated config: {out_path}")


def _require_full(data: dict) -> None:
    if not ({"version", "metadata", "tools", "tool_change"} <= set(data)):
        raise ConfigError(
            "non-interactive calibrate from scratch requires a full config "
            "(version, metadata, tools, tool_change) in the JSON; otherwise use "
            "--from <template> or --config <path>"
        )


def _default_output(template: str) -> str:
    """Cwd-relative calibrated filename derived from the template's basename.

    Kept in the current directory (not alongside a bundled template) so running
    ``--from stealthchanger`` never writes a stray file into the install's
    ``configs/`` tree.
    """
    from pathlib import Path
    return Path(template).stem + ".calibrated.yaml"


# --------------------------------------------------------------------------
# interactive path
# --------------------------------------------------------------------------

def _interactive(args) -> None:
    base = {}
    out_path = None

    if args.config:
        base = load_config(args.config).data
        out_path = args.output or args.config
        _print(f"Editing existing config: {args.config}")
    elif args.from_template:
        template = resolve_template(args.from_template)
        base = load_config(template).data
        out_path = args.output or _default_output(template)
        _print(f"Starting from template: {template}")
    else:
        _print("No template given — building a minimal Klipper config from scratch.")

    base.setdefault("version", 1)
    base.setdefault("metadata", {})
    base.setdefault("tools", [])
    base.setdefault("tool_change", {"detect": {"t_code": True, "m6": False},
                                    "initial": "select_only"})

    print(_RULE)
    print("ToolChainer interactive calibration")
    print("(press Enter to keep the default shown in [brackets])")
    print(_RULE)

    # 1. system identity -------------------------------------------------
    print("\n1. System identity")
    md = base["metadata"]
    md["name"] = _prompt("  system name", md.get("name") or "My tool-changing printer")
    firmware = (md.get("firmware") or "klipper").lower()
    md["firmware"] = _prompt_choice(
        "  firmware dialect", ["klipper", "rrf", "reprap", "marlin"], firmware
    )

    # 2. tool count + names ----------------------------------------------
    print("\n2. Tool slots")
    existing = base["tools"]
    default_n = len(existing) if existing else 4
    n = _prompt_int("  number of tools", default_n, minimum=1)
    _resize_tools(base, n)

    # 3. per-tool park + offsets -----------------------------------------
    print("\n3. Measurements (park position + nozzle offset per tool, in mm)")
    for tool in base["tools"]:
        idx = tool.get("index", 0)
        label = f"  tool {idx}"
        tool.setdefault("name", f"T{idx}")
        tool["name"] = _prompt(f"{label} name", tool["name"])

        print(f"  -- {label} park (absolute dock coordinate) --")
        park = tool.setdefault("park", {"x": 0, "y": 0, "z": 0})
        park["x"] = _prompt_float(f"{label} park X", park.get("x", 0))
        park["y"] = _prompt_float(f"{label} park Y", park.get("y", 0))
        park["z"] = _prompt_float(f"{label} park Z", park.get("z", 0))

        print(f"  -- {label} nozzle offsets (vs tool 0) --")
        off = tool.setdefault("offsets", {"x": 0, "y": 0, "z": 0})
        off["x"] = _prompt_float(f"{label} offset X", off.get("x", 0))
        off["y"] = _prompt_float(f"{label} offset Y", off.get("y", 0))
        off["z"] = _prompt_float(f"{label} offset Z", off.get("z", 0))

    # 4. motion safe_z ---------------------------------------------------
    print("\n4. Motion")
    motion = base.setdefault("motion", {})
    motion["safe_z"] = _prompt_float("  safe Z (lift clear of parked tools)", motion.get("safe_z", 50))

    # 5. dock/undock dry-run ---------------------------------------------
    print("\n5. Dock / undock check")
    _dock_undock_check(base)

    # 6. purge -----------------------------------------------------------
    print("\n6. Purge")
    purge = base.setdefault("purge", {"enabled": True, "method": "length"})
    purge["method"] = _prompt_choice("  purge method", ["length", "volume"], purge.get("method", "length"))
    purge["default"] = _prompt_float("  purge default amount", purge.get("default", 0))

    # 7. temperature -----------------------------------------------------
    print("\n7. Temperature")
    temp = base.setdefault("temperature", {})
    temp["idle"] = _prompt_float("  idle temperature (parked tools, °C)", temp.get("idle", 150))

    out_path = _prompt("Output config path", out_path or "toolchainer.yaml")
    _write_validated(base, out_path)

    print(_RULE)
    print(f"wrote calibrated config: {out_path}")
    print(f"tip: verify with `toolchainer validate -c {out_path}`, then "
          f"`toolchainer post-process <print.gcode> -c {out_path}`")


def _dock_undock_check(base: dict) -> None:
    """Show the tool-change sequence and ask the user to confirm it on the printer.

    This is inherently offline: we print the exact lines to run and let the user
    verify, rather than assuming a live connection (the graceful-degraded path).
    """
    seq = base.get("tool_change", {}).get("sequence")
    if seq:
        print("  Your config defines this tool-change sequence:")
        for step in seq:
            print(f"    [{step.get('phase')}]")
            for line in (step.get("lines") or "").splitlines():
                print(f"      {line}")
    else:
        print("  No explicit tool-change sequence is set; test with your firmware's")
        print("  native command (Klipper: SELECT_TOOL TOOL=<n> / TC_DOCK TOOL=<n>;")
        print("  RRF: T<n> / M98 P\"tfree<n>.g\" / M98 P\"tpost<n>.g\").")
    _prompt_yes("  Did the dock/undock sequence work on the printer? (y/n)", default=True)


def _resize_tools(base: dict, n: int) -> None:
    tools = base["tools"]
    while len(tools) > n:
        tools.pop()
    for i in range(len(tools), n):
        tools.append({
            "index": i,
            "name": f"T{i}",
            "park": {"x": 0, "y": 0, "z": 0},
            "offsets": {"x": 0.0, "y": 0.0, "z": 0.0},
        })
    for i, t in enumerate(tools):
        t["index"] = i


# --------------------------------------------------------------------------
# prompt helpers
# --------------------------------------------------------------------------

def _print(msg: str) -> None:
    print(msg)


def _prompt(prompt_text: str, default: str) -> str:
    shown = f" [{default}]" if default not in (None, "") else ""
    raw = input(f"{prompt_text}{shown}: ").strip()
    return raw if raw != "" else default


def _prompt_float(prompt_text: str, default) -> float:
    shown = f" [{default}]"
    while True:
        raw = input(f"{prompt_text}{shown}: ").strip()
        if raw == "":
            return float(default)
        try:
            return float(raw)
        except ValueError:
            print("  ! enter a number (mm)", file=sys.stderr)


def _prompt_int(prompt_text: str, default: int, minimum: int = 1) -> int:
    while True:
        raw = input(f"{prompt_text} [{default}]: ").strip()
        if raw == "":
            return int(default)
        try:
            v = int(raw)
        except ValueError:
            print("  ! enter a whole number", file=sys.stderr)
            continue
        if v < minimum:
            print(f"  ! must be >= {minimum}", file=sys.stderr)
            continue
        return v


def _prompt_choice(prompt_text: str, choices, default) -> str:
    shown = "/".join(choices)
    while True:
        raw = input(f"{prompt_text} [{shown}] (default {default}): ").strip().lower()
        if raw == "":
            return default
        if raw in choices:
            return raw
        print(f"  ! choose one of: {shown}", file=sys.stderr)


def _prompt_yes(prompt_text: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    raw = input(f"{prompt_text} {hint}: ").strip().lower()
    if raw == "":
        return default
    return raw in ("y", "yes")


# --------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------

def _write_validated(data: dict, out_path: str) -> None:
    try:
        jsonschema.validate(data, load_schema())
    except jsonschema.ValidationError as exc:
        where = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ConfigError(f"calibrated config invalid (at {where}): {exc.message}")

    with open(out_path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, default_flow_style=False)


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = val
    return result
