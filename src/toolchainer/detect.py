"""`toolchainer detect` — identify which tool-changer system a printer/config is.

The full live-printer probing (Klipper Moonraker API / RRF HTTP) lands in a
follow-up task.  This module implements the contract surface now:

* ``--config`` — inspect a local YAML config and report its identity from
  ``metadata.detect_hints`` / ``metadata.name`` (always works, never blocks).
* ``--printer`` — probe a live printer; when it is unreachable, print the manual
  instructions (which macros / tool count to check) instead of guessing, and
  exit with code 5 (DESIGN §5.7), never fabricating a result.
"""

from __future__ import annotations

import json
import sys

from .config import load_config
from .errors import PrinterUnreachableError


def run(args) -> None:
    if args.config:
        _from_config(args)
    else:
        _from_printer(args)


def _from_config(args) -> None:
    config = load_config(args.config)
    hints = (config.metadata or {}).get("detect_hints") or {}
    match = {
        "match": config.metadata.get("name"),
        "confidence": "exact",
        "reason": "inspection of local config metadata.detect_hints",
        "macros": hints.get("macros"),
        "tool_count": hints.get("tool_count") or len(config.tools),
    }
    if args.json:
        print(json.dumps(match, indent=2))
    else:
        print(f"match: {match['match']} ({match['confidence']})")
        if match["macros"]:
            print(f"  macros: {', '.join(match['macros'])}")
        print(f"  tool count: {match['tool_count']}")


def _from_printer(args) -> None:
    url = args.printer
    result = _probe(url)
    if result is None:
        raise PrinterUnreachableError(
            f"could not reach printer at {url}. To identify your tool-changer manually:\n"
            "  1. list the tool-change macros (Klipper: SELECT_TOOL / TC_DOCK / "
            "TC_UNDOCK / CHANGE_TOOL; RRF: M563 / tfree / tpre / tpost).\n"
            "  2. count the tool slots (tools array length / G10 P<n> entries).\n"
            "  3. note the axis/dock config (params_safe_y, park X/Y/Z).\n"
            "  then match against `toolchainer list`."
        )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"match: {result.get('match')} (confidence {result.get('confidence')})")


def _probe(url: str):
    """Best-effort reachability probe; returns None if unreachable."""
    import urllib.request

    try:
        urllib.request.urlopen(url, timeout=3.0)
    except Exception:
        return None
    # Full macro/tool introspection of a live printer is implemented in a
    # follow-up; a reachable-but-unclassified printer is still a no-guess result.
    return None
