"""Put together what earlier runs already found, before a CI run starts.

Each runner starts empty, so the memory travels as a workflow artifact. This
takes the newest repost-memory artifact of each track, then adds any workbook
that is newer than it. With no memory yet, it is built from every workbook
GitHub still has (30 days).

    GH_TOKEN=... REPO=owner/name python ci/repost_memory.py out/ie
"""
import argparse
import io
import json
import os
import pathlib
import subprocess
import sys
import time
import zipfile
from collections import defaultdict

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import reposts  # noqa: E402

TRACKS = ("ai", "ie")


def gh(path: str, tries: int = 5) -> bytes:
    for n in range(tries):
        r = subprocess.run(["gh", "api", path], capture_output=True)
        if r.returncode == 0:
            return r.stdout
        if n < tries - 1:
            time.sleep(5 * 2 ** n)
    raise RuntimeError(f"{path}: {r.stderr.decode(errors='replace').strip()[:300]}")


def artifacts(repo: str, name: str) -> list[dict]:
    """This repo's own artifacts of that name from main, newest first. A pull
    request from a fork can upload any name, so those are left out."""
    found = json.loads(gh(f"repos/{repo}/actions/artifacts?per_page=100&name={name}"))["artifacts"]
    own = [a for a in found if not a["expired"] and a["workflow_run"]["head_branch"] == "main"
           and a["workflow_run"]["head_repository_id"] == a["workflow_run"]["repository_id"]]
    return sorted(own, key=lambda a: a["created_at"], reverse=True)


def unpack(repo: str, artifact: dict, ending: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(gh(f"repos/{repo}/actions/artifacts/{artifact['id']}/zip"))) as z:
        return z.read(next(n for n in z.namelist() if n.endswith(ending)))


def read_workbook(data: bytes) -> dict:
    """{Chicago day: [jobs]} from one night's workbook, skipped rows included."""
    import openpyxl
    days = defaultdict(list)
    for ws in openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets:
        rows = ws.iter_rows(values_only=True)
        head = [str(h or "") for h in next(rows, ())]
        if "Apply URL" not in head:
            continue
        for row in rows:
            r = dict(zip(head, row))
            day, url, source = reposts.chicago_day(r.get("Found At")), str(r.get("Apply URL") or ""), str(r.get("Source") or "")
            if not day:
                continue
            tail = url.rstrip("/").rsplit("/", 1)[-1]
            if source == "ycombinator":          # .../companies/<slug>/jobs
                job_id = "yc:" + url.rstrip("/").rsplit("/", 2)[-2] if url.count("/") > 3 else ""
            elif source == "linkedin":
                job_id = "linkedin:" + tail.rsplit("-", 1)[-1]
            else:
                job_id = f"{source}:{tail}"
            days[day].append({"id": job_id, "source": source, "url": url, "title": r.get("Title"), "company": r.get("Company"),
                              "location": r.get("Location"), "apply_url": r.get("Employer Link")})
    return days


def build(repo: str) -> reposts.Memory:
    memory = reposts.Memory()
    for track in TRACKS:
        through = ""
        for a in artifacts(repo, f"repost-memory-{track}")[:1]:
            tmp = pathlib.Path(f"repost-memory-{track}.tmp")
            tmp.write_bytes(unpack(repo, a, ".json.gz"))
            old = reposts.Memory.load(tmp)
            tmp.unlink()
            memory.merge(old)
            through = old.through
        newer = [a for a in artifacts(repo, f"{track}-jobs") if a["created_at"] > through]
        for a in newer:
            for day, jobs in read_workbook(unpack(repo, a, ".xlsx")).items():
                memory.add(jobs, day)
        print(f"{track}: memory through {through or 'never'}, plus {len(newer)} workbooks")
    return memory


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--go-on-without", action="store_true")
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        memory = build(os.environ["REPO"])
    except Exception as e:
        print(f"the repost memory could not be loaded: {e}", file=sys.stderr)
        if not args.go_on_without:
            return 1
        (out / "repost_memory_note.txt").write_text(
            "Tonight the list of jobs from earlier nights could not be loaded, so some of these may be repeats.")
        return 0
    memory.save(out / reposts.MEMORY_FILE, reposts.today_chicago())
    print(f"repost memory ready: {len(memory.seen)} entries, LinkedIn ids for {len(memory.linkedin)} days")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
