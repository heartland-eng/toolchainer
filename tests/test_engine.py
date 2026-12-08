import pytest

from toolchainer.engine import post_process, resolve_purge, build_context
from toolchainer.errors import InputError, SubstitutionError
from toolchainer.parser import parse_gcode
from toolchainer.substitution import substitute

from conftest import make_config, write_config


# --------------------------------------------------------------------------
# Integration: explicit-sequence config (the bundled example) vs Orca fixture
# --------------------------------------------------------------------------

def test_orca_post_process_injects_full_sequence(example_config, orca_gcode):
    result = post_process(orca_gcode, example_config)
    out = result.text

    # 1 initial selection (T0) + 2 real changes (T0->T1, T1->T2)
    assert len(result.changes) == 3
    assert result.changes[0].is_initial is True
    assert result.tools_seen == {0, 1, 2}

    # dock / undock for both real changes
    assert "TC_DOCK TOOL=0" in out
    assert "TC_DOCK TOOL=1" in out
    assert "TC_UNDOCK TOOL=1" in out
    assert "TC_UNDOCK TOOL=2" in out

    # activate: select + offsets (T1 has z offset 0.05)
    assert "T1 ; select tool 1" in out
    assert "SET_GCODE_OFFSET X=0.0 Y=0.0 Z=0.05" in out

    # purge default 40 mm (no pair matches 0->1 or 1->2)
    assert "G1 E40 F600 ; purge 40 mm" in out

    # wipe to tower (250, 20)
    assert "G1 X250 Y20 F10000 ; move to wipe point" in out

    # no unresolved tokens leaked to output
    assert "${" not in out


def test_post_process_preserves_non_boundary_lines(example_config, orca_gcode):
    result = post_process(orca_gcode, example_config)
    out = result.text
    for preserved in ("M104 S230 T1", "G1 X40 Y40 E0.5 F1200", "M140 S60", ";LAYER_CHANGE"):
        assert preserved in out


def test_boundary_t_line_is_consumed(example_config, orca_gcode):
    result = post_process(orca_gcode, example_config)
    out = result.text
    # the bare boundary "T1" / "T2" lines are replaced by the injected sequence,
    # so a standalone "T1" (with no trailing comment) must not survive.
    standalone = [ln for ln in out.splitlines() if ln.strip() == "T1"]
    assert standalone == []
    # but the injected select line remains
    assert "T1 ; select tool 1" in out


def test_bambu_post_process_two_changes(example_config, bambu_gcode):
    result = post_process(bambu_gcode, example_config)
    out = result.text
    assert len(result.changes) == 3
    assert "TC_DOCK TOOL=0" in out
    assert "TC_UNDOCK TOOL=2" in out
    # Bambu preheat (M104 S220 T1) survives as a non-boundary line
    assert "M104 S220 T1" in out


def test_no_preamble_flag(example_config, orca_gcode):
    result = post_process(orca_gcode, example_config, inject_preamble=False)
    assert "ToolChainer preamble" not in result.text


def test_preamble_injected_once(example_config, orca_gcode):
    result = post_process(orca_gcode, example_config)
    assert result.text.count("ToolChainer preamble") == 1
    assert "G90 ; absolute positioning" in result.text


# --------------------------------------------------------------------------
# Error paths
# --------------------------------------------------------------------------

def test_no_tool_change_raises_exit3(example_config):
    text = "M140 S60\nG28\nG1 X10 Y10 E2 F900\nM140 S0\n"
    with pytest.raises(InputError) as exc:
        post_process(text, example_config)
    assert exc.value.exit_code == 3


def test_unknown_token_raises_exit4(tmp_path):
    text = (
        "version: 1\n"
        "metadata: {name: t, firmware: klipper}\n"
        "tools:\n"
        "  - {index: 0, park: {x: 0, y: 0, z: 0}, offsets: {x: 0, y: 0, z: 0}}\n"
        "  - {index: 1, park: {x: 0, y: 40, z: 0}, offsets: {x: 0, y: 0, z: 0}}\n"
        "tool_change:\n"
        "  detect: {t_code: true, m6: false}\n"
        "  initial: select_only\n"
        "  sequence:\n"
        "    - phase: activate\n"
        "      lines: 'T${tool} ; ${bogus_token}'\n"
    )
    config = write_config(tmp_path, text)
    gcode = "T0\nG1 X1\nT1\n"
    with pytest.raises(SubstitutionError) as exc:
        post_process(gcode, config)
    assert exc.value.exit_code == 4
    assert "bogus_token" in str(exc.value)


# --------------------------------------------------------------------------
# Declarative (no explicit sequence) fallback renderer
# --------------------------------------------------------------------------

def _declarative_config(tmp_path):
    text = (
        "version: 1\n"
        "metadata: {name: Declarative Klipper, firmware: klipper}\n"
        "tools:\n"
        "  - index: 0\n"
        "    name: T0\n"
        "    extruder: extruder\n"
        "    park: {x: 0, y: 0, z: 0}\n"
        "    offsets: {x: 0, y: 0, z: 0}\n"
        "    max_temp: 290\n"
        "  - index: 1\n"
        "    name: T1\n"
        "    extruder: extruder1\n"
        "    park: {x: 0, y: 40, z: 0}\n"
        "    offsets: {x: 0.0, y: 0.0, z: 0.05}\n"
        "    max_temp: 290\n"
        "motion: {safe_z: 50, fast_speed: 10000, path_speed: 900}\n"
        "temperature:\n"
        "  idle: 150\n"
        "  pre_change: 'M104 S${temp} T${extruder} ; preheat incoming ${tool}'\n"
        "  post_change: 'M109 S${temp} ; wait for incoming tool ${tool}'\n"
        "purge:\n"
        "  enabled: true\n"
        "  method: length\n"
        "  default: 40\n"
        "  tower: {x: 250, y: 20}\n"
        "wipe: {enabled: true, length: 20, speed: 3000, direction: brush_x}\n"
        "tool_change:\n"
        "  detect: {t_code: true, m6: false}\n"
        "  initial: select_only\n"
    )
    return write_config(tmp_path, text)


def test_declarative_default_renderer(tmp_path, orca_gcode):
    config = _declarative_config(tmp_path)
    result = post_process(orca_gcode, config)
    out = result.text

    # canonical default phases over declarative blocks
    assert "G1 Z50 F10000 ; lift to safe Z" in out       # pre_park
    assert "TC_DOCK TOOL=0 ; dock outgoing tool 0" in out  # dock (dialect)
    assert "TC_UNDOCK TOOL=1 ; pick up incoming tool 1" in out  # pickup
    assert "SET_GCODE_OFFSET X=0.0 Y=0.0 Z=0.05" in out    # activate
    assert "G1 E40 F600 ; purge 40 mm" in out              # purge
    assert "G1 X250 Y20 F10000 ; move to wipe point" in out  # wipe
    assert "M109 S230 ; wait for incoming tool 1" in out   # post_change
    # pre_change preheat was emitted (slicer's M104 S230 T1 is also present)
    assert "M104 S230 Textruder1 ; preheat incoming 1" in out


def test_purge_volume_conversion():
    from conftest import make_config
    config = make_config({
        "version": 1,
        "metadata": {"name": "v", "firmware": "klipper"},
        "tools": [
            {"index": 0, "park": {"x": 0, "y": 0, "z": 0}, "offsets": {"x": 0, "y": 0, "z": 0}},
            {"index": 1, "park": {"x": 0, "y": 0, "z": 0}, "offsets": {"x": 0, "y": 0, "z": 0},
             "filament_diameter": 1.75},
        ],
        "purge": {"enabled": True, "method": "volume", "default": 40},
        "tool_change": {"detect": {"t_code": True, "m6": False}},
    })
    import math
    # 40 mm^3 / (pi * (1.75/2)^2) mm^2 ~ 16.62 mm length
    expected = 40.0 / (math.pi * (1.75 / 2) ** 2)
    assert resolve_purge(config, 0, 1) == pytest.approx(expected)


def test_purge_pair_override_and_wildcard():
    from conftest import make_config
    config = make_config({
        "version": 1,
        "metadata": {"name": "p", "firmware": "klipper"},
        "tools": [{"index": 0, "park": {"x": 0, "y": 0, "z": 0}, "offsets": {"x": 0, "y": 0, "z": 0}}],
        "purge": {
            "enabled": True, "method": "length", "default": 40,
            "pairs": [{"from": 0, "to": 2, "amount": 60}, {"from": "*", "to": 3, "amount": 50}],
        },
        "tool_change": {"detect": {"t_code": True, "m6": False}},
    })
    assert resolve_purge(config, 0, 2) == 60.0   # explicit pair
    assert resolve_purge(config, 1, 3) == 50.0   # wildcard source
    assert resolve_purge(config, 1, 2) == 40.0   # default


def test_substitution_leaves_firmware_tokens_untouched():
    # Klipper Jinja and RRF meta expressions must pass through verbatim.
    ctx = {"tool": 1}
    tmpl = "G1 X{{ printer.toolhead.position[0] }} F{magic} ; T${tool}"
    assert substitute(tmpl, ctx) == "G1 X{{ printer.toolhead.position[0] }} F{magic} ; T1"
