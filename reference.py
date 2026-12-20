"""Read-only lookup of local wiki.gg articles. No network or model-generated SQL."""

import re
import sqlite3
from functools import lru_cache
from pathlib import Path

DB = Path.home() / "Library/Application Support/Disco AI/Disco-Wiki.sqlite"
ALIASES = {
    "阅读水印": "Read the watermarks",
    "阳台上吸烟者": "The smoker on the balcony",
    "一天结束后跟金一起总结": "End-of-day debrief with Kim",
    "探索飞旋旅社的秘密通道": "Explore the Whirling's secret passages",
    "打给警局的检疫所": "Call your station's lazareth",
    "把尸体放下来": "Get the body down",
    "追踪警徽": "Track down your badge",
    "追踪你的警枪": "Track down your gun",
    "唱卡拉OK": "Sing karaoke",
    "堵车之谜": "The Jam Mystery",
}


def norm(t):
    return re.sub(r"[^a-z0-9]", "", t.casefold())


@lru_cache(maxsize=2)
def catalog(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
        return {
            norm(title): (ident, title)
            for ident, title in db.execute("SELECT id,title FROM pages")
        }


def available(tasks, path=DB):
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        pages = catalog(path)
        result = {}
        for i, t in enumerate(tasks[:6], 1):
            for title in [t.get("original", ""), ALIASES.get(t["title"], ""), t["title"]]:
                if norm(title) and norm(title) in pages:
                    result[i] = pages[norm(title)]
                    break
        return result
    except (sqlite3.Error, OSError):
        return {}


def lookup(selection, allowed, path=DB):
    if type(selection) is not int or selection not in allowed:
        raise ValueError("无效资料编号")
    ident, title = allowed[selection]
    try:
        with sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
            row = db.execute(
                "SELECT steps,body FROM pages WHERE id=? AND title=?", (ident, title)
            ).fetchone()
            if row:
                return {"task": selection, "article": title, "notes": (row[0] or row[1])[:620]}
    except (sqlite3.Error, OSError):
        pass
    return {"task": selection, "notes": "资料不可用"}
