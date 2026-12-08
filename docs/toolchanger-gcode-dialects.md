# Toolchanger G-code Dialects — Reference

**Scope:** StealthChanger, TapChanger, INDX, MedusaHC, CxChanger, YUDX, DAKSH V2, Jubilee, Prusa XL — plus the shared plugin substrate and the OrcaSlicer/BambuStudio tool-change event catalog.
**Purpose:** Enough detail to write slicer YAML/machine profiles and Klipper/RRF macros for any of these systems without re-trawling each repo.
**Compiled:** 2026-12-08 · researcher · AGENTS.md n/a (no J.A.R.V.I.S involvement)

> Confidence marks: **[V]** = verified against the repo/file cited inline. Every factual claim below traces to a file or page; anything not directly read is tagged **[C]** (community/wiki, not re-verified) or **[U]** (unverified).

---

## 0. Terminology (read first — it changes which "purge/wipe" you need)

| Class | What swaps | Extruder | Purge needed? | Examples |
|---|---|---|---|---|
| **Tool changer** | Whole tool (hotend + extruder + fan + board) | one **per tool** | No purge block; **prime/wipe tower only** to re-pressurize and catch ooze at reheat | StealthChanger, TapChanger, INDX, DAKSH V2, Jubilee, Prusa XL |
| **Hotend changer** | Hotend only (heater+thermistor+nozzle) | one **shared** extruder on carriage | Small per-nozzle **prime** (mm of filament) + brush/line purge | MedusaHC, CxChanger |
| **MMU / filament switch** (for contrast) | Filament into a **single** nozzle | one extruder, one nozzle | **purge_volumes N×N matrix** (mm³) | Happy Hare, ERCF, Bambu AMS |

The "purge volume" question has three different answers depending on class. Keep them separate; a YAML written for the wrong class will either waste filament (tool changer with an MMU-style matrix) or smear colors (hotend changer with zero purge).

---

## 1. Shared plugin substrates (the engines)

Most Klipper tool changers are thin config on top of one of two plugins. Documenting the engine first is what makes per-system YAML short.

### 1a. `klipper-toolchanger` (viesturz) — [V]
Repo: `github.com/viesturz/klipper-toolchanger` (`toolchanger.md`, `G-Codes.md`).
Physics-agnostic: provides `[toolchanger]` + `[tool]` sections and the `SELECT_TOOL` command; **all actual motion is user-supplied `pickup_gcode` / `dropoff_gcode`.**

- Command: `SELECT_TOOL TOOL=<name> [RESTORE_AXIS=xyz]`. Slicer sends `T0`…`Tn`; config maps each to `SELECT_TOOL` (or set `tool.tool_number:` to auto-register a `Tn` macro and retarget `M104`/`M109 T<n>` to that tool).
- **Internal selection sequence** (`toolchanger.md`):
  1. gcode state saved (`SAVE_GCODE_STATE`)
  2. `toolchanger.before_change_gcode` runs (per-tool input-shaper / accel / fan hooks go here)
  3. current extruder + fan deactivated (if changed)
  4. `current_tool.dropoff_gcode`
  5. `new_tool.pickup_gcode`
  6. new extruder + fan activated
  7. `toolchanger.after_change_gcode`
  8. state restored without move; toolhead **moves back to pre-change position** on axes named in `RESTORE_AXIS` / `t_command_restore_axis`.
- Key `[tool]` params ([V] from `toolchanger.md`): `tool_number`, `extruder`, `fan`, `gcode_x/y/z_offset`, `pickup_gcode`, `dropoff_gcode`, `params_park_x/y/z`, `params_dock_x/y`, `params_retract_mm` (default **8**), `params_input_shaper_freq_x/y` + `_type` + `_damping_ratio`, `t_command_restore_axis`.
- Key `[toolchanger]` params: `params_safe_y`, `params_close_y`, `params_fast_speed` (default **10000** mm/min), `params_path_speed`, `before_change_gcode`, `after_change_gcode`, `require_tool_present`, `error_gcode`.
- **Post-processor:** `scripts/gcode/fast_tool_swaps.py` [V] — rewrites slicer tool-change G-code into fast swaps. CLI options observed [V]: `--tool_shutoff_time=90`, `--long_preheat_time=40`, `--long_preheat_purge_length=15` (~36 mm³), `--inactive_tool_temp_reduction=0.75`, `--min_preheat_time=10`, `--min_purge_length=3`, `--tool_wipe_z_hop=0.4`, `--tool_wipe_dist=25`, `--tool_wipe_speed=500`, `--tool_wipe_accel=20000`, `--tool_swap_speed=1000`, `--tool_swap_accel=10000`, `--tool_fast_change_gcode="T{next_tool} X{xpos} Y{ypos}"`. Wipe = the inactive toolhead moving `tool_wipe_dist` back-and-forth at park, final wipe by the active tool ("wipe while retracting" must be ON in slicer).

### 1b. `klipper-toolchanger-easy` (jwellman80 / DraftShift) — [V]
Thicker, batteries-included fork used by StealthChanger. Adds `INITIALIZE_TOOLCHANGER`, `VERIFY_TOOL_DETECTED`, crash detection, rounded-path moves (`G0` with `D=` radius), and a `[tool]` section that binds calibration offsets to the tool object. Auto-creates `Tn` macros.

### 1c. KTCC (`ben5459/Klipper_ToolChanger`, fork of `TypQxQ`) — [V]
The DAKSH engine. Python extras + macros. Config objects: `[toollock]`, `[toolgroup n]`, `[tool n]`. Notable: it **shims RRF commands onto Klipper** — `G10` → `M568` passthrough, overrides for `M104`/`M109`/`M116`/`M204`/`M566`/`M568`/`M600`, so PrusaSlicer/OrcaSlicer XL-style and RRF-style toolchange G-code runs unchanged on Klipper.

---

## 2. OrcaSlicer / BambuStudio tool-change G-code events

These are the boundary events a post-processor or macro layer must key on. Tags verified from OrcaSlicer source (`GCodeProcessor.cpp` `Reserved_Tags`, `test_multifilament.cpp`, `test_wipe_tower.cpp`) [V].

### 2a. Marker comments emitted by OrcaSlicer

| Marker / tag | Meaning |
|---|---|
| `; CP TOOLCHANGE START` / `; CP TOOLCHANGE END` | Wraps the whole tool-change block (incl. wipe tower) |
| `; CP PRIMING START` / `; CP PRIMING END` | Wraps the prime tower priming block |
| `; CP TOOLCHANGE WIPE` (tag `CP_TOOLCHANGE_WIPE`) | Marks the wipe tower wipe move within a change |
| `; WIPE_TOWER_START` / `; WIPE_TOWER_END` | Wipe/prime tower section bounds |
| `; CHANGE_LAYER` / `; LAYER_CHANGE` | Layer boundary |
| `; COLOR_CHANGE` | Color-change boundary (also fed by MMU) |
| `; NOZZLE_CHANGE_START` / `; NOZZLE_CHANGE_END` | Nozzle-swap (single-nozzle MMU / AMS) bounds — distinct from tool change |
| `;TYPE:<role>` e.g. `;TYPE:Wipe tower`, `;TYPE:Perimeter`, `;TYPE:ExternalPerimeter`, `;TYPE:SolidInfill` | Feature-role attribute on following moves |
| `;WIDTH:<mm>`, `;HEIGHT:<mm>`, `;LINE_WIDTH:<mm>`, `;LAYER_HEIGHT:<mm>` | Geometry metadata on following moves |
| `; TOOLCHANGE_MARK` | OrcaSlicer Klipper flavor inserts this where `change_filament_gcode` + `T<n>` fire (used to place `M400`/`G4 S0` planner flushes) |

### 2b. The `T<n>` command

- OrcaSlicer emits a bare **`T<next_extruder>`** (0-indexed) at the change point. On Klipper this **must** be defined as a `[gcode_macro T<n>]`; vanilla Klipper has no `T` command, and an undefined `T1` would fall through. On RRF `T<n>` is native and triggers `tfree/tpre/tpost`.
- Bambu Studio / Bambu printers encode tool selection differently (Bambu uses its own firmware `T[n]` semantics and `; CHANGE_FILAMENT` / `M620`-era markers, not the CP_TOOLCHANGE set). Treat Bambu's T-code as non-portable to open firmware without translation. **[C]**

### 2c. Temperature commands (the `M104` vs `M109` dance)

OrcaSlicer distinguishes waiting vs non-waiting per tool-change boundary ([V], swiftwand + `test_multifilament.cpp`):

| When | Command | Notes |
|---|---|---|
| **Before** change (cooldown of outgoing tool, if *Ooze prevention* ON) | `M104 S<standby> T<tool> ;cooldown` | non-waiting; standby = `temperature[]` + `standby_temperature_delta` (default **−5 °C**), overridden by filament `idle_temperature` if ≠0 |
| **Preheat** of next tool (if ooze prevention ON + `preheat_time`>0) | `M104 S<temp> T<tool> ; preheat T<n> time: <s>s` | non-waiting; inserted `preheat_time` (default 30 s) *of estimated time* before the `T` line |
| Prusa XL only | `M104.1 T<tool> P<seconds> S<temp>` | Buddy's non-blocking preheat form |
| **After** change (recover to print temp) | `M109 S<temp> T<tool>` | **blocking** wait; with `wait_for_temp_on_wipe_tower` it moves to park beside the tower first, tagged `_WAIT_FOR_TEMP_ON_WIPE_TOWER` |
| Finished tools (never used again) | `M104 S0` | heater **off**, not standby |

`change_filament_gcode` runs once **at print start** for the first filament too (except Bambu printers and single-filament prints) — so "first-layer vs other-layer" temp logic must branch on `{layer_num}` (`-1`/`0` = start).

### 2d. Slicer placeholders you need in machine G-code

`{previous_extruder}`, `{next_extruder}`, `{temperature[next_extruder]}`, `{first_layer_temperature[next_extruder]}`, `{new_filament_temp}` (OrcaSlicer-only, plain first-layer-aware value), `{is_extruder_used[n]}`, `{initial_tool}`, `{wipe_tower_x/y}`, `{toolchange_z}`, `{layer_num}`, `{nozzle_temperature[next_extruder]}` / `{nozzle_temperature_initial_layer[n]}` (OrcaSlicer keys), `{nozzle_temperature[n]}` (PrusaSlicer). Terrain differs per slicer — the StealthChanger slicers page maps all four (Cura/Orca/Prusa/SuperSlicer) [V].

---

## 3. The nine systems

For each: (1) change command sequence, (2) purge/prime convention, (3) wipe pattern, (4) temperature management, (5) bundled post-processing/config artifacts.

### 3.1 StealthChanger (DraftShift) — Klipper, `klipper-toolchanger-easy`

- **Change command:** `Tn` → `SELECT_TOOL T=n`. `[gcode_macro T0]`/`T1`… with `variable_active`/`variable_color`; per-tool `[tool Tn]` binds `extruder`, `fan`, `gcode_x/y/z_offset`, `detection_pin`, `[tool_probe]`. `t_command_restore_axis: z` on examples [V].
- **Pickup/dropoff paths** (ModularDock, `toolchanger-config.cfg` [V]): `params_dropoff_path` / `params_pickup_path` are ordered `{y,z}`/`{z,f,verify}` waypoint lists; `params_safe_y: 120`, `params_close_y: 30`, `params_fast_speed: 10000`, `params_path_speed: 900`. Rounded-path `G0 … D=<radius>` reduces jerk.
- **Purge/prime:** prime tower recommended (place **in front** of the model so the tool doesn't cross the print). No purge block. Parked-tool retract configurable in slicer.
- **Wipe:** none native — relies on slicer prime tower + optional TB nozzle brush; idle-temp + retract limits ooze.
- **Temp:** idle temp below min-extrude for parked tools; OrcaSlicer *Ooze Prevention* preheats the next tool. `PRINT_START` takes `TOOL_TEMP`, `T0_TEMP…T5_TEMP`, `BED_TEMP`, `TOOL`.
- **Artifacts:** per-tool `T<n>.cfg`, `toolchanger-config.cfg`, slicer start/toolchange G-code snippets (all four slicers documented at `stealthchanger.com/software/slicers/` [V]). Tool-change G-code (PrusaSlicer): `M104 S{temperature[next_extruder]} T[next_extruder]` then `T{next_extruder}`.

### 3.2 TapChanger (viesturz) — Klipper, `klipper-toolchanger`

- **Change command:** same SELECT_TOOL substrate (§1a). Lift-bar dock (`LIFTBAR_MOVE`, `LIFTBAR_PARK_TOP`) for flying/static gantry. No servos/wires on shuttle.
- **Purge/prime:** same prime-tower model; author's PrusaSlicer start G-code passes `PRINT_START TOOL_TEMP=… T0_TEMP… BED_TEMP TOOL`, tool-change G-code = single `M104 S{temperature[next_extruder]} T[next_extruder]` [V].
- **Wipe:** none native; slicer prime tower.
- **Temp:** "change G-code offset = 0" during change; temp rides on slicer ooze prevention.
- **Artifacts:** `Klipper/` config examples + PrusaSlicer snippets; `examples/tool_paths.md` pickup/dropoff waypoints [V].

### 3.3 INDX (Bondtech) — RRF **and** Klipper, induction heated

Induction Smart Head (one active head stays on gantry) + passive steel tools; **no wires/heater/thermistor on tools**; ~14 s change; near-zero purge.

**Klipper flavor** [V]:
- Files: `indx.cfg` (only file to edit: `tN_x`, `tN_dock_y`, dock dir), `indx-tc-macros.cfg` (`CHANGE_TOOL`, `PARK_TOOL`), `indx-cal.cfg`, `homing.cfg` (Y→X→load-cell seat→Z).
- **Change command:** `Tn` → `CHANGE_TOOL TOOL=n TEMP=<t> [SKIP_Z_CORRECTION=0|15]`. Slicer "Change filament G-code": `CHANGE_TOOL TOOL={next_extruder} TEMP={new_filament_temp}` + `M400`.
- **Purge/prime:** no purge matrix; a small **prime** after reheat to rebuild melt-zone pressure. Load-cell **seat check on every pickup and park**.
- **Wipe:** none — tools cool passively in dock (minimal ooze); part-cooling fans on tools.
- **Temp:** heats via induction ~4–10 s. Overrides `M104`/`M109`: heat for a tool **not on the head is ignored**, heat with **no tool on head is refused** (no heat + console note), and `no_heat_tools` list prevents heating. `TEMP=` tells CHANGE_TOOL the incoming tool's target.

**RRF flavor** [V] (`macros/RRF/`):
- Files: per-tool `tfree<n>.g` → `M98 P"INDX_TC_FREE.g" T<n>`, `tpre<n>.g` → `M98 P"INDX_TC_PRE.g" T<n>`, `tpost<n>.g` → `M98 P"INDX_TC_POST.g" T<n>`. Plus `INDX_variables.g` (global `INDX_tool_x`, `INDX_dock_y`, `INDX_trigger_offset=5`, `INDX_peel_distance=10`, `INDX_z_hop=1`, `INDX_TC_SPEED=24000`), `M563 P9 S"INDX latch" D0 F-1` latch tool, load-cell macros (`INDX_LC_*`).
- Sequence in macros: `M568 P{var.t} A0 S0 R0` (heater off/standby), `G53` machine-coord moves, `M564 S0` (disable limits) at dock, `M98 P"INDX_LATCH_MOVE.g" E11 F1500`, `G53 G1 X{dockx} Y{docky-peel}`, load-cell clamp verification, `M564 S1` restore limits.
- Offsets stored via `G10 P<n> X<o> Y<o> Z<o>` (`offest.g` / `disoffest.g`); applied automatically by RRF's `T<n>`.

### 3.4 MedusaHC (Irbis3D) — Klipper, hotend changer, Python module

- **Change command:** main command is **`SET T=n`** (short macro; also called by `T<n>`); `DROP` unloads. Python controller `klippy/extras/medusahc.py` does pickup/drop/feeder/clean/prime/offset/verify; `pin_watch.py` tracks which tool is mounted where (real-time sensor state).
- Config: `_TOOL_CFG` (layout `variable_tools_direction` **1=V-Front / −1=V-Back**, `x_t0..x_t3`, `y_safe`, `y_latch`, `y_prime`, `y_brush`, `fast_speed/accel`, `e_open/e_close` for feeder lever, `e_cur_high_mult` 1.3–1.8); per-tool `_TOOL_STATE_n`.
- **Purge/prime** (per-tool `variable_prime_amount`, **mm of filament**): **7–8 mm** with wipe/draft tower, **14–16 mm** without. Plus `variable_prime_speed`, `variable_prime_retract` (length+speed after prime). `LINE_PURGE` (purge line) and `CLEAN` macros.
- **Wipe:** `variable_clean_move` = 1 → PTFE + brush (`y_brush`) cleaning; 0 → skip to `y_safe`. Mirror-friendly geometry computed from `variable_tools_direction`.
- **Temp:** one heater+thermistor **per hotend** on mainboard; shared extruder motor. `START_PRINT` heats all used hotends (author notes this as unsatisfying — heats idle tools too). Docks front (V-Front) or rear (V-Back).
- **Artifacts/post-processing:** `SET_FINISH.py` [V] — reorders moves on return-to-print and **replaces waiting temp commands (`M109`) with non-waiting (`M104`)** so ooze-prevention doesn't stall after every change; plus `SET_FINISH_Snapmaker_Orca.py`. Invoked via slicer Post-processing Scripts (`"C:\path\python.exe" "C:\path\SET_FINISH.py" 12`). 4-tool OrcaSlicer preset + 3MF shipped; post-processor paths are user-local. Auto-calibration split out to `MedusaHC-Calibrate` (Eddy Tap / contact / EddySeek).

### 3.5 CxChanger (cx330-TXY) — Klipper, hotend changer, **pure macros (no plugin)**

- **Change command:** `T0`–`T3` → `change_tool T=<n>`; `UNTOOL` = `change_tool T=-1` (unload). Physical change = XY-only motion (underactuated; dock mechanically opens the shared extruder swing arm).
- Config `toolchange.cfg` [V]: `variable_z_hop: 0.4`, `variable_feed_fast: 24000`, `variable_feed_slow: 5000`, `variable_accel_toolchange: 15000`, `variable_swap_retract_len: 0` (release retract), `variable_swap_prime_len: 0` (pickup prime), `variable_dock_shift_x: -3` (opens swing arm), `variable_dock_dodge_y: 14`, `variable_dock_safe_y: 30`, per-tool `tN_dock_x/y` (docks 30 mm apart).
- **Change sequence** (`change_tool`): save state → drop accel → disable runout → Z hop → clear `SET_GCODE_OFFSET` → `_release_tool` (retract → push in → X-shift open lever → Y-pull → X back → safe exit) → `TEMPERATURE_WAIT` on next heater → `_pickup_tool` (reverse dance + `swap_prime_len` prime) → restore state/accel → apply saved per-tool offsets → `M400`+`G4 P100` → `_VERIFY_TOOL_AND_ENABLE_SENSOR` (filament-switch confirms pickup, else `PAUSE`).
- **Purge/prime:** is a micro-prime (`swap_prime_len`, default 0 — user-tunes); docks **plug the parked nozzle with a silicone pad**, so no wipe tower strictly needed; wipe tower optional/disabled when adjacent to dock.
- **Wipe:** none — silicone plugs + dock fans.
- **Temp:** docks **preheat** the next hotend; OrcaSlicer *Ooze Prevention* (author: softening offset −180, preheat 35 s); parked hotends cool via dock fans. Overrides `M109` (`rename_existing: M99109`) to heat "the tool actually mounted" + `TEMPERATURE_WAIT`.
- **Slicer:** "Filament change G-code" = `M104 S{nozzle_temperature[next_extruder]} T{next_extruder}` + `T{next_extruder}`; "print start" primes each used hotend; optional `[toolchanger]` plugin only for nozzle-offset calibration. **Artifacts:** `toolchange.cfg`, `calibration.cfg`, `printer.cfg` (EN translation `EN-translation/klipper/` [V]).

### 3.6 YUDX (dumplinglab) — RRF **and** Klipper (example), ~1 s change

INDX-inspired one-way-bearing dock + shared spring/gear "dynamic extruder"; Bambu hotends that preheat parked; ~zero waste.

**RRF flavor** [V] (`Gcode/RepRapFirmware/`):
- `tfree0.g`: `M98 P"disoffest"`, `G1 Y20 F18000`, `G1 X40`, `G1 Y-9 E-4 F12000`, `G1 Y-13 E-3 F5000`, `G1 Y30`, `G10 R205` (standby temp).
- `tpost0.g`: `G10 S200` (active temp), `G1 Y30`, `G1 X40`, `M109 S180` (wait to temp), `G10 S220`, `G1 Y0 E8 F18000` (prime 8 mm), `G1 Y-11 E-8` (retract), `G1 Y-13 F3000`, `G1 Y20 E7 F10000`, `M98 P"offest"`.
- `offest.g` / `disoffest.g`: `G10 P0..P7 X0 Y0 Z0` — per-tool offsets (calibrator fills these in); applied by RRF on `T<n>`.
- Pattern: reliable in-place **8 mm prime + 8 mm retract on the same dock line** — no wipe tower, near-zero waste.

**Klipper flavor** [V] (`Gcode/Klipper/`, labeled WIP/experimental):
- `CHANGE_TOOL TOOL=<n>` (and `T<n>`); `PARK_TOOL` = `CHANGE_TOOL TOOL=-1`; `SET_CURRENT_TOOL TOOL=<n>` (declares mounted tool, no motion). State held in `[save_variables] current_tool_id`.
- `_TOOLCHANGER_DOCK_LOAD_TOOL` handles dock transits by `variable_dock_direction` (`X+/X-/Y+/Y-`), `dock_clearance`, `push_distance`, `dock_position_z`, `docking_speed`; shared extruder opens/closes via `variable_extruder_open_dist`/`close_dist` E-moves. Per-tool `_VARS_Tn` + `T<n>` macro; template `tool_X.cfg`.
- Temp: per-tool heater/thermistor; docks preheat parked hotends; `[heater_fan hotend_fan]` must list every tool's extruder; optional dummy extruder for the no-tool state.

### 3.7 DAKSH V2 (Ankur Verma) — Klipper, KTCC engine [V]

Fully printed Prusa-XL-inspired servo-less latch (~2.5–4 s). Uses `ben5459/TypQxQ` KTCC module (Python `tool.py`) + `KlipperNozzleAlign`, `Klipper_ATCSwitch`, `Klipper_RoundedPath`.

- **Change command:** `Tn` select (KTCC auto-registers). `[toollock]` + `[toolgroup 0]` + `[tool n]` objects.
- Config facts [V]: `[toollock] purge_on_toolchange=False` (global purge kill-switch), `init_printer_to_last_tool=True`, `tool_lock_gcode`/`tool_unlock_gcode` = small relative X shoves against the latch; `[tool n]` fields `extruder`, `fan`, `zone`, `park`, `offset`, `meltzonelength` (default 0), `idle_to_standby_time` (default 30 s), `idle_to_powerdown_time` (default 600 s), `shaper_freq_x/y`+`type`, `lazy_home_when_parking`. pickup/dropoff via `SUB_TOOL_PICKUP_START/END`.
- **Purge/prime:** explicit `tool_usage.cfg` tracks per-tool use count to decide first-purge vs later changes (nozle prime tracked in `current_nozzle_prime`); wipe tower handled slicer-side.
- **Wipe/temp:** integrated nozzle-cleaning + integrated wipe (README claims no purge tower needed **[C]**); idle→standby→powerdown ladder per tool.
- **Artifacts:** `gcode_macro G10` passing straight to `M568` (so RRF/PrusaSlicer XL toolchange G-code runs on Klipper); KTCC `M104/M109/M116/M204/M566/M568/M600` overrides.

### 3.8 Jubilee (Machine Agency) — RepRapFirmware [V]

Canonical open RRF toolchanger (twist-lock, motor-driven, E3D-compatible tool plates).

- **Change command:** native RRF `T0`/`T1` invokes `tfree`/`tpre`/`tpost` triad. `config.g` defines tools with `M563 P0 S"Tool 0" D0 H1 F5`, temps `G10 P0 S0 R0`, a **dedicated U axis for the tool lock** (`M584 U2`, `M92 U{13.76/1.8}`).
- `tpre0.g`: `G90`, `G0 X10.3 Y305 F20000`, `G60 S0` (save reference position for offset apply).
- `tpost0.g`: `M116 P0` (wait temps), `M302 P0` (allow cold extrude), `G53 G1 Y340 F6000`, `M98 P"/macros/tool_lock.g"`, then **`G1 R2 Z0`, `G1 R0 Y0`, `G1 R0 X0`** — restore tool-tip position from RRF's unsaved-position slots (the RRF-native "return to where I was" idiom) and `M106 R2` restore fan.
- Offsets in `/sys/Toffsets.g`; lock/unlock in `/macros/tool_lock.g`/`tool_unlock.g`.

### 3.9 Prusa XL (Buddy firmware) — own dialect (RRF-derived)

Most deployed toolchanger; the reference for a "RRF-adjacent but distinct" dialect.

- **Change command:** `T<next_extruder> S1 L0 D0` — `S1` = select tool, `L` = unload/park (old) tool, `D` = crosstalk. **Park a tool:** `P0 S1 L2 D0`. These extra `S/L/D` parameters are Buddy-specific and **do not exist in RRF or Klipper** — a Klipper `T<n>` macro must ignore or shim them (DAKSH's KTCC does this).
- **Purge/prime:** PrusaSlicer-native; wipe tower purge volume computed from a **purge-volumes N×N matrix** (mm³) per filament pair plus `minimal_purge_on_wipe_tower`. Startup purges each used tool with a ram-then-wipe line (`M109 T<n> S<first_layer_temperature>`, `G1 E10/E15 …`, retract `retract_length_toolchange[n]`). **[V]** forum/issue.
- **Wipe:** slicer wipe tower (`--wipe-tower`), plus `filament_multitool_ramming` for flexible materials.
- **Temp:** Buddy `M104.1 T<tool> P<seconds> S<temp>` non-blocking preheat; `M109` blocking; XL-specific `tmp_wait_for_reach`/`wait_for_temp_on_wipe_tower` behavior. The `>4 tools` hack (remap `next_extruder` mod-4) exists because Buddy counts 5 physical + "virtual" tools. **[C]** forum.
- **Post-processing:** none needed on stock; community script for 9-color prints rewrites the toolchange macro **[C]**.

---

## 4. RRF vs Klipper — the dialect map

| Concern | RepRapFirmware | Klipper |
|---|---|---|
| Tool select command | **`T<n>`** + optional `P0` ("select without free/pre/post"), `S/L/D` on Buddy only | `T<n>` is *not* built-in → must be a `[gcode_macro T<n>]` (→ `SELECT_TOOL`/`CHANGE_TOOL`/`SET TOOL=`) |
| Change hook macros | `tfree<n>.g`, `tpre<n>.g`, `tpost<n>.g` (auto-invoked) | `before_change_gcode` / `after_change_gcode` + `pickup_gcode` / `dropoff_gcode` |
| **Macro call** | `M98 P"/path/name.g" [params]` | bare `NAME PARAM=…` or `RUN_MACRO MACRO=NAME` |
| Tool definition | `M563 P<n> S"name" D<drive> H<heater> F<fan>` | `[tool n]` (viesturz/KTCC) or `[gcode_macro]` + `[extruder<n>]` |
| Tool offsets | `G10 P<n> X Y Z` (applied automatically on `T<n>`) | `SET_GCODE_OFFSET X Y Z` (or via `tool.gcode_x/y/z_offset`) — **not** automatic outside the macro |
| Heater set / standby | `G10 S<active>` / `G10 R<standby>` (or `M568 P A S R`) | `M104` (non-wait) / `M109` (wait) `T<n>`, `M568` (KTCC) |
| Wait for temp | `M116 P<n>` | `TEMPERATURE_WAIT SENSOR=… MINIMUM=…` / `M109` |
| Machine-coord move | `G53 G1 …` | `SET_GCODE_OFFSET … MOVE=…` then `G0` (or G53 via `[gcode_macro]` shim) |
| Limit override | `M564 S0` / `M564 S1` | SAVE_GCODE_STATE + `SET_VELOCITY_LIMIT`; `G90`/`M564` shim (KTCC) |
| Position restore after change | `G1 R0/R1/R2` (unsaved-position slots 0–2), `G60 S<n>` save | `SAVE_GCODE_STATE` / `RESTORE_GCODE_STATE NAME=… MOVE=…` (or plugin `RESTORE_AXIS`) |
| Allow cold extrude | `M302 P0` | `min_extrude_temp` / `SET_MAX_EXTRUDE` / `M302` shim |
| Firmware | RRF 3.x (Duet), Buddy (Prusa) | Klipper/Kalico/MainsailOS |

**Key porting rule:** the tpre/tfree/tpost triad and `G10`/`G53`/`M564`/`G1 R` are RRF-only. A Klipper port must reimplement each as macros — which is exactly what KTCC (`G10`, `M568`, `M104/M109/M600` shims) and `klipper-toolchanger` (`SAVE/RESTORE_GCODE_STATE`, `SET_GCODE_OFFSET`) already do. When writing Klipper YAML for an RRF toolchanger, map the triad → `before/after_change_gcode` + `pickup/dropoff_gcode`, and translate every `G10 P<n>` offset into `[tool n] gcode_x/y/z_offset`.

---

## 5. Cross-reference — the wider ecosystem (quick rows)

| System | Firmware | Engine | Change time | Purge model | Source |
|---|---|---|---|---|---|
| StealthChanger | Klipper | ktc-easy | ~5–12 s | prime tower | DraftShift/StealthChanger |
| TapChanger | Klipper | klipper-toolchanger | ~5–7 s | prime tower | viesturz/tapchanger |
| INDX | RRF **&** Klipper | native macros | ~14 s | prime only (induction) | BondtechAB/INDX |
| MedusaHC | Klipper | Python `medusahc.py` | — | prime 7–8 / 14–16 mm | Irbis3D/MedusaHC |
| CxChanger | Klipper | pure macros | — | micro-prime / silicone plug | cx330-TXY/CxChanger |
| YUDX | RRF **&** Klipper | native macros | ~1 s | 8 mm dock prime | dumplinglab/YUDX-tool-changer |
| DAKSH V2 | Klipper | KTCC | ~2.5–4 s | wipe-tower + use-count | ankurv2k6/daksh-toolchanger-v2 |
| Jubilee | RRF | native | — | prime tower | machineagency/jubilee |
| Prusa XL | Buddy | native | — | purge matrix + tower | Prusa |
| MadMax | Klipper | klipper-toolchanger | ~4–5 s | prime tower | zruncho3d/madmax |
| Lineux TC | Klipper | plain macros (no plugin) | — | prime tower | awesome-toolchangers |
| FoxChanger | Klipper | macros | — | Y splitter + wipe | noisyfox |
| Happy Hare (MMU) | Klipper | `mmu` module | — | `purge_volumes[][]` mm³ | moggieuk/Happy-Hare-Doc |

---

## 6. Synthesis — writing a YAML / machine profile (per class)

**Tool changer (Klipper):**
1. Ship `T<n>` macros that shell out to `SELECT_TOOL T=n` (viesturz) or `CHANGE_TOOL TOOL=n TEMP={new_filament_temp}` (INDX/DAKSH/plain).
2. Tool-change G-code: `M104 S{temp[next]} T{next}` (preheat) **then** `T{next}` — the preheat-before-T order is the consensus pattern.
3. Enable wipe/prime tower; set parked-tool retract (`params_retract_mm` ~8 or slicer toolchange retraction); NO purge-matrix.
4. Temp: use OrcaSlicer *Ooze Prevention* (standby −5 °C or filament idle temp, preheat 30 s) rather than hand-rolled M104/M109 — except INDX (induction, rely on `TEMP=` + M104/M109 override) and systems with dock preheat (YUDX, CxChanger, DAKSH).

**Hotend changer (Klipper):**
1. Prime = per-tool filament length (mm), not volume: ~7–8 mm (tower) / 14–16 mm (no tower) for MedusaHC; CxChanger default 0, tune up.
2. Add a brush/PTFE clean (`CLEAN`, brush X-stroke) or a dock silicone plug; do NOT rely on a wipe tower alone if a shared extruder is involved.
3. Post-process if ooze-prevention causes per-change stalls: `SET_FINISH.py` pattern (M109→M104).

**RRF:** write `tfree/tpre/tpost<n>.g`, define tools with `M563` + `G10 P<n>` offsets, `G10 S/R` temps, restore position with `G1 R0/R1/R2`, run macros with `M98`.

---

## 7. Gaps / open questions (flagging rather than guessing)

- **Exact wipe-tower purge volumes (mm³) per filament pair** are set in the *slicer* (Filament settings → purge volumes), not in any of these systems' configs — so there is no single "value" to document per system. Only class-level conventions are specified above. **[C]**
- **DAKSH V2** change-time / purge detail partly from README claims, not a full macro walk-through; the macro-level detail above is from `toolchanger.cfg`/`tool_usage.cfg` so is **[V]**.
- **Prusa XL** specific values (`wait_for_temp_on_wipe_tower` interplay, ramming for flexibles) are behind Buddy firmware; the toolchange G-code pattern is **[C]** (forum + RepRap wiki), not read from Buddy source.
- **Bambu Studio** does *not* emit the OrcaSlicer `CP_TOOLCHANGE`/`CP_PRIMING` marker set — its T-code and change markers are proprietary and need translation for open firmware. Whether a Bambu-targeted YAML is even feasible was not resolved here. **[C]**
- **FoxChanger**, **Lineux**, **MadMax** captured at catalog level (awesome-toolchangers **[V]** for the catalog row), not macro-level.
