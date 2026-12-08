from toolchainer.parser import parse_gcode, split_comment

from conftest import make_config


def _detect_config(**overrides):
    data = {
        "version": 1,
        "metadata": {"name": "t", "firmware": "klipper"},
        "tools": [],
        "tool_change": {
            "detect": {"t_code": True, "m6": False, "comments": []},
            "initial": "select_only",
        },
    }
    data["tool_change"]["detect"].update(overrides)
    return make_config(data)


def test_split_comment():
    assert split_comment("G1 X10 Y10 ; move") == ("G1 X10 Y10 ", " move")
    assert split_comment("T1") == ("T1", "")
    assert split_comment("; full line comment") == ("", " full line comment")


def test_leading_t_code_detected():
    text = "M104 S230 T0\nG28\nT0\nG1 X1\nT1\nG1 E1\n"
    cfg = _detect_config()
    result = parse_gcode(text, cfg)
    targets = [b.target for b in result.boundaries]
    assert targets == [0, 1]
    assert all(b.consume for b in result.boundaries)


def test_t_parameter_on_mcode_is_not_a_change():
    # M104 S230 T1 / M109 ... T1 are preheat/wait, never a boundary.
    text = "M104 S230 T1\nM109 S230 T1\nG1 X10\n"
    cfg = _detect_config()
    result = parse_gcode(text, cfg)
    assert result.boundaries == []


def test_m6_detection_resolves_from_t_param():
    text = "M104 S210 T2\nM6 T2\nG1 X1\n"
    cfg = _detect_config(m6=True)
    result = parse_gcode(text, cfg)
    assert len(result.boundaries) == 1
    assert result.boundaries[0].target == 2
    assert result.boundaries[0].origin == "m6"


def test_m6_with_no_t_uses_most_recent_leading_t():
    text = "T1\nG1 X1\nM6\n"
    cfg = _detect_config(m6=True)
    result = parse_gcode(text, cfg)
    # T1 (leading) then M6 (resolves to last T = 1)
    assert [b.target for b in result.boundaries] == [1, 1]


def test_comment_marker_with_index():
    text = "G28\n; CHANGE_TOOL T2\nG1 X1\n"
    cfg = _detect_config(comments=["CHANGE_TOOL"])
    result = parse_gcode(text, cfg)
    assert len(result.boundaries) == 1
    b = result.boundaries[0]
    assert b.target == 2
    assert b.origin == "comment"
    assert b.consume is False


def test_comment_marker_without_index_yields_none_target():
    text = "G28\n; CHANGE_TOOL\nG1 X1\n"
    cfg = _detect_config(comments=["CHANGE_TOOL"])
    result = parse_gcode(text, cfg)
    assert len(result.boundaries) == 1
    assert result.boundaries[0].target is None


def test_tool_temps_and_bed_tracked():
    text = "M140 S60\nM104 S230 T0\nT0\nM104 S235 T1\nT1\n"
    cfg = _detect_config()
    result = parse_gcode(text, cfg)
    assert result.bed_temp == 60.0
    assert result.tool_temps[0] == 230.0
    assert result.tool_temps[1] == 235.0


def test_layer_marker_tracked():
    text = ";LAYER_CHANGE\nT0\nG1 X1\n;CHANGE_LAYER\nT1\n"
    cfg = _detect_config()
    result = parse_gcode(text, cfg)
    assert result.boundaries[-1].layer == 2
