"""Build a local CC BY-SA 4.0 reference from public Disco Elysium Wiki pages."""

import html
import json
import re
import sqlite3
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import quote

destination = Path.home() / "Library/Application Support/Disco AI/Disco-Wiki.sqlite"
destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
workspace = tempfile.TemporaryDirectory(dir=destination.parent)
root = Path(workspace.name)
q = dict(
    action="query",
    generator="allpages",
    gapnamespace=0,
    gapfilterredir="nonredirects",
    gaplimit=40,
    prop="revisions",
    rvprop="ids|timestamp|content",
    rvslots="main",
    formatversion=2,
    format="json",
)
for i in range(80):
    p = root / f"{i:02d}.json"
    if not p.exists():
        url = "https://discoelysium.wiki.gg/api.php?" + urllib.parse.urlencode(q)
        for retry in range(4):
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(
                        url,
                        headers={
                            "User-Agent": "DiscoAI-OfflineReference/1.0 (https://github.com/xgyutu/disco-elysium-ai-agent)"
                        },
                    ),
                    timeout=25,
                ) as res:
                    raw = res.read()
                d = json.loads(raw)
                assert d.get("query", {}).get("pages"), str(d)[:200]
                p.write_bytes(raw)
                break
            except Exception as e:
                print(str(e)[:220], flush=True)
                if retry == 3:
                    raise
                time.sleep(3 + retry)
        time.sleep(1)
    d = json.loads(p.read_bytes())
    print(i, len(d["query"]["pages"]), p.stat().st_size, flush=True)
    if "continue" not in d:
        break
    q.update(d["continue"])

db = sqlite3.connect(root / "wiki.sqlite")
db.executescript("""DROP TABLE IF EXISTS pages; DROP TABLE IF EXISTS license;
CREATE TABLE pages(id INTEGER PRIMARY KEY,title TEXT,revision INTEGER,updated TEXT,url TEXT,history TEXT,source TEXT,body TEXT,steps TEXT);
CREATE TABLE license(authors TEXT,license TEXT,changes TEXT);""")
db.execute(
    "insert into license values (?,?,?)",
    (
        "Disco Elysium Wiki contributors, see page-specific history URLs",
        "CC BY-SA 4.0 https://creativecommons.org/licenses/by-sa/4.0/",
        "Original main namespace wikitext in source. Local plain text and task steps derived for search. No media.",
    ),
)


def clean(s):
    s = re.sub(
        r"(?is)<!--.*?-->|<ref\b[^>]*>.*?</ref>|\[\[(?:file|image|category):[^\n]+?\]\]", " ", s
    )
    for _ in range(5):
        s = re.sub(r"\{\{[^{}]*\}\}", " ", s)
    s = re.sub(r"\[\[(?:[^\]|]+\|)?([^\]]+)\]\]", r"\1", s)
    return " ".join(html.unescape(re.sub(r"<[^>]*>|={2,}|\x27{2,}|https?://\S+", " ", s)).split())


for f in sorted(root.glob("*.json")):
    for p in json.loads(f.read_bytes())["query"]["pages"]:
        r = p["revisions"][0]
        t = p["title"]
        raw = r["slots"]["main"]["content"]
        m = re.search(
            r"(?ims)^==\s*(?:Steps to Completion|Walkthrough|Solution)\s*==\s*(.+?)(?=^==[^=]|\Z)",
            raw,
        )
        url = "https://discoelysium.wiki.gg/wiki/" + quote(t.replace(" ", "_"), safe="")
        db.execute(
            "insert into pages values(?,?,?,?,?,?,?,?,?)",
            (
                p["pageid"],
                t,
                r["revid"],
                r["timestamp"],
                url + "?oldid=" + str(r["revid"]),
                url + "?action=history",
                raw,
                clean(raw),
                clean(m[1]) if m else "",
            ),
        )
db.commit()
print(
    db.execute("select count(*),sum(length(steps)>0),sum(length(body)>0) from pages").fetchone(),
    db.execute("pragma integrity_check").fetchone(),
)

if (
    db.execute("pragma integrity_check").fetchone() != ("ok",)
    or db.execute("select count(*) from pages").fetchone()[0] < 1
):
    raise ValueError("incomplete")
db.close()
(root / "wiki.sqlite").replace(destination)
workspace.cleanup()
