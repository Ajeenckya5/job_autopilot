"""The employer's own link, read from pages the search already downloads.

    python -m pytest ci/test_employer_links.py
"""
import pathlib
import sqlite3
import sys

import openpyxl
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import core  # noqa: E402
import sources  # noqa: E402

GH = "https://boards.greenhouse.io/acme/jobs/123?gh_src=abc"
OFFSITE = ('<code id="applyUrl" style="display: none"><!--"https://www.linkedin.com/jobs/view/externalApply/44770?url=https%3A%2F%2Fboards%2Egreenhouse%2Eio%2Facme%2Fjobs%2F123%3Fgh_src%3Dabc&amp;urlHash=x1"--></code>'
           '<div class="show-more-less-html__markup">' + "Build pumps. " * 30 + "</div>")


@pytest.mark.parametrize("html,want", [
    (OFFSITE, GH),
    ('<code id="applyUrl"><!--"https:\\/\\/careers.acme.com\\/job\\/1?a=1\\u0026b=2"--></code>', "https://careers.acme.com/job/1?a=1&b=2"),
    ('<a data-tracking-control-name="public_jobs_apply-link-offsite_sign-up-modal" href="https://www.linkedin.com/jobs/view/externalApply/1?url=https%3A%2F%2Facme%2Ecom%2Fapply">Apply</a>', "https://acme.com/apply"),
    ("<button>Easy Apply</button>", ""), ("", ""),
    ('<code id="applyUrl"><!--"https://www.linkedin.com/signup?session_redirect=x"--></code>', ""),
    ('<code id="applyUrl"><!--"javascript:alert(1)"--></code>', ""), ('<code id="applyUrl"><!--"https://localhost/x"--></code>', "")])
def test_linkedin_link(html, want):
    assert sources.linkedin_employer_link(html) == want


def test_the_link_is_kept_with_no_extra_request(monkeypatch):
    asked = []
    monkeypatch.setattr(sources, "_http_get", lambda u, **k: asked.append(u) or OFFSITE)
    monkeypatch.setattr(sources, "_playwright_get", lambda *a, **k: pytest.fail("no second visit"))
    got = sources.enrich_job_details({"id": "linkedin:4477004787", "source": "linkedin", "url": "https://www.linkedin.com/jobs/view/4477004787", "description": ""})
    assert got["apply_url"] == GH and got["description"].startswith("Build pumps") and len(asked) == 1


@pytest.mark.parametrize("job,company,want", [
    ({"applyLink": "https://jobs.lever.co/acme/1", "jobTitle": "x"}, {"companyURL": "https://acme.com"}, ("https://jobs.lever.co/acme/1", "https://acme.com")),
    ({"originalUrl": GH}, {"companyWebsite": "https://www.acme.com/", "companyLogoUrl": "https://cdn.acme.com/l.png"}, (GH, "https://www.acme.com/")),
    ({"applyLink": "https://jobright.ai/jobs/info/1", "jobLogoUrl": "https://img.acme.com/a.png"}, {"companyLinkedinURL": "https://linkedin.com/company/acme", "companyCrunchbaseUrl": "https://crunchbase.com/acme"}, ("", "")),
    ({}, {}, ("", ""))])
def test_jobright_links(job, company, want):
    assert sources.jobright_links(job, company) == want


def test_an_old_database_gets_the_columns_and_the_excel_shows_them(tmp_path):
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript(core.SCHEMA)
    con.execute("INSERT INTO jobs(id,source,url,first_seen) VALUES('a','linkedin','https://linkedin.com/jobs/view/1','2026-12-01T00:00:00+00:00')")
    con.commit()
    con.close()
    db = core.DB(old)
    db.set_run_tag("2026-12-19T00:00:00")
    db.queue_or_refresh_job({"id": "b", "source": "linkedin", "url": "https://linkedin.com/jobs/view/2", "title": "Engineer", "company": "Acme", "match_score": 90, "apply_url": GH, "company_site": "https://acme.com"})
    db.export_excel(tmp_path / "jobs.xlsx")
    wb = openpyxl.load_workbook(tmp_path / "jobs.xlsx")
    ws = next(w for w in wb.worksheets if any(c.value == "Employer Link" for c in w[1]) and any(r[3].value == "Engineer" for r in w.iter_rows(min_row=2)))
    head = [c.value for c in ws[1]]
    assert head[16].startswith("Feedback") and head[17:19] == ["Employer Link", "Employer Website"]   # nothing before them moved
    row = next(r for r in ws.iter_rows(min_row=2) if r[3].value == "Engineer")
    assert row[17].value == GH and row[17].hyperlink.target == GH and row[18].value == "https://acme.com" and row[9].hyperlink.target.endswith("/2")
