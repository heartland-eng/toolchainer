import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_CONFIG = REPO_ROOT / "configs" / "stealthchanger.example.yaml"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

sys.path.insert(0, str(REPO_ROOT / "src"))

from toolchainer.config import Config, load_config  # noqa: E402


@pytest.fixture
def example_config():
    return load_config(EXAMPLE_CONFIG)


@pytest.fixture
def orca_gcode():
    return (FIXTURES / "orca_multitool.gcode").read_text()


@pytest.fixture
def bambu_gcode():
    return (FIXTURES / "bambu_multitool.gcode").read_text()


def make_config(data: dict) -> Config:
    """Build a Config object directly (no schema validation)."""
    return Config(data, "<test>")


def write_config(tmp_path, text: str, name: str = "config.yaml") -> Config:
    p = tmp_path / name
    p.write_text(text)
    return load_config(p)
