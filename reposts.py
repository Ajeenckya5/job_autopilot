"""One repost check for every channel.

A job is dropped as a repost when any of these says so:

1. The channel says so: Jobright's is_repost note, "Reposted" on a LinkedIn or
   Indeed card, or wording such as "previous applicants need not apply".
2. Its id is older than its post date. A Jobright id starts with the second the
   job was first saved. LinkedIn ids count upward, so an id below the highest one
   seen 10+ days ago was opened back then, whatever date LinkedIn shows today.
3. The employer first posted it more than 3 days ago, going by the company job
   feed in feeds/ or the employer's own careers page.
4. It was in an earlier night's search: same id, same employer link, same company
   with the same title and place, or same company and place with the same text.
   A new id or another channel does not hide it.

Proof on one channel drops the job on all of them.

The cutoffs were measured on Dec 30, 2026, against employers' own dates: the
Jobright rule caught 153 of 169 old jobs and the LinkedIn rule 60 of 69, while
the LinkedIn rule dropped 1 of 66 new ones.

The memory behind check 4 keeps hashes and dates only, no company or job names.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse
from zoneinfo import ZoneInfo

log = logging.getLogger("autopilot.reposts")

MEMORY_FILE = "repost_memory.json.gz"
REASON = "reposted job"          # every skip reason written here starts with this
KEEP_DAYS = 120                  # forget a job this long after it was last seen
LINKEDIN_LAG_DAYS = 10           # ids of new LinkedIn jobs trail the newest id by up to about a week
JOBRIGHT_LAG_DAYS = 1.0
EMPLOYER_LAG_DAYS = 3
_CHICAGO = ZoneInfo("America/Chicago")

REPOST_RE = re.compile(
    r"\bre[-\s]?post(?:ed|ing|s)?\b"
    r"|\bre-?advertis(?:ed|ement|ing)\b"
    r"|\bpreviously\s+(?:posted|listed|advertised)\b"
    r"|\bposting\s+again\b"
    r"|\bopen\s+again\b"
    r"|\bstill\s+(?:hiring|accepting|open)\b.{0,60}?\b(?:posting|position|role)\b"
    r"|\b(?:previous|prior|past)\s+applicants?\b.{0,40}?\b(?:need\s+not|do\s+not\s+need|should\s+not)\b"
    r"|\b(?:previously|already)\s+applied\b.{0,60}?\b(?:need\s+not|do\s+not\s+need\s+to|no\s+need\s+to|should\s+not)\s+(?:re-?)?apply\b",
    re.IGNORECASE | re.DOTALL,
)


def today_chicago() -> date:
    return datetime.now(_CHICAGO).date()


def chicago_day(value: object) -> date | None:
    t = parse_time(value)
    return t.astimezone(_CHICAGO).date() if t else None


def parse_time(value: object) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# ---------- Names that stay the same when a job is listed again ----------

_CO_NOISE = {"inc", "incorporated", "llc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "lp", "llp", "the", "usa", "us"}
_TITLE_NOISE = {"remote", "hybrid", "onsite", "on", "site", "full", "time", "fulltime", "urgent", "urgently", "immediate", "immediately", "hiring", "now", "new", "opening",
                "job", "position", "req", "requisition", "a", "an", "the", "of", "for", "in", "at", "and", "to", "with", "m", "f", "d", "usa", "us"}
_TITLE_SAME = {"sr": "senior", "jr": "junior", "mfg": "manufacturing", "engr": "engineer", "eng": "engineer", "mgr": "manager", "ops": "operations",
               "1": "i", "2": "ii", "3": "iii", "4": "iv", "5": "v"}
_STATES = set("al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy dc".split())
_VAGUE_PLACE = re.compile(r"^(?:united states(?: of america)?|usa?|u s|remote|anywhere|nationwide|multi(?:ple)? locations?|various.*|see listings|hybrid|)$")


def _words(text: object) -> list[str]:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", plain.replace("'", "")).split()


def company_key(name: object) -> str:
    words = _words(re.sub(r"\([^)]*\)", " ", str(name or "")))
    return " ".join(w for w in words if w not in _CO_NOISE) or " ".join(words)


def place_key(place: object) -> str:
    """The city, or '' when the listing only says something like "United States"."""
    text = re.sub(r"\([^)]*\)", " ", str(place or ""))
    for part in re.split(r"[,;|/]", text):
        city = " ".join(_words(part))
        city = re.sub(r"^greater | (?:metropolitan|metro|bay)? ?area$| metroplex$", "", city).strip()
        if _VAGUE_PLACE.match(city):
            continue
        return "" if city in _STATES else city
    return ""


def title_key(title: object, place: object = "") -> str:
    """The title's words in a fixed order, without requisition numbers, work
    mode or the job's own city. "Engineer, Industrial 2" equals "Industrial
    Engineer II"; levels and shifts still count as different jobs."""
    text = re.sub(r"#?\b[A-Za-z]{0,4}[-_]?\d{4,}\b", " ", str(title or ""))
    # A state code counts only in capitals after a comma, dash or bracket, so "OR" goes and "or" stays.
    text = re.sub(r"(?<=[,(\-–] )(?:%s)\b|(?<=[,(])(?:%s)\b" % (("|".join(sorted(s.upper() for s in _STATES)),) * 2), " ", text)
    words = [_TITLE_SAME.get(w, w) for w in _words(text)]
    city = set(place_key(place).split())
    kept = [w for w in words if w not in _TITLE_NOISE and w not in city]
    return " ".join(sorted(set(kept or words)))


_TRACKING = re.compile(r"^(?:utm_|gh_src|src$|source$|ref|lever-|trk|gclid|fbclid|iis|iisn|mode$|codes?$|jobboard|rx_|cid$)", re.I)


def link_key(url: object) -> str:
    """An employer link without its tracking parts, or '' when it does not point
    at one particular job (a plain careers page is shared by every opening)."""
    u = urlparse(str(url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        return ""
    query = sorted((k.lower(), v) for k, v in parse_qsl(u.query) if not _TRACKING.match(k))
    path = re.sub(r"/(?:apply|application|login)/?$", "", u.path.rstrip("/"), flags=re.I)
    if not re.search(r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}", f"{path}?{urlencode(query)}", re.I):
        return ""
    return f"{u.hostname.removeprefix('www.')}{path.lower()}?{urlencode(query)}"


def linkedin_id(job: dict) -> int:
    """The job's LinkedIn number, also when Jobright passes one along. 0 if none."""
    raw = str(job.get("linkedin_id") or "")
    if job.get("source") == "linkedin":
        m = re.search(r"(\d{8,})", str(job.get("id") or "")) or re.search(r"(\d{8,})(?:\D|$)", str(job.get("url") or ""))
        raw = m.group(1) if m else ""
    return int(raw) if re.fullmatch(r"\d{8,11}", raw) else 0


def _text_key(job: dict) -> str:
    words = _words(job.get("description"))
    return hashlib.blake2b(" ".join(words[:150]).encode(), digest_size=8).hexdigest() if len(words) >= 80 else ""


def keys(job: dict) -> tuple[set[str], set[str]]:
    """(what to remember about this job, what to look for in the memory)"""
    both: set[str] = set()
    if job.get("id"):
        both.add(f"id {job['id']}")
    if n := linkedin_id(job):
        both.add(f"id linkedin:{n}")
    for url in (job.get("apply_url"), job.get("url")):
        if link := link_key(url):
            both.add(f"link {link}")
    remember, look = set(both), set(both)
    co, title, city = company_key(job.get("company")), title_key(job.get("title"), job.get("location")), place_key(job.get("location"))
    if co and title:
        name = f"job {co}|{title}|"
        remember |= {name + (city or "~"), name + "*"}
        # A listing with no city matches the same job in any city, and the other way round.
        look |= {name + city, name + "~"} if city else {name + "*"}
        if text := _text_key(job):
            both_text = f"text {co}|{text}|{city or '~'}"
            remember.add(both_text)
            look.add(both_text)
    return remember, look


# ---------- What earlier nights returned ----------

class Memory:
    def __init__(self) -> None:
        self.seen: dict[str, tuple[int, int]] = {}      # hash -> (first day, last day) as ordinals
        self.linkedin: dict[int, int] = {}              # day -> highest LinkedIn id that day
        self.through = ""                               # when it was last saved

    @staticmethod
    def _hash(key: str) -> str:
        return hashlib.blake2b(key.encode(), digest_size=6).hexdigest()

    @classmethod
    def load(cls, path: Path) -> "Memory":
        m = cls()
        if Path(path).exists():
            with gzip.open(path, "rt") as f:
                d = json.load(f)
            m.seen = {k: (int(a), int(b)) for k, (a, b) in d["seen"].items()}
            m.linkedin = {int(k): int(v) for k, v in d["linkedin"].items()}
            m.through = d["through"]
        return m

    def merge(self, other: "Memory") -> None:
        for k, (first, last) in other.seen.items():
            a, b = self.seen.get(k, (first, last))
            self.seen[k] = (min(a, first), max(b, last))
        for day, top in other.linkedin.items():
            self.linkedin[day] = max(top, self.linkedin.get(day, 0))

    def add(self, jobs: list[dict], day: date) -> None:
        d = day.toordinal()
        for job in jobs:
            for key in keys(job)[0]:
                h = self._hash(key)
                first, last = self.seen.get(h, (d, d))
                self.seen[h] = (min(first, d), max(last, d))
        # Not the very top one: a single odd id must not mark later jobs as old.
        ids = sorted(i for i in map(linkedin_id, jobs) if i)
        if len(ids) >= 30:
            self.linkedin[d] = max(ids[int(0.98 * (len(ids) - 1))], self.linkedin.get(d, 0))

    def seen_before(self, job: dict, today: date) -> date | None:
        """The first earlier day this job was found. A second run on the same day
        is the same edition, so today's own sightings do not count."""
        t = today.toordinal()
        days = [self.seen[h][0] for h in map(self._hash, keys(job)[1]) if h in self.seen]
        days = [d for d in days if d < t]
        return date.fromordinal(min(days)) if days else None

    def linkedin_opened_before(self, number: int, today: date) -> date | None:
        """The day by which LinkedIn had already given out this id, if 10+ days ago."""
        limit = today.toordinal() - LINKEDIN_LAG_DAYS
        days = [d for d, top in self.linkedin.items() if d <= limit and number < top]
        return date.fromordinal(min(days)) if days else None

    def save(self, path: Path, today: date) -> None:
        cut = today.toordinal() - KEEP_DAYS
        self.seen = {k: v for k, v in self.seen.items() if v[1] >= cut}
        self.linkedin = {d: top for d, top in self.linkedin.items() if d >= cut}
        self.through = datetime.now(timezone.utc).isoformat()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        with gzip.open(part, "wt") as f:
            json.dump({"through": self.through, "linkedin": self.linkedin, "seen": self.seen}, f, separators=(",", ":"))
        part.replace(path)


# ---------- When the employer itself first posted the job ----------

def employer_dates(feeds: Path) -> dict[tuple[str, str], list[tuple[str, date]]]:
    """(company, title) -> [(city, first posted)] from the company job feed."""
    out: dict[tuple[str, str], list[tuple[str, date]]] = {}
    for path in sorted(Path(feeds).glob("*.json")):
        if path.name in ("manifest.json", "lexicon.json"):
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            log.warning("company feed %s can't be read: %s", path.name, e)
            continue
        for j in data["jobs"] if isinstance(data, dict) else data:
            posted, place = parse_time(j.get("posted_at")), j.get("location_raw")
            if posted:
                out.setdefault((company_key(j.get("company")), title_key(j.get("title"), place)), []).append((place_key(place), posted.date()))
    return out


# ---------- The check ----------

class Watch:
    """The four checks for one run."""

    def __init__(self, memory: Memory, feeds: Path | None = None, today: date | None = None) -> None:
        self.memory, self.today = memory, today or today_chicago()
        self.employers = employer_dates(feeds) if feeds else {}

    def returned_before(self, job: dict) -> bool:
        return self.memory.seen_before(job, self.today) is not None

    def why(self, job: dict) -> str:
        """Why this job is a repost, or ''."""
        flag = job.get("reposted")
        if flag:
            return flag if isinstance(flag, str) and flag.startswith(REASON) else f"{REASON}: {job.get('source') or 'the channel'} marks it as reposted"
        if m := REPOST_RE.search(f"{job.get('title') or ''} {job.get('description') or ''}"):
            return f'{REASON}: the posting says "{" ".join(m.group(0).split())[:80]}"'

        shown = parse_time(job.get("posted_at")) or datetime.now(timezone.utc)
        m = re.fullmatch(r"jobright:([0-9a-f]{8})[0-9a-f]{16}", str(job.get("id") or ""))
        if m:
            first = datetime.fromtimestamp(int(m.group(1), 16), timezone.utc)
            if shown - first >= timedelta(days=JOBRIGHT_LAG_DAYS):
                return f"{REASON}: on Jobright since {first.date()}"
        if (n := linkedin_id(job)) and (day := self.memory.linkedin_opened_before(n, self.today)):
            return f"{REASON}: LinkedIn opened it before {day}"

        first_day = self._employer_first(job)
        if first_day and (self.today - first_day).days > EMPLOYER_LAG_DAYS:
            return f"{REASON}: the employer first posted it on {first_day}"
        if day := self.memory.seen_before(job, self.today):
            return f"{REASON}: already found on {day}"
        return ""

    def _employer_first(self, job: dict) -> date | None:
        if job.get("source") == "careers":
            own = parse_time(job.get("posted_at"))
            return own.date() if own else None
        city = place_key(job.get("location"))
        listed = self.employers.get((company_key(job.get("company")), title_key(job.get("title"), job.get("location"))), [])
        days = [d for c, d in listed if not c or not city or c == city]
        return max(days) if days else None      # several openings: the newest decides, so a real new one stays

    def split(self, jobs: list[dict]) -> tuple[list[dict], list[dict]]:
        """(new jobs, reposts). A repost on one channel takes its copies on the
        other channels with it. Each repost's reason is in job["reposted"]."""
        proof: dict[str, str] = {}
        for job in jobs:
            job["reposted"] = self.why(job)
            if job["reposted"]:
                for key in keys(job)[0]:
                    proof.setdefault(key, f"{job['reposted']} ({job.get('source')} copy)")
        for job in jobs:
            if not job["reposted"]:
                job["reposted"] = next((proof[k] for k in sorted(keys(job)[1]) if k in proof), "")
        return [j for j in jobs if not j["reposted"]], [j for j in jobs if j["reposted"]]
