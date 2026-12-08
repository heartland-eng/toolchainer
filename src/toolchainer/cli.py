"""Command-line interface for ToolChainer (DESIGN §5).

The stable argparse surface and exit codes are the contract; the ``--help``
text reproduces the design doc.  Exit codes (DESIGN §5.7):

    0 success · 1 usage · 2 config invalid · 3 input/no-change ·
    4 substitution error · 5 printer unreachable
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import Config, load_config, validate_config
from .engine import post_process
from .errors import ToolChainerError, InputError
from .parser import parse_gcode


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 1
    try:
        args.func(args)
    except ToolChainerError as exc:
        print(f"toolchainer: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("toolchainer: interrupted", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toolchainer",
        description="ToolChainer — universal G-code post-processor for tool-changer 3D printers.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", metavar="{post-process,detect,calibrate,validate,list}")

    # -- post-process -----------------------------------------------------
    pp = sub.add_parser(
        "post-process",
        help="Inject tool-change sequences into a sliced G-code file.",
        description="Inject dock/undock, purge, wipe, and temperature sequences at each "
                    "tool-change boundary in a sliced G-code file.",
    )
    pp.add_argument("input", help="Input slicer G-code file (OrcaSlicer / Bambu Studio / "
                                  "PrusaSlicer / SuperSlicer output).")
    pp.add_argument("--config", "-c", required=True,
                    help="System YAML config (configs/<system>.yaml). Required.")
    pp.add_argument("--output", "-o",
                    help="Output file. Default: <input> minus extension + \".tc.gcode\".")
    pp.add_argument("--dry-run", action="store_true",
                    help="Parse and detect, report boundaries, write nothing.")
    pp.add_argument("--in-place", action="store_true",
                    help="Overwrite the input file (implies backup: <input>.bak).")
    pp.add_argument("--no-preamble", action="store_true",
                    help="Do not inject the config preamble.")
    pp.add_argument("--verbose", "-v", action="store_true",
                    help="Log each detected boundary and substituted sequence.")
    pp.add_argument("--json", action="store_true",
                    help="Emit a machine-readable summary (boundaries, tools seen, "
                         "purge amounts) as JSON to stdout instead of text.")
    pp.set_defaults(func=cmd_post_process)

    # -- detect -----------------------------------------------------------
    det = sub.add_parser(
        "detect",
        help="Identify the tool-changer system of a printer/config.",
        description="Identify which tool-changer system a printer (or config) matches.",
    )
    det.add_argument("--printer", "-p",
                     help="Klipper/Moonraker URL (http://host:7125) or RRF URL to "
                          "inspect live macros, tool count, and axis config.")
    det.add_argument("--config", "-c",
                     help="Inspect a local YAML config instead of a live printer.")
    det.add_argument("--json", action="store_true",
                     help="Emit best match as JSON: {\"match\", \"confidence\", \"reason\"}.")
    det.set_defaults(func=cmd_detect)

    # -- calibrate --------------------------------------------------------
    cal = sub.add_parser(
        "calibrate",
        help="Measure and write tool positions, purge, and temps.",
        description="Interactive routine that measures tool park positions, dock/undock "
                    "tests, purge volumes, and temperatures, then writes a valid YAML config.",
    )
    cal.add_argument("--config", "-c", help="Existing YAML to edit in place.")
    cal.add_argument("--from", "-t", dest="from_template", help="Start from a bundled config template "
                                                                 "(e.g. stealthchanger).")
    cal.add_argument("--non-interactive", action="store_true",
                     help="Read measurements from stdin/JSON instead of prompting "
                          "(for scripting and CI).")
    cal.add_argument("--output", "-o", help="Write the new/updated config here "
                                            "(default: alongside --from, or toolchainer.yaml).")
    cal.set_defaults(func=cmd_calibrate)

    # -- validate ---------------------------------------------------------
    val = sub.add_parser(
        "validate",
        help="Validate a system YAML config against the schema.",
        description="Validate a system YAML config against schema/system.schema.json.",
    )
    val.add_argument("--config", "-c", required=True, help="Config file to validate.")
    val.set_defaults(func=cmd_validate)

    # -- list -------------------------------------------------------------
    lst = sub.add_parser(
        "list",
        help="List bundled system configs.",
        description="List bundled system configs (configs/*.yaml) with their metadata name, "
                    "firmware dialect, and tool count.",
    )
    lst.add_argument("--json", action="store_true", help="Emit the list as JSON.")
    lst.set_defaults(func=cmd_list)

    return parser


# --------------------------------------------------------------------------
# post-process
# --------------------------------------------------------------------------

def _read_input(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError as exc:
        raise InputError(f"cannot read input file {path!r}: {exc}")


def _default_output(input_path: str) -> str:
    p = Path(input_path)
    return str(p.with_suffix("")) + ".tc.gcode"


def cmd_post_process(args) -> None:
    config = load_config(args.config)
    text = _read_input(args.input)

    if args.dry_run:
        _dry_run(args, config, text)
        return

    result = post_process(text, config, inject_preamble=not args.no_preamble)

    if args.json:
        print(json.dumps(_summary(result, args), indent=2))
        return

    if args.in_place:
        _backup(args.input)
        out = args.input
    else:
        out = args.output or _default_output(args.input)

    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(result.text)
        fh.write("\n")

    if args.verbose:
        _log_changes(result, config, stream=sys.stderr)
    else:
        print(f"post-processed {args.input} -> {out} "
              f"({len(result.changes)} tool change(s))")


def _dry_run(args, config, text) -> None:
    parse = parse_gcode(text, config)
    if args.json:
        print(json.dumps({
            "slicer": parse.slicer,
            "boundaries": [
                {"line": b.line, "target": b.target, "origin": b.origin}
                for b in parse.boundaries
            ],
            "tool_temps": parse.tool_temps,
            "bed_temp": parse.bed_temp,
        }, indent=2))
        return
    if not parse.boundaries:
        raise InputError("no tool-change boundary detected in input")
    print(f"slicer: {parse.slicer or '(unknown)'}")
    for b in parse.boundaries:
        print(f"  line {b.line}: -> T{b.target} ({b.origin})")


def _backup(path: str) -> None:
    import shutil
    shutil.copy2(path, path + ".bak")


def _summary(result, args) -> dict:
    changes = []
    for ch in result.changes:
        changes.append({
            "line": ch.boundary.line,
            "from": ch.outgoing,
            "to": ch.incoming,
            "origin": ch.boundary.origin,
            "initial": ch.is_initial,
            "purge": ch.purge_amount,
        })
    return {
        "input": args.input,
        "config": args.config,
        "slicer": result.slicer,
        "bed_temp": result.bed_temp,
        "tool_changes": changes,
        "tools_seen": sorted(result.tools_seen),
    }


def _log_changes(result, config, stream) -> None:
    print(f"slicer: {result.slicer or '(unknown)'}", file=stream)
    for ch in result.changes:
        label = "initial selection" if ch.is_initial else f"T{ch.outgoing} -> T{ch.incoming}"
        print(f"=== {label} (line {ch.boundary.line}) ===", file=stream)
        for line in ch.lines:
            print(f"    {line}", file=stream)


# --------------------------------------------------------------------------
# validate / list
# --------------------------------------------------------------------------

def cmd_validate(args) -> None:
    validate_config(args.config)
    print(f"OK: {args.config} is valid")


def cmd_list(args) -> None:
    configs = _find_configs()
    rows = []
    for path in sorted(configs):
        try:
            c = load_config(path)
            rows.append({
                "file": str(path),
                "name": c.metadata.get("name"),
                "firmware": c.firmware,
                "tool_count": len(c.tools),
            })
        except ToolChainerError as exc:
            rows.append({"file": str(path), "error": str(exc)})
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    for r in rows:
        if "error" in r:
            print(f"{r['file']}: ERROR {r['error']}")
        else:
            print(f"{r['file']}: {r['name']} ({r['firmware']}, {r['tool_count']} tools)")


def _find_configs() -> list:
    """Return the bundled ``configs/*.yaml`` paths (repo-resolved, best-effort)."""
    found = []
    here = Path(__file__).resolve().parent
    for base in (here.parent.parent / "configs", here.parent / "configs"):
        if base.is_dir():
            found.extend(sorted(base.glob("*.yaml")))
    return found


# --------------------------------------------------------------------------
# detect / calibrate (thin dispatch — real implementation is a separate task)
# --------------------------------------------------------------------------

def cmd_detect(args) -> None:
    from .detect import run
    run(args)


def cmd_calibrate(args) -> None:
    from .calibrate import run
    run(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
