# ToolChainer — Design Doc: YAML Schema & CLI Architecture

**Status:** v1 design (contract for implementation tasks)
**Audience:** the two consumer tasks — the core post-processor engine (`t_967d2fb2`) and the
pre-built config author (`t_44f1d551`) — plus the `detect`/`calibrate` CLIs (`t_7a5b9657`).

This document is the single source of truth. If a field or behaviour is ambiguous elsewhere,
this document wins.

---

## 1. What ToolChainer is

A slicer-agnostic G-code post-processor for **tool-changer** 3D printers
(StealthChanger, TapChanger, INDX, MedusaHC, CxChanger, YUDX, …). Slicers do not natively
support these machines, so each printer project ships its own hand-rolled macro set and
post-processing script. ToolChainer is one CLI that reads an ordinary
OrcaSlicer / Bambu Studio / PrusaSlicer file, recognises tool-change events, and inserts the
correct dock/undock, purge, wipe, and temperature-management G-code for any configured system.

The pipeline is:

```
input.gcode ──▶ parse ──▶ detect boundaries ──▶ resolve config ──▶ inject sequences ──▶ output.gcode
```

The **config** is a YAML file (`configs/<system>.yaml`) that describes one tool-changer system.
The **engine** reads the config, detects tool changes in the input, and injects the configured
sequence at each boundary, substituting per-tool and per-transition values into templates.

---

## 2. Hard design rules (read first)

These are load-bearing decisions. Everything else follows from them.

1. **`${...}` is ToolChainer's token; `{...}`/`{% ... %}` is the firmware's.** Template strings
   in config files are *G-code to be emitted*, so they may legitimately contain Klipper Jinja
   (`{% set x = ... %}`, `{sensor.temperature}`) or RRF meta expressions (`{...}`) that must pass
   through **verbatim** to the output. ToolChainer performs substitution ONLY on `${...}`
   tokens and leaves firmware expressions untouched. This avoids the class of bug where a
   post-processor mangles firmware Jinja.
2. **Tool indices are 0-based** (`T0`, `T1`, …), matching Klipper's `[tool T0]` / `T0` macro
   convention and the `T[index]` placeholder family in PrusaSlicer/OrcaSlicer/SuperSlicer.
3. **`lines` templates are the canonical injection form.** A sequence phase is a list of raw
   G-code / macro-call lines. `motion`, `purge`, `wipe`, and per-tool `park`/`offsets` are
   *declarative* blocks the engine can render into lines when a config omits an explicit
   `sequence`. This keeps the engine's acceptance test simple ("emits G-code that runs on
   Klipper") while still allowing fully declarative configs.
4. **The first tool selection is not a mechanical change.** Nothing is docked yet, so the
   default `initial: select_only` emits only the activation (select tool + apply offsets +
   preheat), never a full dock/undock. Mid-print changes emit the full `sequence`.
5. **Units are millimetres and degrees Celsius throughout** (docks, offsets, purge length,
   wipe length). Temperatures in `°C`, speeds in `mm/s`, filament in `mm` diameter.

---

## 3. YAML config schema

The formal contract is `schema/system.schema.json` (JSON Schema draft-07). A fully-commented
worked example is `configs/stealthchanger.example.yaml`. The schema below is normative
summaries; the JSON Schema is authoritative for validation.

### 3.1 Top level

| Key | Type | Required | Meaning |
|---|---|---|---|
| `version` | int (`1`) | yes | Schema version. Only `1` exists. |
| `metadata` | object | yes | Identity + detection hints (see 3.2). |
| `preamble` | string (multi-line) | no | Injected once after the slicer start G-code. |
| `tools` | array | yes | One entry per physical tool slot (see 3.3). |
| `motion` | object | no | Declarative dock geometry (see 3.4). |
| `temperature` | object | no | Parked-tool standby + pre/post-change (see 3.5). |
| `purge` | object | no | Purge amounts, incl. per-pair (see 3.6). |
| `wipe` | object | no | Wipe pattern (see 3.7). |
| `tool_change` | object | yes | Detection + injection rules (see 3.8). |
| `plugins` | array | no | Runtime extensions (see §7). |

### 3.2 `metadata`

```yaml
metadata:
  name: "StealthChanger 4-tool (Klipper, ModularDock)"   # required; shown by detect
  description: "Voron toolchanger, Modular Dock"
  firmware: klipper            # required; klipper | rrf | reprap | marlin
  author: "community config"
  detect_hints:                # optional; used by `toolchainer detect`
    macros: ["SELECT_TOOL", "TC_DOCK", "TC_UNDOCK"]
    tool_count: 4
```

`firmware` selects the **dialect**, which changes how macro calls and temperature commands are
rendered when the config uses declarative blocks rather than explicit `lines`:

- `klipper` → `T<n>`, `M104 S{n} T{n}`, macro calls as `MACRO_NAME KEY=value`.
- `rrf` (RepRapFirmware) → `T<n>` where tools are 0-based by default, `M568 P{extruder} S{temp}`,
  G10 tool offsets, `T-1` to free the current tool.
- `marlin` → `T<n>`, `M104 T<n> S{n}`, `Gcode` offsets via `M218`.

### 3.3 `tools` (array)

```yaml
tools:
  - index: 0                    # required; 0-based, matches T-code
    name: T0                    # display name
    extruder: extruder          # firmware heater/extruder object name
    park: { x: 0, y: 0, z: 0 }  # required; absolute dock coordinate (mm)
    offsets: { x: 0, y: 0, z: 0 }  # required; nozzle offset vs tool 0 (mm)
    min_temp: 0
    max_temp: 290
    filament_diameter: 1.75     # mm; for purge method:volume conversion (default 1.75)
```

- `park` is the *absolute* position (in machine coordinates) where the tool mounts into its dock.
  The engine substitutes these into `dock`/`pickup` templates as `${tool_x}` etc. It is the same
  information StealthChanger stores as `params_park_x/y/z` per `[tool Tn]`.
- `offsets` capture per-tool nozzle-orifice offsets relative to tool 0 (StealthChanger's
  `gcode_x_offset`/`gcode_y_offset`/`gcode_z_offset`; TapChanger's `tool.offset`). These are
  emitted as the active tool's offset so every tool prints into one shared coordinate space.

### 3.4 `motion` (declarative dock geometry)

```yaml
motion:
  safe_z: 50          # Z lift clear of parked tools before lateral travel (mm)
  safe_y: 120         # Y position clear of the backs of docked tools (mm)
  fast_speed: 10000   # travel speed outside the dock (mm/s)
  path_speed: 900     # speed during docked pickup/dropoff (mm/s)
```

These values feed `${safe_z}`, `${fast_speed}`, `${path_speed}` tokens and the default
renderer. StealthChanger's `params_safe_y`, `params_fast_speed`, `params_path_speed` map here;
the sequential dropoff/pickup waypoint paths map to the default `dock`/`pickup` sequence phases
(§3.8.2), which use `path_speed` when moving within the dock.

### 3.5 `temperature`

```yaml
temperature:
  idle: 150            # parked tools cool to this while docked (reduces ooze)
  cooldown: true       # emit M104 S${idle} for the tool just docked
  pre_change: |        # template: injected BEFORE the outgoing tool is docked
    M104 S${temp} T${extruder} ; preheat incoming tool ${tool}
    M400
  post_change: |       # template: injected AFTER pickup (stabilise)
    M109 S${temp} ; wait for incoming tool to reach ${temp}C
```

- `idle` corresponds to the "idle temperature" / ooze-prevention concept in the slicer docs
  (below extrusion temperature so parked filament does not ooze or degrade).
- `pre_change` pre-heats the incoming tool so it reaches temperature during the mechanical
  change (the `M104 S{temperature[next_extruder]} T[next_extruder]` line slicers already emit —
  the config restates it so it can also be *reordered* relative to docking).
- `post_change` is where the `M109` temperature-wait lives (wait for the incoming heater before
  resuming extrusion). These two blocks are **phase sugar**: they map onto `pre_change` /
  `post_change` sequence phases (§3.8.2). If a config supplies an explicit `tool_change.sequence`
  that includes those phases, the `sequence` wins.

### 3.6 `purge`

```yaml
purge:
  enabled: true
  method: length            # length (mm filament) | volume (mm^3)
  default: 40               # amount used when no pair matches
  pairs:                    # per-transition overrides; first match wins
    - { from: 0, to: 2, amount: 60 }
    - { from: "*", to: 3, amount: 50 }
  tower: { x: 250, y: 20 }  # prime/wipe tower location (info for wipe)
```

- `method: length` pushes `G1 E${purge}` directly with `${purge}` in mm (M83 relative mode).
  `method: volume` converts mm³ → mm using `${filament_diameter}` before substitution
  (`length = volume / (π·(d/2)²)`).
- `from: "*"` is a wildcard matching any source tool. E.g. changing into a light-material tool
  needs more purge regardless of source.
- `tower` is informational: it supplies the wipe coordinate (`${wipe_x}`, `${wipe_y}`) and
  documents where the prime tower lives. It is the `wipe_tower_x`/`wipe_tower_y` concept.

### 3.7 `wipe`

```yaml
wipe:
  enabled: true
  direction: brush_x        # forward | backward | brush_x | brush_y | brush_both
  length: 20                # mm per pass
  speed: 3000               # mm/s
  repeats: 1                # passes
```

`direction` is a shorthand the default renderer expands into linear G1 moves relative to the
current position (or the wipe/tower point). `brush_x`/`brush_y` indicate a fixed dock-mounted
brush axis; `forward`/`backward` are free linear wipes. Configs needing something exotic supply
a custom `wipe` sequence phase instead (see §3.8).

### 3.8 `tool_change`

```yaml
tool_change:
  detect:
    t_code: true            # detect standalone T<n> lines
    m6: false               # detect M6 (RRF/older Marlin)
    comments: ["; CHANGE_TOOL"]   # optional comment markers (substring match)
  initial: select_only      # select_only | none  (how to treat the first T-code)
  sequence:                 # ordered phases (see below); omit to use engine defaults
    - { phase: pre_park, lines: "G1 Z${safe_z} F600" }
    - { phase: dock,    lines: "TC_DOCK TOOL=${prev_tool}" }
    - { phase: pickup,  lines: "TC_UNDOCK TOOL=${tool}\nT${tool}" }
    - { phase: activate, lines: "SET_GCODE_OFFSET X=${offset_x} Y=${offset_y} Z=${offset_z}" }
    - { phase: purge,   lines: "G1 E${purge} F600" }
    - { phase: wipe,    lines: "G1 X${wipe_x} Y${wipe_y} F${fast_speed}" }
```

#### 3.8.1 `detect` — how a boundary is found (the contract, in detail)

A **tool-change boundary** is any of:

1. **T-code** (`t_code: true`): a line whose *first* word is `T<digits>`, e.g. `T1`, optionally
   followed by more words or a comment (`T1 ; change tool`). **Crucially, the `T` *parameter*
   on `M104 S230 T1` / `M109 … T1` is NOT a change** — those lines are preheat/wait with a tool
   argument, and the detector ignores T-parameters on M-codes. Only a leading `Tn` selects a tool.
2. **M6** (`m6: true`): an `M6` tool-change command (RRF and older Marlin). Because M6 carries no
   index, the detector pairs it with the most recent preceding `T<n>` (or the `T` parameter on
   the same line) to know which tool is selected.
3. **Comment marker**: any comment whose text contains one of the `comments` substrings
   (case-insensitive), e.g. `; CHANGE_TOOL` or `; toolchange T1`. The value after the marker may
   carry the target index; if it does not, the following `T<n>` resolves it.

**Slicer-agnostic behaviour.** OrcaSlicer / Bambu Studio / PrusaSlicer all ultimately emit the
same boundary shape for tool-changers — a preheat `M104 S{temp} T{next}`, optionally a move to
the wipe tower, then a leading `T{next}` — because that is what the `Tool change G-code` field
produces. The detector keys only on the leading `Tn` (and optional `M6`/comments), never on
slicer-specific header text, so it does not care whose file it is. The engine may still *record*
the slicer (from the `; generated by …` header) for `--verbose` reporting.

**State tracking.** The detector maintains the currently-active tool index. The **first**
leading `Tn` transitions from "no tool" → `n` and is treated per `initial`:

- `select_only` (default): emit the `activate` phase (select + offsets) and `pre_change`
  preheat, but **no** dock/undock motion.
- `none`: record state, inject nothing for the initial tool.

Every subsequent leading `Tn` (or `M6` resolving to a different tool) is a full change and emits
the whole `sequence`. A `Tn` that re-selects the *current* tool is a no-op (skipped).

#### 3.8.2 `sequence` — what is injected

An ordered list of `{ phase, lines }` steps. `phase` is one of the fixed set:

| Phase | Purpose | Typical tokens |
|---|---|---|
| `pre_park` | lift/move to safe Z before docking | `${safe_z}`, `${fast_speed}` |
| `dock` | dock the **outgoing** tool | `${prev_tool}`, `${prev_x/y/z}` |
| `pickup` | pick up the **incoming** tool | `${tool}`, `${tool_x/y/z}`, `${path_speed}` |
| `activate` | select incoming tool + apply offsets | `${tool}`, `${offset_x/y/z}` |
| `purge` | prime the nozzle / tower | `${purge}` |
| `wipe` | break the ooze string | `${wipe_*}`, `${length}`, `${speed}` |
| `pre_change` | preheat incoming (pre-dock) | `${temp}`, `${extruder}` |
| `post_change` | stabilise temperature (post-pickup) | `${temp}` |

`lines` is a **single string** (multi-line allowed via `|` block) of template lines; each line is
emitted verbatim after `${...}` substitution. A config may also express each phase as a bare
string (list of lines).

**Default sequence (when `sequence` is omitted).** The engine falls back to a canonical sequence
rendered from the declarative blocks:

```
pre_park   → G1 Z${safe_z} F${fast_speed}
temperature.pre_change, if set → its lines
dock       → travel to ${prev_x},${prev_y} then emit dock (dialect-dependent; Klipper: TC_DOCK TOOL=${prev_tool})
pickup     → travel to dock of ${tool}, emit undock, then T${tool}
activate   → SET_GCODE_OFFSET X=${offset_x} Y=${offset_y} Z=${offset_z}
purge      → G1 E${purge} F600   (if purge.enabled)
wipe       → wipe moves          (if wipe.enabled)
temperature.post_change, if set → its lines
```

A config that provides an explicit `sequence` takes full ownership and overrides both the
default phases and any `temperature.pre_change`/`post_change` blocks.

---

## 4. Variable substitution language

Substitution happens at **post-process time** on every template line. Tokens are `${name}`
(no whitespace). Unknown tokens are a **hard error** (fail fast) rather than silently emitted
empty — a typo means a broken print, so we fail loudly.

| Token | Meaning |
|---|---|
| `${tool}` | incoming (target) tool index, 0-based |
| `${name}` | incoming tool `name` (e.g. `T1`) |
| `${extruder}` | incoming tool's firmware extruder name |
| `${temp}` | target temperature of the incoming tool (°C) |
| `${prev_tool}` | outgoing tool index (parked one) |
| `${prev_name}` | outgoing tool `name` |
| `${prev_extruder}` | outgoing tool's firmware extruder name |
| `${prev_temp}` | outgoing tool's last/standby temperature (°C) |
| `${tool_x}` `${tool_y}` `${tool_z}` | incoming tool's `park` coordinates |
| `${prev_x}` `${prev_y}` `${prev_z}` | outgoing tool's `park` coordinates |
| `${offset_x}` `${offset_y}` `${offset_z}` | incoming tool's `offsets` |
| `${purge}` | resolved purge amount for this transition (mm or mm³ per `method`) |
| `${idle}` | `temperature.idle` |
| `${safe_z}` `${fast_speed}` `${path_speed}` | `motion.*` values |
| `${wipe_x}` `${wipe_y}` | wipe/tower coordinate (`purge.tower`, else current position) |
| `${wipe_length}` `${wipe_speed}` `${wipe_repeats}` | `wipe.*` values (also `${length}`, `${speed}`, `${repeats}`) |
| `${filament_diameter}` | tool's filament diameter (mm) |
| `${bed_temp}` | detected/extracted bed temperature (°C), best-effort |
| `${layer}` | current layer index, best-effort (from `;LAYER_CHANGE` markers) |
| `${metadata.<key>}` | any top-level `metadata` field, e.g. `${metadata.name}` |

**Firmware templates pass through untouched:** `{...}`, `{% ... %}`, and RRF `{...}` are
copied literally. Only `${...}` is expanded.

---

## 5. CLI surface

Top-level command `toolchainer`. All argument names below are the actual argparse surface the
implementing task should produce; the `--help` text is illustrative and should be reproduced
verbatim.

### 5.1 `toolchainer` (root)

```
usage: toolchainer [-h] [--version] {post-process,detect,calibrate,validate,list} ...

ToolChainer — universal G-code post-processor for tool-changer 3D printers.

positional arguments:
  {post-process,detect,calibrate,validate,list}
    post-process        Inject tool-change sequences into a sliced G-code file.
    detect              Identify the tool-changer system of a printer/config.
    calibrate           Measure and write tool positions, purge, and temps.
    validate            Validate a system YAML config against the schema.
    list                List bundled system configs.

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
```

### 5.2 `toolchainer post-process`

```
usage: toolchainer post-process [-h] --config CONFIG [--output OUTPUT]
                                [--dry-run] [--in-place] [--no-preamble]
                                [--verbose] [--json] input

Inject dock/undock, purge, wipe, and temperature sequences at each tool-change
boundary in a sliced G-code file.

positional arguments:
  input                 Input slicer G-code file (OrcaSlicer / Bambu Studio /
                        PrusaSlicer / SuperSlicer output).

options:
  -h, --help            show this help message and exit
  --config CONFIG, -c CONFIG
                        System YAML config (configs/<system>.yaml). Required.
  --output OUTPUT, -o OUTPUT
                        Output file. Default: <input> minus extension + ".tc.gcode".
  --dry-run             Parse and detect, report boundaries, write nothing.
  --in-place            Overwrite the input file (implies backup: <input>.bak).
  --no-preamble         Do not inject the config preamble.
  --verbose, -v         Log each detected boundary and substituted sequence.
  --json                Emit a machine-readable summary (boundaries, tools seen,
                        purge amounts) as JSON to stdout instead of text.
```

### 5.3 `toolchainer detect`

```
usage: toolchainer detect [-h] [--printer URL | --config CONFIG] [--json]

Identify which tool-changer system a printer (or config) matches.

options:
  -h, --help            show this help message and exit
  --printer URL, -p URL Klipper/Moonraker URL (http://host:7125) or RRF URL to
                        inspect live macros, tool count, and axis config.
  --config CONFIG, -c CONFIG
                        Inspect a local YAML config instead of a live printer.
  --json                Emit best match as JSON: {"match", "confidence", "reason"}.
```

When a live printer is unreachable, `detect` prints the manual instructions (which macros/tool
count to check) instead of guessing — it never blocks or fabricates a result.

### 5.4 `toolchainer calibrate`

```
usage: toolchainer calibrate [-h] [--config CONFIG] [--from TEMPLATE]
                             [--non-interactive] [--output OUTPUT]

Interactive routine that measures tool park positions, dock/undock tests,
purge volumes, and temperatures, then writes a valid YAML config.

options:
  -h, --help            show this help message and exit
  --config CONFIG, -c CONFIG
                        Existing YAML to edit in place.
  --from TEMPLATE, -t TEMPLATE
                        Start from a bundled config template (e.g. stealthchanger).
  --non-interactive     Read measurements from stdin/JSON instead of prompting
                        (for scripting and CI).
  --output OUTPUT, -o OUTPUT
                        Write the new/updated config here (default: alongside
                        --from, or toolchainer.yaml).
```

`calibrate` walks: (1) tool count and names, (2) per-tool park X/Y/Z, (3) per-tool nozzle
offsets, (4) dock/undock macro dry-run prompts, (5) purge amounts per material pair, (6) idle
temperature. It validates the result against `schema/system.schema.json` before writing.

### 5.5 `toolchainer validate`

```
usage: toolchainer validate [-h] --config CONFIG

Validate a system YAML config against schema/system.schema.json.

options:
  -h, --help            show this help message and exit
  --config CONFIG, -c CONFIG
                        Config file to validate.
```

Exit code 0 = valid; non-zero with diagnostics (line/field) on failure.

### 5.6 `toolchainer list`

```
usage: toolchainer list [-h] [--json]

List bundled system configs (configs/*.yaml) with their metadata name,
firmware dialect, and tool count.

options:
  -h, --help            show this help message and exit
  --json                Emit the list as JSON.
```

### 5.7 Exit codes (stable contract)

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | usage / argument error |
| 2 | config invalid (schema violation, unknown token, bad index) |
| 3 | input G-code unreadable or no tool change detected |
| 4 | substitution error (unknown `${token}`) |
| 5 | printer unreachable (detect/calibrate degraded path) |

---

## 6. Config resolution & composition

- Config load order: `--config <path>` → bundled `configs/<name>.yaml` → nothing (error).
- Configs may **extend** another via an optional top-level `extends: <name-or-path>`, whose
  fields are merged shallowly with the child overriding. This lets a user override just `park`
  values or purge amounts for *their* build without copying the whole system config. (`extends`
  is reserved; it is not yet in the JSON Schema enforcement but the loader must honour it.)
- Environment substitution: top-level string values may use `${ENV:VAR}` (not `${...}`) to pull
  a shell environment variable at load time, for e.g. tool-specific temperatures driven by CI.

---

## 7. Plugin / extension points

Users must be able to add custom systems, detectors, renderers, and steps **without forking**.
Four mechanisms, in order of increasing power:

1. **Config-only (`plugins` + `tool_change.sequence`)**: most systems are expressible purely in
   YAML. A custom detection marker is `tool_change.detect.comments`; a custom step is an extra
   entry in `tool_change.sequence`.
2. **`extends` composition**: derive a variant from a bundled config (see §6).
3. **Python entry points** — the public API surface (group `toolchainer.plugins`):
   - `toolchainer.detectors` — a callable `(line: str, ctx: Context) -> Boundary | None` that
     recognises a tool-change event the built-in T-code/M6/comment detector misses.
   - `toolchainer.renderers` — a callable `(template: str, ctx: Context) -> str` that provides
     extra `${...}` tokens or transforms lines.
   - `toolchainer.dialects` — a `Dialect` object (name → macro-call / temp-command renderer) for
     a firmware not in the built-in `klipper|rrf|reprap|marlin` set.
   - `toolchainer.sequence_steps` — a `SequenceStep` object (a named `phase` + `render(ctx)`).
   These are standard `importlib.metadata` entry points (declared in the plugin's `pyproject.toml`
   `[project.entry-points."toolchainer.plugins"]`). The `plugins:` config list references them by
   name/type so a config can opt into non-standard behaviour declaratively.
4. **Fork the configs, not the code**: the `configs/` tree is the last-resort escape hatch — a
   fully custom system is a new YAML file, which is the entire point of the tool.

---

## 8. Worked before/after example

**Input (excerpt of an OrcaSlicer/Bambu Studio multi-tool file):**

```gcode
; generated by OrcaSlicer 2.3.0
...start gcode...
M104 S0 T0
G1 X10 Y10 F9000
M104 S230 T1          ; preheat T1
G1 X250 Y20 F9000     ; move toward wipe tower
T1                    ; <-- tool change: dock T0, pick T1
G1 X40 Y40 E0.5 F1200 ; resume printing with T1
...
T2                    ; <-- another change
```

**Output (with the example config, `initial: select_only`):**

```gcode
; generated by OrcaSlicer 2.3.0
...start gcode...
; === ToolChainer preamble (StealthChanger 4-tool (Klipper, ModularDock)) ===
G90
M83
G92 E0
M104 S0 T0
G1 X10 Y10 F9000
M104 S230 T1          ; preheat T1   (kept, harmless duplicate of pre_change)
G1 X250 Y20 F9000
M104 S230 T1 ; preheat incoming tool 1    <-- temperature.pre_change (injected)
M400
G1 Z50 F600 ; lift to safe Z               <-- pre_park
G1 X0 Y0 F10000 ; travel to outgoing dock  <-- dock (T0 parked at 0,0,*)
TC_DOCK TOOL=0 ; dock outgoing tool 0
G1 X0 Y40 F10000 ; travel to incoming dock <-- pickup (T1 at 0,40,*)
TC_UNDOCK TOOL=1 ; pick up incoming tool 1
T1 ; select tool 1
SET_GCODE_OFFSET X=0.0 Y=0.0 Z=0.05        <-- activate (offsets)
G1 E40 F600 ; purge 40 mm                   <-- purge (default 40)
G1 X250 Y20 F10000 ; move to wipe point    <-- wipe
M109 S230 ; wait for incoming tool 1 to reach 230C  <-- post_change
G1 X40 Y40 E0.5 F1200 ; resume printing with T1
...
```

Note the first `T1` (the boundary) is consumed and replaced by the full injected sequence; the
`M104 S230 T1` preheat the slicer emitted is left in place (idempotent), and the injected
`pre_change` re-states it so a config that *removes* the slicer line still preheats.

---

## 9. Open questions / deferred (non-blocking)

1. **Wipe-path rendering** for arbitrary dock-mounted brushes needs a real geometry model; v1
   covers linear wipes only and delegates exotic cases to a custom `wipe` sequence phase.
2. **RRF tool numbering**: RRF tools are 1-based by default (`T1`…), whereas the schema mandates
   0-based indices. The `rrf` dialect must offset by +1 when emitting; document clearly on the
   config. (Flagged so the configs task annotates RRF targets.)
3. **Prime-tower placement heuristics**: `purge.tower` is manual today; auto-deriving it from a
   `; enable prime tower` slicer comment is a possible enhancement.
4. **Multi-line `M109`/`M104` T-parameter edge cases**: the detector's T-parameter ignore rule
   should be fuzz-tested against real OrcaSlicer preheat lines in the engine task.

---

## 10. Acceptance notes for consumer tasks

- **`t_967d2fb2` (engine)** must treat `schema/system.schema.json` as the load-time validator and
  this doc's §3.8.1/§4 as the detection + substitution contract. Unknown `${token}` must exit 4.
- **`t_44f1d551` (configs)** must emit `configs/<system>.yaml` files that `toolchainer validate`
  accepts (schema-conformant) and that produce plausible G-code per §8. RRF-targeted configs must
  annotate the 1-based numbering note from §9.2.
