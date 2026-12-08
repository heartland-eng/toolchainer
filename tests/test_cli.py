import json

import pytest

from toolchainer.cli import main

from conftest import EXAMPLE_CONFIG, FIXTURES


# --- success / happy path ------------------------------------------------

def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "toolchainer" in capsys.readouterr().out


def test_validate_ok(capsys):
    assert main(["validate", "-c", str(EXAMPLE_CONFIG)]) == 0
    assert "is valid" in capsys.readouterr().out


def test_post_process_writes_output(tmp_path):
    out = tmp_path / "out.gcode"
    rc = main([
        "post-process", str(FIXTURES / "orca_multitool.gcode"),
        "-c", str(EXAMPLE_CONFIG),
        "-o", str(out),
    ])
    assert rc == 0
    text = out.read_text()
    assert "TC_DOCK TOOL=0" in text
    assert "${" not in text


def test_post_process_json(tmp_path, capsys):
    rc = main([
        "post-process", str(FIXTURES / "bambu_multitool.gcode"),
        "-c", str(EXAMPLE_CONFIG), "--json",
    ])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["tools_seen"] == [0, 1, 2]
    assert len(summary["tool_changes"]) == 3


def test_dry_run_writes_nothing(tmp_path, capsys):
    rc = main([
        "post-process", str(FIXTURES / "orca_multitool.gcode"),
        "-c", str(EXAMPLE_CONFIG), "--dry-run",
    ])
    assert rc == 0
    assert "T1" in capsys.readouterr().out


def test_list(capsys):
    assert main(["list"]) == 0
    assert "stealthchanger" in capsys.readouterr().out


# --- exit codes (stable contract) ----------------------------------------

def test_invalid_config_exit2(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\nmetadata: {name: t, firmware: klipper}\n")
    assert main(["post-process", str(FIXTURES / "orca_multitool.gcode"), "-c", str(bad)]) == 2


def test_unknown_token_exit4(tmp_path):
    bad = tmp_path / "badtoken.yaml"
    bad.write_text(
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
        "      lines: 'T${tool} ; ${bogus}'\n"
    )
    assert main(["post-process", str(FIXTURES / "orca_multitool.gcode"), "-c", str(bad)]) == 4


def test_no_change_exit3(tmp_path):
    gcode = tmp_path / "nochange.gcode"
    gcode.write_text("M140 S60\nG28\nG1 X10 Y10 E2 F900\n")
    assert main(["post-process", str(gcode), "-c", str(EXAMPLE_CONFIG)]) == 3
