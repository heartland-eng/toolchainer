import io
import json
import sys

import pytest

from toolchainer import calibrate
from toolchainer.cli import main
from toolchainer.config import load_config
from toolchainer.errors import ConfigError

from conftest import EXAMPLE_CONFIG


def Feed(values):
    it = iter(values)

    def _input(*_a):
        return next(it, "")

    return _input


# ---------------------------------------------------------------------------
# template resolution
# ---------------------------------------------------------------------------

def test_resolve_template_by_name():
    path = calibrate.resolve_template("stealthchanger")
    assert path.endswith("stealthchanger.yaml")


def test_resolve_template_unknown_raises():
    with pytest.raises(ConfigError):
        calibrate.resolve_template("does_not_exist")


# ---------------------------------------------------------------------------
# non-interactive path
# ---------------------------------------------------------------------------

def test_non_interactive_from_template(tmp_path, monkeypatch):
    data = {
        "tools": [
            {"index": 0, "name": "T0", "park": {"x": 10, "y": 20, "z": 5},
             "offsets": {"x": 0, "y": 0, "z": 0}},
            {"index": 1, "name": "T1", "park": {"x": 60, "y": 20, "z": 5},
             "offsets": {"x": 0.5, "y": -0.2, "z": 0.1}},
        ],
        "purge": {"default": 18.5},
        "temperature": {"idle": 140},
    }
    out = tmp_path / "custom.yaml"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    rc = main(["calibrate", "--from", "stealthchanger", "--output", str(out),
               "--non-interactive"])
    assert rc == 0
    assert out.exists()
    c = load_config(out)
    assert len(c.tools) == 2
    assert c.tools[1]["offsets"]["x"] == 0.5
    assert c.purge["default"] == 18.5
    assert c.temperature["idle"] == 140


def test_non_interactive_config_edit_in_place(tmp_path, monkeypatch):
    cfg = tmp_path / "mine.yaml"
    cfg.write_text(EXAMPLE_CONFIG.read_text())
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"purge": {"default": 33}})))
    rc = main(["calibrate", "--config", str(cfg), "--non-interactive"])
    assert rc == 0
    c = load_config(cfg)
    assert c.purge["default"] == 33


def test_non_interactive_from_scratch_requires_full(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"version": 1})))
    rc = main(["calibrate", "--non-interactive"])
    assert rc == 2


def test_non_interactive_from_scratch_full_config(tmp_path, monkeypatch):
    data = {
        "version": 1,
        "metadata": {"name": "From scratch", "firmware": "klipper"},
        "tools": [
            {"index": 0, "park": {"x": 0, "y": 0, "z": 0}, "offsets": {"x": 0, "y": 0, "z": 0}},
        ],
        "tool_change": {"detect": {"t_code": True, "m6": False}},
    }
    out = tmp_path / "scratch.yaml"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    rc = main(["calibrate", "--non-interactive", "--output", str(out)])
    assert rc == 0
    assert load_config(out).metadata["name"] == "From scratch"


# ---------------------------------------------------------------------------
# interactive path
# ---------------------------------------------------------------------------

def test_interactive_from_scratch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", Feed([
        "Test Rig",          # system name
        "",                  # firmware -> klipper
        "2",                 # number of tools
        # tool 0
        "",                  # name -> T0
        "100", "200", "",    # park X, Y, Z
        "", "", "",          # offsets x/y/z
        # tool 1 (all defaults)
        "", "", "", "", "", "", "",
        "",                  # safe Z
        "",                  # dock/undock -> yes
        "",                  # purge method -> length
        "30",                # purge default
        "",                  # idle temp
    ]))
    rc = main(["calibrate"])
    assert rc == 0

    cfg = tmp_path / "toolchainer.yaml"
    assert cfg.exists()
    c = load_config(cfg)
    assert c.metadata["name"] == "Test Rig"
    assert c.metadata["firmware"] == "klipper"
    assert len(c.tools) == 2
    assert c.tools[0]["park"]["x"] == 100
    assert c.tools[0]["park"]["y"] == 200
    assert c.purge["default"] == 30


def test_interactive_from_template(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", Feed([
        "",   # system name -> keep template name
        "",   # firmware -> keep klipper
        "",   # number of tools -> keep 4
        "", "", "", "", "", "", "",   # tool 0 defaults
        "", "", "", "", "", "", "",   # tool 1
        "", "", "", "", "", "", "",   # tool 2
        "", "", "", "", "", "", "",   # tool 3
        "",   # safe Z
        "",   # dock check
        "",   # purge method
        "",   # purge default
        "",   # idle
    ]))
    rc = main(["calibrate", "--from", "stealthchanger"])
    assert rc == 0
    c = load_config(tmp_path / "stealthchanger.calibrated.yaml")
    assert "StealthChanger" in c.metadata["name"]
    assert len(c.tools) == 4


# ---------------------------------------------------------------------------
# merge helper
# ---------------------------------------------------------------------------

def test_deep_merge_nested():
    base = {"a": {"b": 1, "c": 2}, "x": [1, 2]}
    override = {"a": {"b": 10}, "x": [3]}
    merged = calibrate._deep_merge(base, override)
    assert merged["a"] == {"b": 10, "c": 2}
    assert merged["x"] == [3]
