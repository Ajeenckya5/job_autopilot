"""No repost gets through, on any channel, and new jobs do.

    python -m pytest ci/test_reposts.py
"""
import io
import json
import pathlib
import sys
import types
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "ci")]
import autopilot  # noqa: E402
import core  # noqa: E402
import repost_memory  # noqa: E402
import reposts  # noqa: E402
import send_digest  # noqa: E402
import sources  # noqa: E402

TODAY = reposts.today_chicago()
NOW = datetime.now(timezone.utc)


def jobright_id(when: datetime, tail: str = "d57a28677af88eaf") -> str:
    return f"jobright:{int(when.timestamp()):08x}{tail}"


def job(**kw) -> dict:
    base = {"id": "linkedin:4507000001", "source": "linkedin", "title": "Industrial Engineer",
            "company": "Acme Inc.", "location": "Austin, TX", "description": "", "posted_at": NOW.isoformat()}
    j = {**base, **kw}
    source, _, number = j["id"].partition(":")
    return {"url": f"https://www.{source}.com/jobs/view/{number}", **j}


def watch(*earlier: dict, days: int = 5) -> reposts.Watch:
    m = reposts.Memory()
    m.add(list(earlier), TODAY - timedelta(days=days))
    return reposts.Watch(m, today=TODAY)


# ---------- the same job under another name, id or channel ----------

@pytest.mark.parametrize("again", [
    job(),                                                                                     # the very same listing
    job(id="linkedin:4507999999"),        # a new id
    job(id=jobright_id(NOW), source="jobright", company="ACME, LLC", location="Austin, Texas"),
    job(id="serpapi:zz", source="serpapi", title="Engineer, Industrial (Remote)"),
    job(id="aijobs:zz", source="aijobs", title="Industrial Engineer - Austin, TX", location="Austin, Texas, United States"),
    job(id="adzuna:zz", source="adzuna", title="Industrial Engineer (R-20458)"),
    job(id="mljobs:zz", source="mljobs", location="United States"),                            # no city: could be the same one
])
def test_an_earlier_job_never_comes_back(again):
    assert watch(job()).why(again).startswith("reposted job: already found on ")


@pytest.mark.parametrize("other", [
    job(id="linkedin:4507999999", title="Industrial Engineer II"),
    job(id="linkedin:4507999999", location="Dallas, TX"),
    job(id="linkedin:4507999999", company="Apex"),
    job(id="linkedin:4507999999", title="Industrial Engineer, 2nd Shift"),
])
def test_a_different_job_stays(other):
    assert watch(job()).why(other) == ""


def test_the_employers_link_gives_it_away_under_a_new_title():
    old = job(apply_url="https://boards.greenhouse.io/acme/jobs/4455667?gh_src=abc")
    new = job(id="linkedin:4507999999", title="Plant Improvement Lead", location="Reno, NV", apply_url="https://boards.greenhouse.io/acme/jobs/4455667?utm_source=x")
    assert "already found" in watch(old).why(new)
    page = "https://acme.com/careers"                                                          # shared by every opening, so it proves nothing
    assert watch({**old, "apply_url": page}).why({**new, "apply_url": page}) == ""


def test_the_same_text_under_a_new_title():
    text = " ".join(f"word{i}" for i in range(120))
    assert "already found" in watch(job(description=text)).why(job(id="linkedin:4507999999", title="Plant Improvement Lead", description=text))


def test_a_second_run_on_the_same_day_is_not_a_repost():
    assert watch(job(), days=0).why(job()) == ""


# ---------- old jobs shown as new, the first time they are met ----------

def test_jobright_id_older_than_its_post_date():
    w = watch()
    assert "on Jobright since" in w.why(job(id=jobright_id(NOW - timedelta(days=40)), source="jobright"))
    assert w.why(job(id=jobright_id(NOW - timedelta(hours=5)), source="jobright")) == ""


def test_linkedin_id_from_long_ago():
    m = reposts.Memory()
    for back, top in ((12, 4_503_000_000), (2, 4_507_000_000)):
        m.add([job(id=f"linkedin:{top - i}", title=f"t{i}", company=f"c{back}{i}") for i in range(60)], TODAY - timedelta(days=back))
    w = reposts.Watch(m, today=TODAY)
    assert "LinkedIn opened it before" in w.why(job(id="linkedin:4460000000"))
    assert w.why(job(id="linkedin:4505000000")) == ""                                          # lower than two days ago is normal
    from_jobright = job(id=jobright_id(NOW), source="jobright", linkedin_id="4460000000")
    assert "LinkedIn opened it before" in w.why(from_jobright)
    assert w.why({**from_jobright, "linkedin_id": "1110634345436"}) == ""                      # Jobright's own number, not LinkedIn's


def test_one_odd_linkedin_id_does_not_mark_everything_old():
    m = reposts.Memory()
    m.add([job(id=f"linkedin:{4_500_000_000 + i}", title=f"t{i}") for i in range(99)] + [job(id="linkedin:99999999999")], TODAY - timedelta(days=20))
    assert max(m.linkedin.values()) < 4_600_000_000


def test_the_employers_own_date(tmp_path):
    def feed(*jobs):
        (tmp_path / "united-states.json").write_text(json.dumps({"jobs": [{"company": "Acme", "title": "Industrial Engineer", "location_raw": p, "posted_at": (NOW - timedelta(days=d)).isoformat()} for p, d in jobs]}))
        return reposts.Watch(reposts.Memory(), tmp_path, TODAY).why(job())
    assert "the employer first posted it on" in feed(("Austin, TX", 30))
    assert feed(("Austin, TX", 1)) == "" and feed(("Austin, TX", 30), ("Austin, TX", 0)) == "" and feed(("Reno, NV", 30)) == ""


@pytest.mark.parametrize("text,hit", [
    ("This is a repost of an earlier opening.", True), ("Previous applicants need not apply.", True), ("If you have already applied, you do not need to reapply.", True),
    ("Re-advertised: Industrial Engineer", True), ("Postal route planning and post-production reports.", False), ("Prior applicants for security clearance are welcome.", False)])
def test_wording(text, hit):
    assert bool(watch().why(job(description=text))) is hit


# ---------- one channel's proof counts for all ----------

def test_a_repost_on_one_channel_takes_its_copies_with_it():
    flagged = job(id=jobright_id(NOW), source="jobright", reposted=True)
    copy, other = job(), job(id="linkedin:4507000002", title="Process Engineer")
    keep, drop = watch().split([copy, flagged, other])
    assert [j["title"] for j in keep] == ["Process Engineer"] and len(drop) == 2
    assert all(j["reposted"].startswith("reposted job") for j in drop) and "jobright copy" in copy["reposted"]


def test_jobright_moved_its_flag(caplog):
    def item(note):
        return {"jobResult": {"jobId": jobright_id(NOW)[9:], "jobTitle": "Engineer", "publishTime": NOW.strftime("%Y-%m-%d %H:%M:%S")}, "companyResult": {"companyName": "Acme"}, "jobNotes": {"notesMap": note}}
    read = lambda note: sources.JobrightSource()._items_to_jobs([item(note)], "", 24)[0]
    assert read({"is_repost": "1"})["reposted"] is True and read({"is_repost": "0", "linkedin_job_id": "4507537209"})["reposted"] is False
    assert read({"is_repost": "0", "linkedin_job_id": "4507537209"})["linkedin_id"] == "4507537209"
    sources.JobrightSource.fields_shown = False
    read({})
    assert "no is_repost note" in caplog.text


@pytest.mark.parametrize("page,hit", [
    ('<span class="posted-time-ago__text">Reposted 2 days ago</span>', True), ('<span class="posted-time-ago__text">5 hours ago</span>', False),
    ('<li><time class="job-search-card__listdate">Reposted 1 day ago</time></li>', False),      # a "similar jobs" card
    (f'<script type="application/ld+json">{{"datePosted": "{(NOW - timedelta(days=30)).isoformat()}"}}</script>', True),
    (f'<script type="application/ld+json">{{"datePosted": "{NOW.isoformat()}"}}</script>', False), ("", False)])
def test_linkedin_page(page, hit):
    assert bool(sources.linkedin_repost(page)) is hit


def test_yc_offers_companies_not_sent_before(monkeypatch):
    monkeypatch.setattr(sources, "_YC_HIRING", [{"name": f"Co{i}", "slug": f"co{i}", "one_liner": "robot engineer tools", "all_locations": "Austin, TX, USA", "team_size": 50 - i} for i in range(6)])
    ids = lambda seen: [j["id"] for j in sources.YCombinatorSource(2, returned_before=lambda j: j["id"] in seen).search("robot engineer", "", 24)]
    assert ids(set()) == ["yc:co0", "yc:co1"] and ids({"yc:co0", "yc:co1"}) == ["yc:co2", "yc:co3"]


# ---------- the whole run, night after night ----------

def test_three_nights_through_the_real_pipeline(tmp_path, monkeypatch):
    cfg = types.SimpleNamespace(roles=[{"keywords": "Industrial Engineer"}], raw={}, behavior={"min_resume_match_score": 0, "auto_watch_companies": False}, filters={}, output_dir=tmp_path, base_resume="industrial engineer lean")
    page = {"text": ""}
    monkeypatch.setattr(sources, "enrich_job_details", lambda j: {**j, "description": page["text"] or j["description"]})

    def night(n, *found):
        day = TODAY + timedelta(days=n)
        monkeypatch.setattr(reposts, "today_chicago", lambda: day)
        monkeypatch.setattr(sources, "search_all", lambda *a, **k: [dict(j) for j in found])
        db = core.DB(tmp_path / f"night{n}.sqlite")                                            # every CI run starts with an empty database
        db.set_run_tag("t")
        autopilot._collect_new_jobs(cfg, db, include_watched=False)
        return {r["id"]: (r["status"], r["skip_reason"]) for r in db.conn.execute("SELECT * FROM jobs")}

    first = night(0, job(), job(id=jobright_id(NOW - timedelta(days=9)), source="jobright", title="Lean Engineer"))
    assert first["linkedin:4507000001"][0] == "new" and [v[1][:12] for v in first.values() if v[0] == "skipped"] == ["reposted job"]
    second = night(1, job(id="linkedin:4507100000", company="Acme"), job(id="linkedin:4507100001", title="Lean Engineer"), job(id="linkedin:4507100002", title="Process Engineer"))
    assert {k: v[0] for k, v in second.items()} == {"linkedin:4507100000": "skipped", "linkedin:4507100001": "skipped", "linkedin:4507100002": "new"}
    page["text"] = "Previous applicants need not apply. " + "Build pumps. " * 60               # only the full page says it
    third = night(2, job(id="linkedin:4507200000", title="Plant Engineer"))
    assert third["linkedin:4507200000"][0] == "skipped" and "need not" in third["linkedin:4507200000"][1]


def test_a_job_already_in_a_lasting_database_keeps_its_status(tmp_path, monkeypatch):
    cfg = types.SimpleNamespace(roles=[], raw={}, behavior={"min_resume_match_score": 0, "auto_watch_companies": False}, filters={}, output_dir=tmp_path, base_resume="")
    db = core.DB(tmp_path / "a.sqlite")
    db.insert_job(job())
    db.conn.execute("UPDATE jobs SET first_seen=?", ((NOW - timedelta(days=3)).isoformat(),))
    monkeypatch.setattr(sources, "search_all", lambda *a, **k: [job(), job(id="linkedin:4507300000")])
    autopilot._collect_new_jobs(cfg, db, include_watched=False)
    assert {r["id"]: r["status"] for r in db.conn.execute("SELECT * FROM jobs")} == {"linkedin:4507000001": "new", "linkedin:4507300000": "skipped"}


# ---------- carrying the memory from one GitHub run to the next ----------

def test_memory_file_round_trip_and_forgetting(tmp_path):
    m = reposts.Memory()
    m.add([job()], TODAY - timedelta(days=reposts.KEEP_DAYS + 5))
    m.add([job(title="Process Engineer", id="linkedin:4507000009")], TODAY - timedelta(days=3))
    m.save(tmp_path / "m.json.gz", TODAY)
    back = reposts.Watch(reposts.Memory.load(tmp_path / "m.json.gz"), today=TODAY)
    assert back.why(job(id="linkedin:1234567899")) == "" and "already found" in back.why(job(id="linkedin:1234567899", title="Process Engineer"))
    assert b"acme" not in __import__("gzip").decompress((tmp_path / "m.json.gz").read_bytes()).lower()


def test_ci_loader(tmp_path, monkeypatch):
    db = core.DB(tmp_path / "n.sqlite")
    db.set_run_tag("t")
    db.insert_job(job())
    db.insert_job(job(id="yc:acme", source="ycombinator", url="https://www.ycombinator.com/companies/acme/jobs", title="Acme (YC S24) — open roles", company="Acme"))
    db.conn.execute("UPDATE jobs SET first_seen=?", ((NOW - timedelta(days=2)).isoformat(),))
    db.export_excel(tmp_path / "jobs.xlsx")
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.write(tmp_path / "jobs.xlsx", "jobs.xlsx")
    run = {"head_branch": "main", "head_repository_id": 1, "repository_id": 1}
    listed = [{"id": 7, "expired": False, "created_at": "2026-12-29T00:00:00Z", "workflow_run": run}, {"id": 8, "expired": False, "created_at": "2026-12-30T00:00:00Z", "workflow_run": {**run, "head_repository_id": 2}}]
    asked = []

    def gh(path, tries=5):
        asked.append(path)
        return z.getvalue() if path.endswith("/zip") else json.dumps({"artifacts": listed if "name=ie-jobs" in path else []}).encode()
    monkeypatch.setattr(repost_memory, "gh", gh)
    w = reposts.Watch(repost_memory.build("o/r"), today=TODAY)
    assert "already found" in w.why(job()) and w.returned_before({"id": "yc:acme", "source": "ycombinator"})
    assert [p for p in asked if p.endswith("/zip")] == ["repos/o/r/actions/artifacts/7/zip"]    # never one from a fork


def test_ci_loader_stops_the_run_when_it_cannot_load(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO", "o/r")
    monkeypatch.setattr(repost_memory, "build", lambda repo: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path)])
    assert repost_memory.main() == 1
    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path), "--go-on-without"])
    assert repost_memory.main() == 0 and "may be repeats" in (tmp_path / "repost_memory_note.txt").read_text()


def test_the_email_says_how_many_were_dropped():
    page = send_digest.build_html("Industrial", [{"Score /100": "90/100", "Reason / Mail Note": ""}, {"Score /100": "0/100", "Reason / Mail Note": "reposted job: on Jobright since 2026-07-01"}], [], "now", "careful")
    assert "1 reposts dropped" in page and "careful" in page
