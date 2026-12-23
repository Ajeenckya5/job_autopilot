"""python -m pytest ci/test_send_digest.py"""
import pathlib
import sys

import openpyxl
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import send_digest as d  # noqa: E402

HEAD = ["Status  (gold = new this run)", "Score /100", "Fit Summary (AI)", "Title", "Company", "Location", "Apply URL"]


def book(tmp_path, sheets):
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    wb.active.append(["Total Found", "Offer"])
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        ws.append(HEAD)
        for status, score, title in rows:
            ws.append([status, score, "", title, "Acme", "Austin, TX", "https://x.example"])
    p = tmp_path / "jobs.xlsx"
    wb.save(p)
    return p


@pytest.mark.parametrize("cell,want", [("95/100", 95), (88, 88), ("70.5", 70), ("", -1), (None, -1), ("n/a", -1)])
def test_score_of(cell, want):
    assert d.score_of({"Score /100": cell}) == want


def test_a_run_split_over_midnight_utc_is_read_in_full(tmp_path):
    p = book(tmp_path, {"2026-12-19": [("[NEW RUN] new", "95/100", "A"), ("[NEW RUN] skipped", None, "B")],
                        "2026-12-18": [("[NEW RUN] new", "80/100", "C"), ("new", "99/100", "Old")]})
    jobs = d.load_jobs(p)
    assert sorted(j["Title"] for j in jobs) == ["A", "B", "C"]
    html = d.build_html("X", jobs, sorted((j for j in jobs if d.score_of(j) >= 0), key=d.score_of, reverse=True), "now")
    assert "2 strong (75+)" in html and "No scored jobs" not in html
