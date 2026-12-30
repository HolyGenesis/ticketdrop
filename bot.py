"""Ticket Drop Bot: finds upcoming concert and festival ticket sale dates.

1. Artists = Spotify's 100 most-listened-to artists + everyone on the Billboard Hot 100,
   with duplicates removed.
2. Looks each artist up on Ticketmaster, then searches for music festivals.
3. Writes REPORT.md (to read), POSTS.md (Facebook, Instagram and email drafts),
   data/drops.csv (spreadsheet) and data/drops.json (for an app).

Needs the TICKETMASTER_API_KEY environment variable to look up tickets; without it, only
the artist list is updated. Uses only Python's standard library.
"""
import csv
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# ---- Settings you can change ----
COUNTRY = os.environ.get("COUNTRY", "US")            # two-letter country code
TIMEZONE = ZoneInfo(os.environ.get("REPORT_TZ", "America/Los_Angeles"))
TOP_ARTISTS = 100
POST_DAYS = 7          # POSTS.md covers sales starting in the next 7 days
POST_ITEMS = 10        # most drops to list in one post
# ---------------------------------

HOT100_URL = "https://raw.githubusercontent.com/mhollingshead/billboard-hot-100/main/recent.json"
TOP_URL = "https://kworb.net/spotify/listeners.html"
TM_URL = os.environ.get("TM_URL", "https://app.ticketmaster.com/discovery/v2")
API_KEY = os.environ.get("TICKETMASTER_API_KEY", "").strip()
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
NOW = datetime.now(timezone.utc)

# Acts whose own name contains a comma, "&" or "with", so it must not be split up.
KEEP_WHOLE = [
    "Tyler, The Creator", "Earth, Wind & Fire", "Simon & Garfunkel", "Brooks & Dunn",
    "Mumford & Sons", "Maddie & Tae", "Big & Rich", "Hall & Oates", "Daryl Hall & John Oates",
    "Crosby, Stills & Nash", "Crosby, Stills, Nash & Young", "Peter, Paul & Mary",
    "Blood, Sweat & Tears", "Nico & Vinz", "Macklemore & Ryan Lewis", "Above & Beyond",
    "Chloe x Halle", "AC/DC", "Sleeping With Sirens", "Emerson, Lake & Palmer",
    "Angus & Julia Stone", "Jay & Silent Bob", "Seals & Crofts", "John & Yoko", "Captain & Tennille",
]
ALIASES = {"pnk": "pink", "keha": "kesha", "aaprocky": "asaprocky"}
BACKING = re.compile(r"\b(orchestra|chorus|choir|singers)\b", re.I)


def fetch(url, tries=3):
    """Download a page as text, retrying temporary failures."""
    req = urllib.request.Request(url, headers={"User-Agent": "ticketdrop-bot/1.0"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == tries - 1:
                raise
        time.sleep(3 * (attempt + 1))


# ---------- Artists ----------

def key(name):
    """Comparison form of a name, so 'Karol G' = 'KAROL G' and 'Beyonce' = 'Beyoncé'."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", "and")
    s = re.sub(r"^the\s+", "", s.strip())
    s = "".join(c for c in s if c.isalnum())
    return ALIASES.get(s, s) or name.strip().lower()


def split_credit(credit, known=frozenset()):
    """'Drake, Don Toliver & Yebba' -> ['Drake', 'Don Toliver', 'Yebba']."""
    held = {}
    for i, act in enumerate(KEEP_WHOLE):
        token = f"\x00{i}\x00"
        credit, n = re.subn(rf"(?<!\w){re.escape(act)}(?!\w)", token, credit, flags=re.I)
        if n:
            held[token] = act
    out = []
    for part in re.split(r"\s+(?:featuring|feat\.?|ft\.?|with|x)\s+|/", credit, flags=re.I):
        pieces = [""]
        for bit in re.split(r"(\s*,\s*|\s+&\s+)", part):
            if re.fullmatch(r"\s*,\s*|\s+&\s+", bit):
                pieces.append(bit)
            elif len(pieces) > 1 and pieces[-1].strip() == "&" and \
                    re.match(r"(the|his|her)\s", bit, re.I) and key(bit) not in known:
                pieces.pop()                       # "King Gizzard & The Lizard Wizard"
                pieces[-1] += " & " + bit
            elif len(pieces) > 1:
                pieces[-1] = bit
            else:
                pieces[0] = bit
        out += pieces
    names = [held.get(p.strip(), p.strip()) for p in out]
    return [n for n in names if n and not BACKING.search(n)]


def parse_top(page):
    names = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)(?=<td|</td>|$)", row, re.S | re.I)
        text = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cells]
        if len(text) >= 2 and text[0].isdigit() and text[1]:
            names.append(text[1])
        elif text and not text[0].isdigit() and "<a" in cells[0]:
            names.append(text[0])
    return names[:TOP_ARTISTS]


def parse_hot100(text):
    return [row["artist"] for row in json.loads(text)["data"]]


def load_list(label, url, parse, minimum, saved, notes):
    """Get a live list. If the site is down or changed, use the last saved copy."""
    try:
        names = parse(fetch(url))
        if len(names) < minimum:
            raise ValueError(f"only {len(names)} names found")
        saved[label] = {"updated": NOW.date().isoformat(), "names": names}
    except Exception as e:
        if label not in saved:
            raise SystemExit(f"Could not load {label} and there is no saved copy: {e}")
        notes.append(f"{label} could not be refreshed; using the copy from {saved[label]['updated']}.")
        print(f"WARNING {label}: {type(e).__name__}: {e}")
    return saved[label]["names"]


def build_artists(top, credits):
    """Merge both lists, keeping one entry per artist and noting which list(s) they are on."""
    known = {key(n) for n in top} | {
        key(c) for c in credits if not re.search(r",|&|/|\b(with|featuring|feat|x)\b", c, re.I)}
    artists = {}
    for name in top:
        artists.setdefault(key(name), {"name": name, "lists": ["Top 100"]})
    for credit in credits:
        for name in split_credit(credit, known):
            a = artists.setdefault(key(name), {"name": name, "lists": []})
            if "Hot 100" not in a["lists"]:
                a["lists"].append("Hot 100")
    return list(artists.values())


# ---------- Ticketmaster ----------

def tm(path, **params):
    time.sleep(0.25)                               # stay under 5 requests per second
    query = urllib.parse.urlencode({**params, "apikey": API_KEY})
    return json.loads(fetch(f"{TM_URL}/{path}.json?{query}"))


def tm_events(max_pages=4, **params):
    events = []
    for page in range(max_pages):
        res = tm("events", countryCode=COUNTRY, size=200, page=page, **params)
        events += res.get("_embedded", {}).get("events", [])
        if page + 1 >= res.get("page", {}).get("totalPages", 0):
            break
    return events


def find_attraction(name):
    """Ticketmaster's ID for this exact artist. Tribute acts have different names, so are skipped."""
    res = tm("attractions", keyword=name, classificationName="music", size=50)
    hits = [a for a in res.get("_embedded", {}).get("attractions", [])
            if key(a.get("name", "")) == key(name)]
    if not hits:
        return None
    return max(hits, key=lambda a: a.get("upcomingEvents", {}).get("_total", 0))["id"]


def when(value):
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return d if d.year > 2000 else None        # 1900 is used as "not set"
    except (AttributeError, ValueError):
        return None


def is_festival(ev):
    kinds = {(c.get(f) or {}).get("name", "").lower()
             for c in ev.get("classifications", []) for f in ("type", "subType")}
    name = re.sub(r"festival (hall|pier|theatre|theater|plaza)", "", ev.get("name", ""), flags=re.I)
    return "festival" in kinds or bool(re.search(r"\bfestival\b|fest\b", name, re.I))


def to_row(ev, artist=""):
    """Boil a Ticketmaster event down to what we report. None = cancelled or already happened."""
    dates = ev.get("dates", {})
    start = dates.get("start", {})
    day = start.get("localDate", "")
    if dates.get("status", {}).get("code") in ("cancelled", "canceled"):
        return None
    if day and day < NOW.astimezone(TIMEZONE).date().isoformat():
        return None
    venue = (ev.get("_embedded", {}).get("venues") or [{}])[0]
    sales = ev.get("sales", {})
    public = sales.get("public", {})
    public_at = when(public.get("startDateTime"))
    presales = []
    for p in sales.get("presales", []):
        s, e = when(p.get("startDateTime")), when(p.get("endDateTime"))
        if s and (e is None or e > NOW) and (s > NOW or public_at is None or public_at > NOW):
            presales.append((s, p.get("name") or "Presale"))
    presales.sort()

    if any(s <= NOW for s, _ in presales):
        status = "presale open"
    elif presales or (public_at and public_at > NOW):
        status = "upcoming"
    elif public_at is None:
        status = "date to be announced"
    else:
        status = "on sale"
    upcoming = [(s, n) for s, n in presales if s > NOW]
    if public_at and public_at > NOW:
        upcoming.append((public_at, "General sale"))
    nxt = min(upcoming, default=(None, ""))
    return {
        "id": ev["id"], "event": ev.get("name", ""), "artists": [artist] if artist else [],
        "festival": is_festival(ev), "status": status,
        "next_sale": nxt[0].isoformat() if nxt[0] else "", "next_sale_type": nxt[1],
        "general_sale": public_at.isoformat() if public_at else "",
        "event_date": day, "event_time": start.get("localTime", ""),
        "venue": venue.get("name", ""), "city": venue.get("city", {}).get("name", ""),
        "state": venue.get("state", {}).get("stateCode", ""), "url": ev.get("url", ""),
    }


def dedupe(rows):
    """One row per show. Joint shows list every artist; extra listings (VIP etc.) are merged."""
    by_id = {}
    for r in rows:
        old = by_id.setdefault(r["id"], r)
        old["artists"] += [a for a in r["artists"] if a not in old["artists"]]
    shows = {}
    for r in by_id.values():
        who = tuple(sorted(r["artists"])) or key(r["event"])
        k = (who, r["event_date"], r["event_time"], key(r["venue"] or r["id"]))
        if not r["event_date"]:
            k = r["id"]
        best = shows.get(k)
        rank = lambda x: (x["status"] == "on sale", x["next_sale"] or "9999", len(x["event"]))
        if best is None or rank(r) < rank(best):
            shows[k] = r
    return sorted(shows.values(), key=lambda r: (r["next_sale"] or "9999", r["event_date"]))


# ---------- Output ----------

def nice(iso):
    if not iso:
        return "TBA"
    d = datetime.fromisoformat(iso).astimezone(TIMEZONE)
    return f"{d:%a %b} {d.day}, {d.year} {d.hour % 12 or 12}:{d:%M %p %Z}"


def cell(text):
    return re.sub(r"\s+", " ", str(text)).replace("|", "/").replace("[", "(").replace("]", ")").strip()


def table(rows):
    lines = ["| Next sale | Type | Show | Artist | Show date | Where |", "|---|---|---|---|---|---|"]
    for r in rows:
        place = ", ".join(x for x in (r["venue"], r["city"], r["state"]) if x)
        name = cell(r["event"])
        link = f"[{name}]({r['url']})" if r["url"].startswith("https://") else name
        new = "🆕 " if r["new"] else ""
        sale = nice(r["next_sale"])
        kind = r["next_sale_type"]
        if r["status"] == "presale open":
            sale = "**Presale open now**" + (f"; next {sale}" if r["next_sale"] else "")
        lines.append(f"| {sale} | {cell(kind)} | {new}{link} | {cell(', '.join(r['artists']))} "
                     f"| {r['event_date'] or 'TBA'} | {cell(place)} |")
    return lines


def write_report(artists, rows, notes):
    drops = [r for r in rows if r["status"] != "on sale"]
    concerts = [r for r in drops if not r["festival"]]
    fests = [r for r in drops if r["festival"]]
    onsale = [r for r in rows if r["status"] == "on sale"]
    out = ["# Ticket drops", "", f"Updated {nice(NOW.isoformat())}. Checked {len(artists)} artists "
           f"(no duplicates) and music festivals in {COUNTRY}. 🆕 = new since the last check.", ""]
    out += [f"> ⚠️ {n}" for n in notes] + ([""] if notes else [])
    for title, group in (("Concerts", concerts), ("Festivals", fests)):
        out += [f"## {title}: {len(group)} upcoming", ""]
        out += table(group) if group else ["Nothing announced right now."]
        out += [""]
    out += [f"## Already on sale: {len(onsale)} shows", ""]
    counts = {}
    for r in onsale:
        for a in r["artists"] or (["Festivals"] if r["festival"] else []):
            counts[a] = counts.get(a, 0) + 1
    out += [", ".join(f"{cell(a)} ({n})" for a, n in sorted(counts.items(), key=lambda x: x[0].lower()))
            or "None.", "", "Full details for every show are in [data/drops.csv](data/drops.csv).", ""]
    (ROOT / "REPORT.md").write_text("\n".join(out), encoding="utf-8")


def write_waiting_report(artists, notes):
    out = ["# Ticket drops", "", f"Updated {nice(NOW.isoformat())}.", "",
           "**Ticket sales are not being checked yet.** The bot is waiting for its Ticketmaster key "
           "(steps 1 and 2 in [README.md](README.md)).", ""]
    out += [f"> ⚠️ {n}" for n in notes] + ([""] if notes else [])
    out += [f"## Artists it will track: {len(artists)}", "", "| Artist | List |", "|---|---|"]
    out += [f"| {cell(a['name'])} | {' + '.join(a['lists'])} |" for a in artists]
    (ROOT / "REPORT.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def week_drops(artists, rows):
    """The coming week's sales, one line per artist and sale time, biggest artists first."""
    order = {a["name"]: i for i, a in enumerate(artists)}
    groups = {}
    for r in rows:
        if r["next_sale"] and datetime.fromisoformat(r["next_sale"]) <= NOW + timedelta(days=POST_DAYS):
            who = r["event"] if r["festival"] or not r["artists"] else " & ".join(r["artists"])
            groups.setdefault((who, r["next_sale"]), []).append(r)
    ranked = sorted(groups.items(), key=lambda g: min([order.get(a, 999) for a in g[1][0]["artists"]] or [500]))
    drops = []
    for (who, sale), shows in ranked[:POST_ITEMS]:
        cities = list(dict.fromkeys(s["city"] for s in shows if s["city"]))
        place = ", ".join(cities[:3]) + (f" + {len(cities) - 3} more" if len(cities) > 3 else "")
        drops.append({"who": cell(who), "sale": sale, "when": nice(sale), "place": cell(place),
                      "kind": cell(shows[0]["next_sale_type"]), "url": shows[0]["url"]})
    return sorted(drops, key=lambda d: d["sale"])


def write_posts(artists, rows):
    drops = week_drops(artists, rows)
    out = ["# Posts ready to use", "", f"Written {nice(NOW.isoformat())}. Check each sale time on the ticket "
           "page before posting, because times can change.", ""]
    if not drops:
        out += [f"No ticket sales start in the next {POST_DAYS} days, so there is nothing to post.", ""]
    else:
        line = lambda d: f"🎟️ {d['who']}" + (f" ({d['place']})" if d["place"] else "") + f"\n{d['kind']}: {d['when']}"
        tags = " ".join(dict.fromkeys("#" + re.sub(r"\W", "", d["who"]) for d in drops[:5]))
        fb = ["Ticket drops this week! Who are you trying to see?", ""]
        fb += [f"{line(d)}\n{d['url']}\n" for d in drops] + ["Tag your concert crew 👇"]
        ig = ["Ticket drops this week 🎶 Save this post so you don't miss one.", ""]
        ig += [line(d) + "\n" for d in drops] + ["Ticket links in bio.", "", f"#ticketdrop #concerts #livemusic {tags}"]
        mail = [f"Subject: {len(drops)} ticket drop{'s' * (len(drops) != 1)} coming up this week", "", "Hi,", "",
                "These tickets go on sale in the next few days:", ""]
        mail += [f"{line(d)}\nTickets: {d['url']}\n" for d in drops]
        mail += ["Sale times can change, so check the ticket page before the sale starts."]
        for title, body in (("Facebook", fb), ("Instagram", ig), ("Email", mail)):
            out += [f"## {title}", "", "```text", *body, "```", ""]
    (ROOT / "POSTS.md").write_text("\n".join(out), encoding="utf-8")


def safe(value):
    """Stop spreadsheets from treating listing text as a formula."""
    return "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value


def main():
    DATA.mkdir(exist_ok=True)
    lists_file, drops_file = DATA / "artist_lists.json", DATA / "drops.json"
    saved = json.loads(lists_file.read_text(encoding="utf-8")) if lists_file.exists() else {}
    notes = []
    top = load_list("Top 100 artists", TOP_URL, parse_top, TOP_ARTISTS, saved, notes)
    hot = load_list("Billboard Hot 100", HOT100_URL, parse_hot100, 90, saved, notes)
    artists = build_artists(top, hot)
    print(f"{len(artists)} artists after removing duplicates")

    if not API_KEY:                                # no key yet: keep the artist list fresh, skip tickets
        lists_file.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        write_waiting_report(artists, notes)
        print("No TICKETMASTER_API_KEY yet, so ticket sales were not checked. See README.md.")
        return

    rows, failed = [], []
    for a in artists:
        try:
            aid = find_attraction(a["name"])
            if aid:
                rows += [to_row(e, a["name"]) for e in tm_events(attractionId=aid)]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise SystemExit("Ticketmaster rejected the API key. Check the secret in README.md step 2.")
            failed.append(a["name"])
        except Exception as e:
            print(f"WARNING {a['name']}: {type(e).__name__}")
            failed.append(a["name"])
    if len(failed) > len(artists) / 4:
        raise SystemExit(f"Ticketmaster failed for {len(failed)} artists; keeping the previous report.")
    if failed:
        notes.append("Could not check: " + ", ".join(failed) + ". They will be tried again next time.")

    # Search twice: festivals whose sale has not started yet, then all festivals.
    festival_problem = False
    for extra in ({"onsaleStartDateTime": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}, {"sort": "date,asc"}):
        for word in ("festival", "fest"):
            try:
                found = tm_events(keyword=word, classificationName="music", **extra)
                rows += [to_row(e) for e in found if is_festival(e)]
            except Exception as e:
                print(f"WARNING festivals: {type(e).__name__}: {getattr(e, 'code', '')}")
                festival_problem = True
    if festival_problem:
        notes.append("Part of the festival search failed, so some festivals may be missing.")

    rows = dedupe([r for r in rows if r])
    first_run = not drops_file.exists()
    before = set() if first_run else {r["id"] for r in json.loads(drops_file.read_text(encoding="utf-8"))["shows"]}
    for r in rows:
        r["new"] = not first_run and r["id"] not in before

    lists_file.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    drops_file.write_text(json.dumps({"updated": NOW.isoformat(), "artists": artists, "shows": rows},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    fields = ["status", "next_sale", "next_sale_type", "general_sale", "event", "artists", "festival",
              "event_date", "event_time", "venue", "city", "state", "url", "new"]
    with open(DATA / "drops.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows({k: safe(v) for k, v in {**r, "artists": ", ".join(r["artists"])}.items()} for r in rows)
    write_report(artists, rows, notes)
    write_posts(artists, rows)
    print(f"{len(rows)} shows, {sum(r['status'] != 'on sale' for r in rows)} upcoming ticket drops")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
