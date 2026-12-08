# ToolChainer

**Universal G-code post-processor for tool-changer 3D printers.**

ToolChainer reads ordinary **OrcaSlicer / Bambu Studio / PrusaSlicer / SuperSlicer** output,
recognises tool-change boundaries, and injects the correct dock/undock, purge, wipe, and
temperature-management G-code for your tool-changer system (StealthChanger, TapChanger, INDX,
MedusaHC, CxChanger, YUDX, …). Slicers don't natively support these printers, so every project
ships its own hand-rolled macros and post-processing script. ToolChainer replaces that with one
CLI plus a declarative YAML config per system.

```
input.gcode ──▶ parse ──▶ detect boundaries ──▶ resolve config ──▶ inject sequences ──▶ output.gcode
           T0 / T1 / T2                    dock / undock / purge / wipe / temp
```

## Install

```bash
pip install .
```

Requires Python 3.9+ and `pyyaml`, `jsonschema`.

## Usage

```bash
# inject tool-change sequences
toolchainer post-process print.gcode --config configs/stealthchanger.example.yaml

# dry-run: detect and report boundaries, write nothing
toolchainer post-process print.gcode -c configs/stealthchanger.example.yaml --dry-run

# machine-readable summary
toolchainer post-process print.gcode -c configs/stealthchanger.example.yaml --json

# validate a config against the schema
toolchainer validate -c configs/stealthchanger.example.yaml

# list bundled system configs
toolchainer list
```

Options for `post-process` (stable surface, see `--help`): `--config/-c` (required),
`--output/-o` (default `<input>.tc.gcode`), `--dry-run`, `--in-place` (backups to `<input>.bak`),
`--no-preamble`, `--verbose/-v`, `--json`.

## Config

A system is described by a YAML file (see `configs/stealthchanger.example.yaml` for a fully
commented example). The formal contract is [`schema/system.schema.json`](schema/system.schema.json);
the full language reference is [`DESIGN.md`](DESIGN.md).

Key facts:

- **Tool indices are 0-based** (`T0`, `T1`, …), matching Klipper's `[tool T0]` convention.
- **`${...}` is ToolChainer's token**; `{...}` / `{% ... %}` are *your firmware's* (Klipper Jinja,
  RRF meta expressions) and pass through verbatim.
- **`lines` templates are the canonical injection form**; the declarative `motion` / `purge` /
  `wipe` / per-tool `park`/`offsets` blocks are a fallback the engine renders for you.
- **The first tool selection is not a mechanical change** (`initial: select_only` emits only
  select + offsets + preheat; `none` injects nothing).
- Configs may `extends: <name-or-path>` another config (shallow merge) and use `${ENV:VAR}` to pull
  environment variables at load time.

### Tool-change detection (slicer-agnostic)

A boundary is a **leading `T<n>`**, an **`M6`**, or a **configured comment marker**. The `T`
*parameter* on `M104 S230 T1` / `M109 … T1` is a preheat/wait argument and is **not** a change —
that is exactly why OrcaSlicer / Bambu Studio / PrusaSlicer files are all handled by the same
detector, regardless of which slicer produced them.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | usage / argument error |
| 2 | config invalid (schema violation, unknown token at load, bad index) |
| 3 | input unreadable or no tool change detected |
| 4 | substitution error (unknown `${token}`) |
| 5 | printer unreachable (detect/calibrate degraded path) |

## Status & limitations

- **`post-process`, `validate`, `list` are implemented.** `detect` (live-printer probing) and
  `calibrate` (interactive routine) are contract stubs wired into the CLI; their full
  implementation lands in a follow-up — `detect --printer` degrades to manual instructions (exit 5)
  rather than guessing.
- The declarative **default renderer is Klipper-first** (the acceptance target). Non-Klipper
  systems (RRF, Marlin) are best served by explicit `lines` in `tool_change.sequence`; the RRF
  fallback emits the documented command forms but note **RRF tools are 1-based by default** —
  annotate your offset when targeting RRF (DESIGN §9.2).
- **Wipe rendering is linear-only** in v1 (DESIGN §9.1); exotic dock-brush geometry uses a custom
  `wipe` sequence phase.

## License

MIT — see [LICENSE](LICENSE).

## Credits

Domain reference for the nine catalogued tool-changer / hotend-changer systems lives in
[docs/toolchanger-gcode-dialects.md](docs/toolchanger-gcode-dialects.md), grounded in each
project's public macros/configs (StealthChanger, TapChanger, INDX, MedusaHC, CxChanger, YUDX,
DAKSH V2, Jubilee, Prusa XL) and the OrcaSlicer/BambuStudio marker catalog.
