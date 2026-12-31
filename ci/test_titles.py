"""The Industrial track keeps engineer, analyst and planner roles, and drops
technician, specialist and similar ones. The AI track is not affected.

    python -m pytest ci/test_titles.py
"""
import base64
import pathlib
import shutil
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "ci")]
import build_config  # noqa: E402
import core  # noqa: E402


def filters(track: str, tmp_path, monkeypatch) -> dict:
    """The filters block a nightly run gets, read back from the config it writes."""
    (tmp_path / "ci").mkdir()
    script = shutil.copy(ROOT / "ci" / "build_config.py", tmp_path / "ci")
    monkeypatch.setattr(build_config, "__file__", str(script))
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv(build_config.TRACKS[track]["resume_env"], base64.b64encode(b"%PDF").decode())
    monkeypatch.setattr(sys, "argv", ["build_config.py", track])
    assert build_config.main() == 0
    return yaml.safe_load((tmp_path / f"config_{track}.yaml").read_text())["filters"]


def kept(title: str, f: dict) -> bool:
    return not (core.title_is_blocked(title, f["block_title_keywords"])
                or core.title_is_off_track(title, f.get("keep_title_keywords") or []))


@pytest.mark.parametrize("title", [
    *build_config.TRACKS["ie"]["roles"],
    "Associate Industrial Engineer", "Mechanical Engineer", "Process Engr I", "Mfg Eng",
    "Industrial Engineering Analyst", "Data Analyst, Supply Chain", "Buyer/Planner",
])
def test_industrial_keeps(title, tmp_path, monkeypatch):
    assert kept(title, filters("ie", tmp_path, monkeypatch))


@pytest.mark.parametrize("title", [
    "Manufacturing Technician", "Engineering Technician", "Process Technician I",
    "Process Engineering Tech", "Supply Chain Specialist", "Process Engineering Specialist",
    "Engineering Technologist", "Logistics Coordinator", "Production Supervisor",
    "Machine Operator", "Warehouse Associate", "Maintenance Mechanic", "CNC Machinist",
    "Quality Engineer", "Manufacturing Engineer Intern",
])
def test_industrial_drops(title, tmp_path, monkeypatch):
    assert not kept(title, filters("ie", tmp_path, monkeypatch))


def test_ai_track_has_no_wanted_list(tmp_path, monkeypatch):
    f = filters("ai", tmp_path, monkeypatch)
    assert "keep_title_keywords" not in f
    assert kept("Applied Scientist", f)


def test_no_list_or_no_title_keeps_the_job():
    assert not core.title_is_off_track("Machine Operator", [])
    assert not core.title_is_off_track("", ["engineer"])
