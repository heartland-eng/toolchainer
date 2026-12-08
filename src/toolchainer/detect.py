"""`toolchainer detect` — identify which tool-changer system a printer/config is.

Two entry paths (DESIGN §5.3):

* ``--config PATH`` — inspect a local YAML config and report its identity from
  ``metadata.detect_hints`` / ``metadata.name`` (always works, never blocks).
* ``--printer URL`` — probe a live printer over Klipper/Moonraker HTTP or
  RepRapFirmware's HTTP object model, gather firmware / macro / tool-count /
  axis signals, and score them against the bundled ``configs/*.yaml``
  ``detect_hints``.  Returns the best-matching config name and confidence, or
  an actionable recommendation when nothing matches.

Both paths degrade gracefully: a reachable-but-unclassifiable printer yields a
*recommendation* (never a fabricated match), and an unreachable printer prints
the manual instructions and exits with code 5 (DESIGN §5.7).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterable, Optional

from .config import load_config
from .errors import PrinterUnreachableError

# Firmware dialects ToolChainer understands (matches the schema enum).
_KNOWN_FIRMWARE = {"klipper", "rrf", "reprap", "marlin"}

# Per-request timeout when probing a live printer (seconds).
_TIMEOUT = 3.0

# Confidence thresholds (0..100): high = confident; low = weak guess.
_CONFIDENCE = ((70, "high"), (45, "medium"), (25, "low"))


def run(args) -> None:
    if args.config:
        _from_config(args)
    else:
        _from_printer(args)


# --------------------------------------------------------------------------
# --config path
# --------------------------------------------------------------------------

def _from_config(args) -> None:
    config = load_config(args.config)
    metadata = config.metadata or {}
    hints = metadata.get("detect_hints") or {}
    match = {
        "match": metadata.get("name"),
        "confidence": "exact",
        "score": 100,
        "reason": "inspection of local config metadata.detect_hints",
        "firmware": config.firmware,
        "tool_count": hints.get("tool_count") or len(config.tools),
        "macros_found": hints.get("macros") or [],
    }
    _emit(args, match)


# --------------------------------------------------------------------------
# --printer path
# --------------------------------------------------------------------------

def _from_printer(args) -> None:
    url = args.printer
    try:
        signals = probe_printer(url)
    except PrinterUnreachableError:
        raise
    except Exception as exc:  # any probe hiccup -> degraded path, never a traceback
        raise PrinterUnreachableError(
            f"could not inspect printer at {url} ({exc}).\n{_MANUAL_INSTRUCTIONS}"
        )

    match = match_signals(signals, known_systems())
    match["url"] = url
    _emit(args, match)


def _emit(args, match: dict) -> None:
    if args.json:
        print(json.dumps(match, indent=2))
        return
    conf = match.get("confidence")
    name = match.get("match")
    if name:
        print(f"match: {name} ({conf})")
        if isinstance(match.get("score"), (int, float)):
            print(f"  score: {match['score']:.0f}/100")
    if match.get("firmware"):
        print(f"  firmware: {match['firmware']}")
    if match.get("tool_count") is not None:
        print(f"  tool count: {match['tool_count']}")
    if match.get("macros_found"):
        print(f"  macros matched: {', '.join(match['macros_found'])}")
    if match.get("reason"):
        print(f"  {match['reason']}")
    if match.get("recommendation"):
        print(match["recommendation"])


# --------------------------------------------------------------------------
# Live-printer probing
# --------------------------------------------------------------------------

def probe_printer(url: str) -> dict:
    """Probe *url* and return a signals dict.

    Raises :class:`PrinterUnreachableError` when the host cannot be reached or
    identified as either Klipper/Moonraker or RepRapFirmware.
    """
    base = url.rstrip("/")
    if "://" not in base:
        base = "http://" + base  # be forgiving about the scheme

    for probe in (_probe_moonraker, _probe_rrf):
        try:
            signals = probe(base)
        except urllib.error.URLError:
            continue
        except PrinterUnreachableError:
            continue
        except Exception:
            continue
        if signals.get("firmware"):
            return signals

    raise PrinterUnreachableError(
        f"could not reach a Klipper/Moonraker or RRF printer at {url}.\n"
        f"{_MANUAL_INSTRUCTIONS}"
    )


def _probe_moonraker(base: str) -> dict:
    """Gather Klipper signals from a Moonraker installation."""
    si = _http_json(f"{base}/server/info")
    result = si.get("result") if isinstance(si, dict) else None
    if not result or "klippy_connected" not in result:
        # Not Moonraker (it is the only server exposing /server/info + /printer/info).
        raise PrinterUnreachableError("not a Moonraker host")

    macros = _moonraker_gcode_macros(base)
    return {
        "firmware": "klipper",
        "macros": set(macros),
        "tool_count": _moonraker_tool_count(base),
        "axes": _moonraker_axes(base),
        "macros_raw": sorted(macros),
    }


def _moonraker_gcode_macros(base: str) -> list:
    status = _http_json(f"{base}/printer/objects/query?gcode_macros")
    macros = (status or {}).get("result", {}).get("status", {}).get("gcode_macros", {})
    return sorted(macros.keys())


def _moonraker_tool_count(base: str) -> Optional[int]:
    status = _http_json(f"{base}/printer/objects/query?heaters")
    heaters = (status or {}).get("result", {}).get("status", {}).get("heaters", {})
    avail = heaters.get("available_heaters") or []
    n = sum(1 for h in avail if re.match(r"^extruder\d*$", h)) or None

    # Cross-check configfile [extruder]/[extruderN]/[tool N] sections (source of truth).
    cf = _http_json(f"{base}/printer/objects/query?configfile")
    cfg = (cf or {}).get("result", {}).get("status", {}).get("configfile", {}).get("config", {})
    if cfg:
        extruder_secs = {s for s in cfg if re.match(r"^extruder\d*$", s)}
        tool_secs = {s for s in cfg if re.match(r"^\[tool \d+\]$", s)}
        combined = max(len(extruder_secs), len(tool_secs)) or None
        n = combined or n
    return n


def _moonraker_axes(base: str) -> dict:
    status = _http_json(f"{base}/printer/objects/query?toolhead")
    amax = (status or {}).get("result", {}).get("status", {}).get("toolhead", {}).get(
        "axis_maximum", {}
    )
    return {k: v for k, v in (amax or {}).items() if isinstance(k, str) and k in "xyz"}


def _probe_rrf(base: str) -> dict:
    """Gather RepRapFirmware signals via the HTTP object model."""
    om = _http_json(f"{base}/rr_status?type=3") or _http_json(f"{base}/rr_model")
    if not isinstance(om, dict):
        raise PrinterUnreachableError("not an RRF host")

    fw = str(om.get("firmwareName") or "")
    if not fw:
        raise PrinterUnreachableError("unrecognised firmware")

    tools = om.get("tools") or []
    tool_count = len(tools) or None
    if tool_count is None:
        heaters = om.get("heat", {}).get("heaters") or []
        names = [h.get("name", "") for h in heaters if isinstance(h, dict)]
        tool_count = sum(1 for nm in names if nm.lower().startswith(("tool", "extruder"))) or None

    axes = {
        a.get("letter"): a.get("max")
        for a in (om.get("move", {}).get("axes") or [])
        if isinstance(a, dict) and a.get("letter") in "xyz"
    }

    return {
        "firmware": "rrf",
        "macros": set(_rrf_macros(base)),
        "tool_count": tool_count,
        "axes": axes,
        "macros_raw": _rrf_macros(base),
    }


def _rrf_macros(base: str) -> list:
    """RRF macros are ``.g`` files under ``/sys`` and ``/macros``."""
    names = []
    for d in ("/sys", "/macros"):
        listing = _http_json(f"{base}/rr_files?dir={d}") or []
        for entry in listing:
            nm = entry.get("name") if isinstance(entry, dict) else str(entry)
            if nm and nm.endswith(".g"):
                names.append(nm[:-2])
    return sorted(set(names))


def _http_json(url: str):
    """GET *url* and return parsed JSON, or None on any error.

    HTTP 4xx/5xx, bad JSON, and network ``URLError`` all become ``None``: the
    probe stages treat ``None`` as "this host is not that firmware" and fall
    through, and the final aggregated message reports unreachability.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "toolchainer/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.HTTPError, ValueError, urllib.error.URLError):
        return None


# --------------------------------------------------------------------------
# Matching against bundled configs
# --------------------------------------------------------------------------

def known_systems() -> list:
    """Return candidate dicts from the bundled ``configs/*.yaml`` detect hints."""
    from .cli import _find_configs  # deferred import: cli imports us lazily too

    out = []
    for path in sorted(_find_configs()):
        if ".example." in Path(path).name:
            continue  # the example mirrors a real config; don't double-score it
        try:
            cfg = load_config(path)
        except Exception:
            continue
        hints = (cfg.metadata or {}).get("detect_hints") or {}
        if not hints:
            continue  # nothing to detect from
        out.append({
            "file": Path(path).name,
            "name": cfg.metadata.get("name"),
            "firmware": cfg.firmware,
            "macros": [m.upper() for m in (hints.get("macros") or [])],
            "tool_count": hints.get("tool_count") or len(cfg.tools),
        })
    return out


def match_signals(signals: dict, candidates: Iterable[dict]) -> dict:
    """Score *signals* against *candidates*; return a match/recommendation dict.

    Pure and side-effect free so it can be unit-tested without a printer.
    """
    seen_macros = {m.upper() for m in (signals.get("macros") or set())}
    fw_s = signals.get("firmware")
    tc_s = signals.get("tool_count")

    scored = []
    for c in candidates:
        score, reasons, positive = _score(c, fw_s, tc_s, seen_macros)
        scored.append((score, c, reasons, positive))

    if not scored:
        return _recommendation(signals)

    scored.sort(key=lambda t: t[0], reverse=True)
    best_score, best, reasons, positive = scored[0]

    if not positive:
        return _recommendation(signals)

    confidence = "low"
    for threshold, label in _CONFIDENCE:
        if best_score >= threshold:
            confidence = label
            break

    return {
        "match": best["name"],
        "file": best["file"],
        "confidence": confidence,
        "score": round(best_score, 1),
        "firmware": signals.get("firmware"),
        "tool_count": signals.get("tool_count"),
        "macros_found": _hits(best, signals),
        "reason": "; ".join(reasons) if reasons else "no direct evidence",
        "recommendation": (
            f"\nNext step: run `toolchainer calibrate --from {best['file'].split('.')[0]}` "
            f"to generate a measured config for this printer."
        ),
    }


def _score(c, fw_s, tc_s, seen_macros):
    score = 0.0
    reasons = []
    fw_c = c.get("firmware")
    if fw_s and fw_c:
        if fw_s == fw_c:
            score += 20
            reasons.append(f"firmware {fw_s} matches")
        elif fw_s in _KNOWN_FIRMWARE:
            score -= 40
            reasons.append(f"firmware {fw_s} != config {fw_c}")

    hint_macros = c.get("macros") or []
    hits = [m for m in hint_macros if m in seen_macros]
    if hint_macros:
        score += 40.0 * (len(hits) / len(hint_macros))
        if hits:
            reasons.append(f"{len(hits)}/{len(hint_macros)} detect hints present")

    tc_c = c.get("tool_count")
    if tc_c and tc_s is not None:
        if int(tc_c) == int(tc_s):
            score += 20
            reasons.append(f"tool count {tc_s} matches")
        else:
            score -= 10
            reasons.append(f"tool count {tc_s} != {tc_c}")

    # positive evidence: at least one macro hit, or a firmware-and-toolcount match.
    positive = bool(hits) or (
        fw_s and fw_c and fw_s == fw_c
        and tc_c and tc_s is not None and int(tc_c) == int(tc_s)
    )
    return score, reasons, positive


def _hits(c, signals) -> list:
    seen = {m.upper() for m in (signals.get("macros") or set())}
    return [m for m in (c.get("macros") or []) if m in seen]


def _recommendation(signals) -> dict:
    fw = signals.get("firmware") or "unknown firmware"
    tc = signals.get("tool_count")
    n_macros = len(signals.get("macros") or set())
    return {
        "match": None,
        "confidence": "none",
        "score": 0,
        "firmware": signals.get("firmware"),
        "tool_count": tc,
        "macros_found": sorted(signals.get("macros") or set()),
        "reason": (
            f"no confident match for {fw} with {tc if tc is not None else 'unknown'} tool(s) "
            f"and {n_macros} macro(s)"
        ),
        "recommendation": (
            f"\nNo bundled config matched. To identify your tool-changer manually:\n"
            f"{_MANUAL_INSTRUCTIONS}"
        ),
    }


_MANUAL_INSTRUCTIONS = (
    "  1. list the tool-change macros (Klipper: SELECT_TOOL / TC_DOCK / TC_UNDOCK /\n"
    "     CHANGE_TOOL; RRF: M563 / tfree / tpre / tpost).\n"
    "  2. count the tool slots (tools array length / G10 P<n> entries).\n"
    "  3. note the axis/dock config (park X/Y/Z, safe Z).\n"
    "  then match against `toolchainer list` and `toolchainer calibrate --from <name>`."
)
