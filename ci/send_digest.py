"""Email one track's workbook as a ranked digest, with the .xlsx attached.

`autopilot.py run` stops before the mailer in manual_apply_only mode, so this is
the piece that actually delivers. Credentials come from the environment, never
from the repo:

    GMAIL_ADDRESS        sender + recipient default
    GMAIL_APP_PASSWORD   16-char Google app password (NOT the account password)

    python ci/send_digest.py --xlsx out/ai/jobs.xlsx --label "ML & AI" --top 25
"""
import argparse
import datetime
import html
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import core  # noqa: E402


def load_jobs(xlsx: pathlib.Path) -> list[dict]:
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    # One jobs sheet per UTC date, plus a small "Summary" sheet. The 5 PM Chicago
    # run crosses midnight UTC, so one run's jobs are usually split over two sheets.
    jobs: list[dict] = []
    for ws in wb.worksheets:
        rows = ws.iter_rows(values_only=True)
        hdr = [str(h) if h is not None else "" for h in next(rows, ())]
        if any("score" in h.lower() for h in hdr) and any("title" in h.lower() for h in hdr):
            jobs += [dict(zip(hdr, r)) for r in rows]
    # Only this run's rows, when the workbook marks them.
    this_run = [j for j in jobs if "new run" in str(pick(j, "status") or "").lower()]
    return this_run or jobs


def pick(d: dict, *needles: str):
    for k, v in d.items():
        low = k.lower()
        if all(n in low for n in needles):
            return v
    return None


def score_of(job: dict) -> int:
    """The score as a number. The workbook writes it as "95/100"."""
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(pick(job, "score") or ""))
    return int(float(m.group(1))) if m else -1


def reposts_dropped(jobs: list[dict]) -> int:
    return sum(str(pick(j, "reason") or "").startswith("reposted job") for j in jobs)


def build_html(label: str, jobs: list[dict], shown: list[dict], stamp: str, note: str = "") -> str:
    rows = []
    for j in shown:
        title = html.escape(str(pick(j, "title") or "?"))
        company = html.escape(str(pick(j, "company") or "?"))
        loc = html.escape(str(pick(j, "location") or ""))
        url = str(pick(j, "apply", "url") or pick(j, "url") or "")
        fit = html.escape(str(pick(j, "fit") or "")[:160])
        sc = score_of(j)
        colour = "#16a34a" if sc >= 75 else "#ca8a04" if sc >= 55 else "#6b7280"
        link = (f'<a href="{html.escape(url, quote=True)}" '
                f'style="color:#2563eb;text-decoration:none;">{title}</a>') if url else title
        rows.append(
            f'<tr>'
            f'<td style="padding:6px 10px;font-weight:700;color:{colour};'
            f'border-bottom:1px solid #eee;">{sc if sc >= 0 else "-"}</td>'
            f'<td style="padding:6px 10px;border-bottom:1px solid #eee;">{link}'
            f'<div style="color:#6b7280;font-size:12px;">{company}'
            f'{" &middot; " + loc if loc else ""}</div>'
            f'{f"<div style=color:#9ca3af;font-size:11px;>{fit}</div>" if fit else ""}'
            f'</td></tr>'
        )
    scored = [j for j in jobs if score_of(j) >= 0]
    strong = len([j for j in scored if score_of(j) >= 75])
    review = len([j for j in scored if 55 <= score_of(j) < 75])
    return (
        f'<div style="font-family:-apple-system,Segoe UI,sans-serif;max-width:720px;">'
        f'<h2 style="margin:0 0 4px 0;">{html.escape(label)} &mdash; {len(jobs)} jobs</h2>'
        f'<div style="color:#6b7280;font-size:13px;margin-bottom:14px;">'
        f'{stamp} &middot; {strong} strong (75+) &middot; {review} worth a review (55-74) '
        f'&middot; {reposts_dropped(jobs)} reposts dropped &middot; full workbook attached</div>'
        f'{f"<div style=color:#b91c1c;font-size:13px;margin-bottom:14px;>{html.escape(note)}</div>" if note else ""}'
        f'<table style="border-collapse:collapse;width:100%;font-size:14px;">'
        f'<tr><th style="text-align:left;padding:6px 10px;border-bottom:2px solid #ddd;">Score</th>'
        f'<th style="text-align:left;padding:6px 10px;border-bottom:2px solid #ddd;">Role</th></tr>'
        f'{"".join(rows) or "<tr><td colspan=2 style=padding:10px;>No scored jobs this run.</td></tr>"}'
        f'</table></div>'
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--to", default="")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--min-score", type=int, default=0)
    args = ap.parse_args()

    address = os.environ.get("GMAIL_ADDRESS", "").strip()
    app_pw = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    to = args.to.strip() or address
    if not (address and app_pw and to):
        print("GMAIL_ADDRESS / GMAIL_APP_PASSWORD not set — skipping digest email",
              file=sys.stderr)
        return 0

    xlsx = pathlib.Path(args.xlsx)
    if not xlsx.exists():
        print(f"no workbook at {xlsx} — nothing to send", file=sys.stderr)
        return 0

    jobs = load_jobs(xlsx)
    ranked = sorted((j for j in jobs if score_of(j) >= args.min_score),
                    key=score_of, reverse=True)[:args.top]
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    # Attach under a dated name so saved mail doesn't collapse into one file.
    dated = xlsx.with_name(
        f"{args.label.replace(' & ', '_').replace(' ', '_')}"
        f"_{datetime.datetime.now().strftime('%Y-%m-%d_%Hh%M')}.xlsx"
    )
    dated.write_bytes(xlsx.read_bytes())

    mailer = core.Gmailer(address=address, app_password=app_pw, send=True)
    subject = f"{args.label}: {len(jobs)} jobs ({stamp})"
    note = xlsx.with_name("repost_memory_note.txt")   # written by ci/repost_memory.py when the memory could not be loaded
    mailer.send(to, subject, build_html(args.label, jobs, ranked, stamp, note.read_text() if note.exists() else ""), [dated])
    print(f"digest sent to {to}: {len(jobs)} jobs, {len(ranked)} listed, "
          f"attachment={dated.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
