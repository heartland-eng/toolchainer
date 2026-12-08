import json

import pytest

from toolchainer import detect
from toolchainer.cli import main
from toolchainer.errors import PrinterUnreachableError

from conftest import EXAMPLE_CONFIG


# ---------------------------------------------------------------------------
# matching (pure, no printer needed)
# ---------------------------------------------------------------------------

def test_match_signals_stealthchanger():
    signals = {
        "firmware": "klipper",
        "macros": {"SELECT_TOOL", "TC_DOCK", "TC_UNDOCK", "TOOL_ACTIVATE"},
        "tool_count": 4,
    }
    match = detect.match_signals(signals, detect.known_systems())
    assert match["match"] is not None
    assert "StealthChanger" in match["match"]
    assert match["confidence"] == "high"
    assert match["file"] == "stealthchanger.yaml"


def test_match_signals_tapchanger():
    signals = {
        "firmware": "klipper",
        "macros": {"SELECT_TOOL", "LIFTBAR_MOVE", "LIFTBAR_PARK_TOP"},
        "tool_count": 3,
    }
    match = detect.match_signals(signals, detect.known_systems())
    assert "TapChanger" in match["match"]
    assert match["file"] == "tapchanger.yaml"


def test_match_signals_no_match_is_recommendation():
    signals = {
        "firmware": "klipper",
        "macros": {"SOME_UNRELATED_MACRO"},
        "tool_count": 7,
    }
    match = detect.match_signals(signals, detect.known_systems())
    assert match["match"] is None
    assert match["confidence"] == "none"
    assert "No bundled config matched" in match["recommendation"]


def test_match_signals_empty_candidates_is_recommendation():
    match = detect.match_signals({"firmware": "klipper", "macros": set(), "tool_count": None}, [])
    assert match["match"] is None


def test_known_systems_include_bundled_configs():
    systems = detect.known_systems()
    files = {s["file"] for s in systems}
    assert "stealthchanger.yaml" in files
    assert "tapchanger.yaml" in files
    assert "yudx.yaml" in files
    # example config is not double-scored
    assert not any("example" in f for f in files)
    assert len(systems) >= 6


# ---------------------------------------------------------------------------
# probing (canned Moonraker / RRF responses)
# ---------------------------------------------------------------------------

_MOONRAKER = {
    "{base}/server/info": {"result": {"klippy_connected": True, "klippy_state": "ready"}},
    "{base}/printer/objects/query?gcode_macros": {
        "result": {"status": {"gcode_macros": {
            "SELECT_TOOL": {}, "TC_DOCK": {}, "TC_UNDOCK": {}, "TOOL_ACTIVATE": {},
            "PRINT_START": {},
        }}}
    },
    "{base}/printer/objects/query?heaters": {
        "result": {"status": {"heaters": {
            "available_heaters": ["extruder", "extruder1", "extruder2", "extruder3", "heater_bed"],
        }}}
    },
    "{base}/printer/objects/query?configfile": {
        "result": {"status": {"configfile": {"config": {
            "extruder": {}, "extruder1": {}, "extruder2": {}, "extruder3": {},
            "heater_bed": {}, "[tool 0]": {}, "[tool 1]": {}, "[tool 2]": {}, "[tool 3]": {},
        }}}}
    },
    "{base}/printer/objects/query?toolhead": {
        "result": {"status": {"toolhead": {"axis_maximum": {"x": 350, "y": 350, "z": 350}}}}
    },
}

_RRF = {
    "{base}/rr_status?type=3": {
        "firmwareName": "RepRapFirmware 3.5",
        "tools": [{"number": 0}, {"number": 1}, {"number": 2}, {"number": 3}],
        "heat": {"heaters": [{"name": "bed"}, {"name": "e0heat"}]},
        "move": {"axes": [{"letter": "x", "max": 300}, {"letter": "y", "max": 300}]},
    },
    "{base}/rr_files?dir=/sys": [
        {"name": "tfree0.g"}, {"name": "tpost0.g"}, {"name": "tfree1.g"}, {"name": "tpost1.g"},
    ],
    "{base}/rr_files?dir=/macros": [{"name": "offest.g"}, {"name": "disoffest.g"}],
}


def _fake_http(url):
    key = url.replace("http://printer", "{base}")
    return _MOONRAKER.get(key)


def test_probe_moonraker(monkeypatch):
    monkeypatch.setattr(detect, "_http_json", _fake_http)
    signals = detect._probe_moonraker("http://printer")
    assert signals["firmware"] == "klipper"
    assert signals["tool_count"] == 4
    assert "SELECT_TOOL" in signals["macros"]
    assert signals["axes"] == {"x": 350, "y": 350, "z": 350}


def test_probe_rrf(monkeypatch):
    def fake(url):
        key = url.replace("http://printer", "{base}")
        return _RRF.get(key)
    monkeypatch.setattr(detect, "_http_json", fake)
    signals = detect._probe_rrf("http://printer")
    assert signals["firmware"] == "rrf"
    assert signals["tool_count"] == 4
    assert "tfree" not in signals["macros"]  # stripped of .g extension
    assert "tfree0" in signals["macros"]
    assert "offest" in signals["macros"]


def test_probe_printer_end_to_end(monkeypatch):
    monkeypatch.setattr(detect, "_http_json", _fake_http)
    signals = detect.probe_printer("http://printer")
    match = detect.match_signals(signals, detect.known_systems())
    assert match["file"] == "stealthchanger.yaml"


# ---------------------------------------------------------------------------
# CLI surface
# ---------------------------------------------------------------------------

def test_detect_config_flag(capsys):
    assert main(["detect", "-c", str(EXAMPLE_CONFIG)]) == 0
    out = capsys.readouterr().out
    assert "StealthChanger" in out


def test_detect_config_json(capsys):
    assert main(["detect", "-c", str(EXAMPLE_CONFIG), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["confidence"] == "exact"
    assert "StealthChanger" in data["match"]


def test_detect_unreachable_exit5(capsys):
    # Port 1 on localhost refuses the connection immediately.
    rc = main(["detect", "-p", "http://127.0.0.1:1"])
    assert rc == 5
    out = capsys.readouterr().err
    assert "could not reach" in out


def test_probe_printer_raises_on_bad_host():
    with pytest.raises(PrinterUnreachableError):
        detect.probe_printer("http://127.0.0.1:1")
