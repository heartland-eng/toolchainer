"""Sequence injector: turn detected boundaries into emitted G-code.

The injector resolves, for each tool-change boundary, the ordered phase list
(explicit ``tool_change.sequence`` wins; otherwise the engine renders a
canonical sequence from the declarative ``motion`` / ``temperature`` / ``purge``
/ ``wipe`` and per-tool ``park``/``offsets`` blocks), substitutes ``${...}``
tokens, and splices the result into the output, preserving every
non-tool-change line verbatim.

Substitution context is built per boundary (DESIGN §4).  Targets are 0-based;
units are mm and °C.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional

from .config import Config
from .errors import InputError
from .parser import Boundary, ParseResult, parse_gcode
from .substitution import substitute_lines

# Canonical phase order for the fallback (no explicit `sequence`) renderer
# (DESIGN §3.8.2).
_DEFAULT_PHASES = [
    "pre_park", "pre_change", "dock", "pickup",
    "activate", "purge", "wipe", "post_change",
]


# --------------------------------------------------------------------------
# Dialects: how the *declarative* fallback renders firmware-specific commands.
# The canonical injection form is explicit `lines` (DESIGN §2.3); the dialect
# table is only a fallback for configs that omit `sequence`.  Klipper is the
# fully-realised target (acceptance contract); other dialects are best-effort.
# --------------------------------------------------------------------------
_DIALECTS = {
    "klipper": {
        "select": "T${tool} ; select tool ${tool}",
        "offset": "SET_GCODE_OFFSET X=${offset_x} Y=${offset_y} Z=${offset_z}",
        "dock": "TC_DOCK TOOL=${prev_tool} ; dock outgoing tool ${prev_tool}",
        "undock": "TC_UNDOCK TOOL=${tool} ; pick up incoming tool ${tool}",
        "cooldown": "M104 S${idle} T${prev_extruder} ; cooldown docked tool ${prev_tool}",
        "select_suffix": "",
    },
    "rrf": {
        "select": "T${tool} ; select tool ${tool}",
        "offset": "G10 P${tool} X${offset_x} Y${offset_y} Z${offset_z} ; tool offsets",
        "dock": "M98 P\"tfree${prev_tool}.g\" ; free outgoing tool ${prev_tool}",
        "undock": "M98 P\"tpost${tool}.g\" ; acquire incoming tool ${tool}",
        "cooldown": "G10 P${prev_tool} R${idle} ; standby outgoing tool ${prev_tool}",
        "select_suffix": " ; (RRF tools are 1-based by default — annotate offset)",
    },
    "marlin": {
        "select": "T${tool} ; select tool ${tool}",
        "offset": "M218 T${tool} X${offset_x} Y${offset_y} Z${offset_z} ; tool offsets",
        "dock": "T${prev_tool} ; park outgoing tool (Marlin native)",
        "undock": "T${tool} ; acquire incoming tool (Marlin native)",
        "cooldown": "M104 T${prev_tool} S${idle} ; standby outgoing tool ${prev_tool}",
        "select_suffix": "",
    },
    "reprap": {
        "select": "T${tool} ; select tool ${tool}",
        "offset": "M218 T${tool} X${offset_x} Y${offset_y} Z${offset_z} ; tool offsets",
        "dock": "T${prev_tool} ; park outgoing tool (RRF native)",
        "undock": "T${tool} ; acquire incoming tool (RRF native)",
        "cooldown": "M104 T${prev_tool} S${idle} ; standby outgoing tool ${prev_tool}",
        "select_suffix": "",
    },
}


@dataclass
class ResolvedChange:
    """A fully-resolved injection for one boundary."""

    boundary: Boundary
    incoming: int
    outgoing: Optional[int]
    is_initial: bool
    purge_amount: Optional[float]
    lines: List[str] = field(default_factory=list)


@dataclass
class ProcessResult:
    output_lines: List[str] = field(default_factory=list)
    changes: List[ResolvedChange] = field(default_factory=list)
    tools_seen: set = field(default_factory=set)
    slicer: Optional[str] = None
    bed_temp: Optional[float] = None
    definitions: dict = field(default_factory=dict)  # returned for --json

    @property
    def text(self) -> str:
        return "\n".join(self.output_lines)


def _dialect(config: Config) -> dict:
    return _DIALECTS.get(config.firmware, _DIALECTS["klipper"])


def _tool_field(config: Config, index: Optional[int], key: str, default: str) -> str:
    tool = config.tool(index) if index is not None else None
    if tool is None:
        return default
    return str(tool.get(key, default))


# --------------------------------------------------------------------------
# Purge resolution (DESIGN §3.6)
# --------------------------------------------------------------------------

def resolve_purge(config: Config, from_tool: Optional[int], to_tool: int) -> Optional[float]:
    """Resolve the purge amount (mm of filament) for a transition.

    Returns ``None`` when purge is disabled (the purge phase is skipped).
    ``method: volume`` converts mm³ to mm using the incoming tool's
    ``filament_diameter``.  Per-pair overrides are first-match-wins; ``from:
    "*"`` (or a missing ``from``) matches any source.
    """
    purge = config.purge
    if not purge or not purge.get("enabled", True):
        return None

    amount = purge.get("default", 0)
    for pair in (purge.get("pairs") or []):
        frm = pair.get("from")
        to = pair["to"]
        frm_matches = (frm == "*") or (frm is None) or (from_tool is not None and frm == from_tool)
        if frm_matches and to == to_tool:
            amount = pair["amount"]
            break

    method = purge.get("method", "length")
    if method == "volume":
        d = _tool_field(config, to_tool, "filament_diameter", "1.75")
        try:
            d = float(d)
        except (TypeError, ValueError):
            d = 1.75
        length = amount / (math.pi * (d / 2.0) ** 2)
        return length
    amount = float(amount)
    # length method: render whole millimetres cleanly (40, not 40.0)
    return int(amount) if amount.is_integer() else amount


# --------------------------------------------------------------------------
# Wipe rendering (DESIGN §3.7) — linear wipes only in v1 (DESIGN §9.1)
# --------------------------------------------------------------------------

def _wipe_lines(config: Config, ctx: dict, dialect: dict) -> List[str]:
    wipe = config.wipe
    if not wipe or not wipe.get("enabled", True):
        return []
    out = []
    fast = ctx.get("fast_speed", 10000)
    out.append(f"G1 X${ctx['wipe_x']} Y${ctx['wipe_y']} F${fast} ; move to wipe point")
    direction = wipe.get("direction", "forward")
    length = wipe.get("length", 20)
    speed = wipe.get("speed", 3000)
    repeats = int(wipe.get("repeats", 1))
    signs = {
        "forward": (1, 0), "backward": (-1, 0),
        "brush_x": (1, 0), "brush_y": (0, 1), "brush_both": (1, 1),
    }
    dx, dy = signs.get(direction, (1, 0))
    this_ctx = dict(ctx)
    this_ctx["wipe_length"] = length
    this_ctx["wipe_speed"] = speed
    for _ in range(repeats):
        out.append(f"G1 X${'+' if dx else ''}{abs(dx) * 0.0}")  # placeholder replaced below
    # We build the stroke lines via explicit substitution to keep +/- signs right.
    return _build_wipe(out, ctx, dx, dy, length, speed, repeats, wipe)


def _build_wipe(lines: List[str], ctx: dict, dx, dy, length, speed, repeats, wipe) -> List[str]:
    # The move-to-point line already rendered; append repeating strokes.
    result = [lines[0]]
    for _ in range(repeats):
        x = ctx["wipe_x"] + dx * length
        y = ctx["wipe_y"] + dy * length
        result.append(f"G1 X{x:.3f} Y{y:.3f} F{speed} ; wipe pass")
        result.append(f"G1 X{ctx['wipe_x']:.3f} Y{ctx['wipe_y']:.3f} F{speed} ; wipe return")
    return result


# --------------------------------------------------------------------------
# Context builder (DESIGN §4)
# --------------------------------------------------------------------------

def build_context(config: Config, incoming: int, outgoing: Optional[int],
                  boundary: Boundary, parse: ParseResult) -> dict:
    ctx: dict = {}

    inc = config.tool(incoming) or {}
    ctx["tool"] = incoming
    ctx["name"] = inc.get("name", f"T{incoming}")
    ctx["extruder"] = inc.get("extruder", f"extruder{incoming}" if incoming else "extruder")
    ctx["temp"] = _resolve_temp(incoming, boundary.temp, inc)

    offs = inc.get("offsets") or {}
    ctx["offset_x"] = offs.get("x", 0.0)
    ctx["offset_y"] = offs.get("y", 0.0)
    ctx["offset_z"] = offs.get("z", 0.0)

    park = inc.get("park") or {}
    ctx["tool_x"] = park.get("x", 0.0)
    ctx["tool_y"] = park.get("y", 0.0)
    ctx["tool_z"] = park.get("z", 0.0)

    ctx["filament_diameter"] = inc.get("filament_diameter", 1.75)

    # wipe / tower coordinate (see §3.7: `${wipe_x}`/`${wipe_y}`)
    tower = (config.purge or {}).get("tower")
    ctx["wipe_x"] = tower.get("x", ctx["tool_x"]) if tower else ctx["tool_x"]
    ctx["wipe_y"] = tower.get("y", ctx["tool_y"]) if tower else ctx["tool_y"]

    # motion
    motion = config.motion or {}
    ctx["safe_z"] = motion.get("safe_z")
    ctx["safe_y"] = motion.get("safe_y")
    ctx["fast_speed"] = motion.get("fast_speed", 10000)
    ctx["path_speed"] = motion.get("path_speed", 900)

    # temperature
    ctx["idle"] = (config.temperature or {}).get("idle")

    # wipe (aliases plus the canonical names)
    wipe = config.wipe or {}
    ctx["wipe_length"] = ctx["length"] = wipe.get("length", 20)
    ctx["wipe_speed"] = ctx["speed"] = wipe.get("speed", 3000)
    ctx["wipe_repeats"] = ctx["repeats"] = wipe.get("repeats", 1)

    # outgoing (parked) tool — only set for a real mechanical change
    if outgoing is not None:
        out = config.tool(outgoing) or {}
        ctx["prev_tool"] = outgoing
        ctx["prev_name"] = out.get("name", f"T{outgoing}")
        ctx["prev_extruder"] = out.get("extruder", f"extruder{outgoing}" if outgoing else "extruder")
        ctx["prev_temp"] = _resolve_temp(outgoing, parse.tool_temps.get(outgoing), out)
        opark = out.get("park") or {}
        ctx["prev_x"] = opark.get("x", 0.0)
        ctx["prev_y"] = opark.get("y", 0.0)
        ctx["prev_z"] = opark.get("z", 0.0)

    # ambient / print state
    ctx["bed_temp"] = boundary.bed_temp
    ctx["layer"] = boundary.layer

    # metadata.*
    for key, val in (config.metadata or {}).items():
        ctx[f"metadata.{key}"] = val

    return ctx


def _resolve_temp(index: int, snapshot: Optional[float], tool: dict) -> Optional[float]:
    val: Optional[float] = None
    if snapshot is not None:
        val = snapshot
    elif "max_temp" in tool:
        val = tool["max_temp"]
    if val is None:
        return None  # unresolved -> exit 4 if referenced
    # render integral temperatures cleanly (230, not 230.0)
    f = float(val)
    return int(f) if f.is_integer() else f


# --------------------------------------------------------------------------
# Sequence resolution
# --------------------------------------------------------------------------

def resolve_sequence(config: Config, ctx: dict, is_initial: bool,
                     outgoing: Optional[int]) -> List[tuple]:
    """Return an ordered list of ``(phase, lines_string)`` to inject.

    Explicit ``tool_change.sequence`` wins and takes full ownership (DESIGN
    §3.8.2).  Otherwise the declarative blocks are rendered into a canonical
    phase order.
    """
    explicit = config.explicit_sequence
    if explicit:
        steps = [(item["phase"], item["lines"]) for item in explicit]
        return _filter_for_initial(config, steps, is_initial)

    steps: List[tuple] = []
    dialect = _dialect(config)
    temp = config.temperature or {}
    purge = config.purge or {}
    wipe = config.wipe or {}

    if ctx.get("safe_z") is not None:
        steps.append(("pre_park", f"G1 Z${{safe_z}} F${{fast_speed}} ; lift to safe Z"))

    if temp.get("pre_change"):
        steps.append(("pre_change", temp["pre_change"]))

    if outgoing is not None:
        steps.append(("dock", (
            f"G1 X${{prev_x}} Y${{prev_y}} F${{fast_speed}} ; travel to outgoing dock\n"
            f"{dialect['dock']}"
        )))
        steps.append(("pickup", (
            f"G1 X${{tool_x}} Y${{tool_y}} F${{fast_speed}} ; travel to incoming dock\n"
            f"{dialect['undock']}"
        )))
        steps.append(("activate", (
            f"{dialect['select']}{dialect.get('select_suffix', '')}\n"
            f"{dialect['offset']}"
        )))
    else:
        steps.append(("activate", (
            f"{dialect['select']}{dialect.get('select_suffix', '')}\n"
            f"{dialect['offset']}"
        )))

    if outgoing is not None and purge.get("enabled", True) and ctx.get("purge") not in (None, ""):
        steps.append(("purge", f"G1 E${{purge}} F600 ; purge ${{purge}} mm"))

    if outgoing is not None and wipe.get("enabled", True):
        steps.append(("wipe", (
            f"G1 X${{wipe_x}} Y${{wipe_y}} F${{fast_speed}} ; move to wipe point"
        )))

    if temp.get("cooldown") and ctx.get("idle") is not None and outgoing is not None:
        steps.append(("post_change_cooldown", dialect["cooldown"]))

    if temp.get("post_change"):
        steps.append(("post_change", temp["post_change"]))

    return _filter_for_initial(config, steps, is_initial)


def _filter_for_initial(config: Config, steps: List[tuple], is_initial: bool) -> List[tuple]:
    """For the initial tool, ``initial: select_only`` keeps only the activate
    and preheat phases (no dock/undock/purge/wipe); ``none`` injects nothing
    (DESIGN §3.8.1)."""
    if not is_initial:
        return steps
    mode = config.initial_mode
    if mode == "none":
        return []
    # select_only: activate + pre_change only
    return [(p, l) for (p, l) in steps if p in ("activate", "pre_change")]


# --------------------------------------------------------------------------
# Top-level post-process
# --------------------------------------------------------------------------

def post_process(text: str, config: Config, *, inject_preamble: bool = True) -> ProcessResult:
    """Run the full pipeline: parse -> detect -> resolve -> inject -> emit."""
    parse = parse_gcode(text, config)
    boundaries = parse.boundaries
    if not boundaries:
        raise InputError("no tool-change boundary detected in input")

    # Build the state machine: track the current tool and decide, per boundary,
    # whether it is the initial selection or a full change (and skip no-ops).
    current = None
    changes: List[ResolvedChange] = []
    seen: set = set()

    for b in boundaries:
        if b.target is None:
            # M6/comment with no resolvable index — cannot act, skip loudly-safe.
            continue
        seen.add(b.target)
        if current is None:
            # first selection: initial handling (DESIGN §2.4 / §3.8.1)
            changes.append(ResolvedChange(b, b.target, None, True, None))
            current = b.target
            continue
        if b.target == current:
            # re-selecting the current tool is a no-op
            continue
        purge_amt = resolve_purge(config, current, b.target)
        changes.append(ResolvedChange(b, b.target, current, False, purge_amt))
        current = b.target

    if not changes:
        raise InputError("no tool change (only a single tool selection) detected")

    # Render each change into substituted lines.
    for ch in changes:
        ctx = build_context(config, ch.incoming, ch.outgoing, ch.boundary, parse)
        ctx["purge"] = ch.purge_amount if ch.purge_amount is not None else None
        steps = resolve_sequence(config, ctx, ch.is_initial, ch.outgoing)
        rendered: List[str] = []
        for _phase, lines in steps:
            rendered.extend(substitute_lines(lines, ctx))
        ch.lines = rendered

    # Assemble output from the *original* lines (boundary line numbers index
    # the original text), then inject the preamble into the assembled output.
    consume_at = {ch.boundary.line: ch for ch in changes if ch.boundary.consume}
    inject_after = {}  # comment origins inject *after* their kept line
    for ch in changes:
        if not ch.boundary.consume:
            inject_after.setdefault(ch.boundary.line, []).append(ch)

    assembled: List[str] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if idx in consume_at:
            for l in consume_at[idx].lines:
                assembled.append(l)
            continue
        assembled.append(line)
        for ch in inject_after.get(idx, []):
            for l in ch.lines:
                assembled.append(l)

    if inject_preamble and config.preamble:
        preamble_lines = substitute_lines(config.preamble, _preamble_context(config))
        assembled = _inject_preamble(assembled, preamble_lines)

    result = ProcessResult(
        output_lines=assembled,
        changes=changes,
        tools_seen=seen,
        slicer=parse.slicer,
        bed_temp=parse.bed_temp,
    )
    return result


def _preamble_context(config: Config) -> dict:
    ctx: dict = {}
    for key, val in (config.metadata or {}).items():
        ctx[f"metadata.{key}"] = val
    motion = config.motion or {}
    ctx["safe_z"] = motion.get("safe_z")
    ctx["safe_y"] = motion.get("safe_y")
    ctx["fast_speed"] = motion.get("fast_speed", 10000)
    ctx["path_speed"] = motion.get("path_speed", 900)
    ctx["idle"] = (config.temperature or {}).get("idle")
    return ctx


def _inject_preamble(lines: List[str], preamble: List[str]) -> List[str]:
    """Insert the preamble after the leading slicer header comment block.

    The slicer 'generated by' line (and any immediately-following ``;`` header
    lines) are kept first so slicer metadata stays at the top; the preamble
    then follows before the real start G-code.
    """
    if not preamble:
        return lines
    if not lines:
        return preamble
    # keep the first line and any consecutive leading comment lines, then inject
    header_end = 0
    if lines[0].lstrip().startswith(";"):
        header_end = 1
        for line in lines[1:]:
            if line.lstrip().startswith(";"):
                header_end += 1
            else:
                break
    return lines[:header_end] + preamble + lines[header_end:]
