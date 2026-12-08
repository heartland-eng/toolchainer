import os

import pytest

from toolchainer.config import load_config, Config
from toolchainer.errors import ConfigError

from conftest import EXAMPLE_CONFIG, write_config


def test_example_config_loads_and_validates():
    config = load_config(EXAMPLE_CONFIG)
    assert config.version == 1
    assert config.firmware == "klipper"
    assert config.metadata["name"].startswith("StealthChanger")
    assert len(config.tools) == 4
    assert config.tool(0)["park"] == {"x": 0, "y": 0, "z": 0}
    assert config.tool(3)["park"]["y"] == 120


def test_tool_by_index_and_tool_lookup(example_config):
    assert example_config.tool(2)["name"] == "T2"
    assert example_config.tool(99) is None
    assert set(example_config.tool_by_index) == {0, 1, 2, 3}


def test_invalid_config_missing_tools_raises(tmp_path):
    text = "version: 1\nmetadata: {name: x, firmware: klipper}\ntool_change: {detect: {t_code: true, m6: false}}\n"
    with pytest.raises(ConfigError) as exc:
        write_config(tmp_path, text)
    assert exc.value.exit_code == 2
    assert "tools" in str(exc.value)


def test_invalid_config_bad_firmware(tmp_path):
    text = (
        "version: 1\n"
        "metadata: {name: x, firmware: not_a_firmware}\n"
        "tools: [{index: 0, park: {x: 0, y: 0, z: 0}, offsets: {x: 0, y: 0, z: 0}}]\n"
        "tool_change: {detect: {t_code: true, m6: false}}\n"
    )
    with pytest.raises(ConfigError):
        write_config(tmp_path, text)


def test_extends_merges_and_child_overrides(tmp_path):
    parent = (
        "version: 1\n"
        "metadata: {name: Base, firmware: klipper}\n"
        "tools: [{index: 0, park: {x: 0, y: 0, z: 0}, offsets: {x: 0, y: 0, z: 0}}]\n"
        "tool_change: {detect: {t_code: true, m6: false}}\n"
    )
    (tmp_path / "base.yaml").write_text(parent)
    child = "extends: base.yaml\nmetadata: {name: Child, firmware: klipper}\n"
    config = write_config(tmp_path, child, name="child.yaml")
    assert config.metadata["name"] == "Child"
    # inherited `tools` and `tool_change`
    assert len(config.tools) == 1
    assert config.tool_change["detect"]["t_code"] is True


def test_env_substitution(tmp_path, monkeypatch):
    monkeypatch.setenv("TC_TAG", "my-toolchanger")
    text = (
        "version: 1\n"
        "metadata: {name: x, firmware: klipper, tag: '${ENV:TC_TAG}'}\n"
        "tools: [{index: 0, park: {x: 0, y: 0, z: 0}, offsets: {x: 0, y: 0, z: 0}}]\n"
        "tool_change: {detect: {t_code: true, m6: false}}\n"
    )
    config = write_config(tmp_path, text)
    assert config.metadata["tag"] == "my-toolchanger"


def test_env_substitution_missing_var_raises(tmp_path):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.delenv("TC_MISSING", raising=False)
    text = (
        "version: 1\n"
        "metadata: {name: x, firmware: klipper}\n"
        "tools: [{index: 0, park: {x: 0, y: 0, z: 0}, offsets: {x: 0, y: 0, z: 0}}]\n"
        "tool_change: {detect: {t_code: true, m6: false}}\n"
        "temperature: {idle: '${ENV:TC_MISSING}'}\n"
    )
    with pytest.raises(ConfigError) as exc:
        write_config(tmp_path, text)
    assert "TC_MISSING" in str(exc.value)
