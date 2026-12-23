#!/usr/bin/env python
"""
Capture the live UI as self-contained HTML files.

Each snapshot has the stylesheet inlined and no external requests, so it opens
offline by double-clicking and can be uploaded to a design tool that reads
markup rather than pixels — which is more useful than a screenshot, since the
receiving tool can see the actual structure, class names and copy.

    rounds/.venv/bin/python rounds/design/snapshot.py

The app must be running (rounds/start.sh). Forms are neutralised so nothing in
a snapshot can post back to a live server.
"""

from __future__ import annotations

import http.cookiejar
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8000"
HERE = Path(__file__).resolve().parent
OUT = HERE / "snapshots"

PAGES = [
    # (filename,           account,               path,                              note)
    ("01-login",           None,                  "/login",
     "Sign-in, with the dev-mode account picker"),
    ("02-batches-home",    "instructor@rounds.local", "/admin",
     "Instructor landing — all cohorts"),
    ("03-batch-dashboard", "instructor@rounds.local", "/admin/batch/batch-1-spring-2026",
     "THE MAIN SCREEN — six charts, leaderboard, results heatmap"),
    ("04-trainee-detail",  "instructor@rounds.local", "/admin/trainee/3",
     "One trainee's full history across every cohort"),
    ("05-content",         "instructor@rounds.local", "/admin/content",
     "Topics and challenges"),
    ("06-trainee-home",    "ayesha@example.com",  "/dashboard",
     "Trainee landing — progress and where to focus"),
    ("07-challenge",       "ayesha@example.com",  "/challenge/10-class-average-reading-real-input",
     "Problem statement + code editor"),
    ("08-submission",      "ayesha@example.com",  "/submission/1",
     "Result, per-test diff, authorship signals, discussion"),
    ("09-my-progress",     "ayesha@example.com",  "/my-progress",
     "Trainee's own record across cohorts"),
]


def session(email: str | None):
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    if email:
        op.open(BASE + "/login",
                urllib.parse.urlencode({"email": email, "password": "x"}).encode())
    return op


def inline(html: str, css: str, js: str) -> str:
    """Replace external asset links with their contents."""
    html = html.replace(
        '<link rel="stylesheet" href="/static/style.css">',
        f"<style>\n{css}\n</style>",
    )
    html = html.replace(
        '<script src="/static/editor.js"></script>',
        f"<script>\n{js}\n</script>",
    )
    # Neutralise every form so a snapshot can't post to a live server.
    html = re.sub(r'<form([^>]*?)\smethod="post"', r'<form\1 data-was="post"', html)
    html = re.sub(r'action="(/[^"]*)"', r'data-action="\1"', html)
    return html


def main() -> int:
    try:
        urllib.request.urlopen(BASE + "/login", timeout=5)
    except (urllib.error.URLError, OSError):
        print(f"Can't reach {BASE} — start the app first:\n    rounds/start.sh")
        return 1

    css = (HERE.parent / "app" / "static" / "style.css").read_text(encoding="utf-8")
    js = (HERE.parent / "app" / "static" / "editor.js").read_text(encoding="utf-8")

    OUT.mkdir(exist_ok=True)
    index_rows = []

    for name, email, path, note in PAGES:
        op = session(email)
        try:
            html = op.open(BASE + path).read().decode("utf-8")
        except urllib.error.HTTPError as e:
            print(f"  HTTP {e.code}  {path}  — skipped")
            continue

        (OUT / f"{name}.html").write_text(inline(html, css, js), encoding="utf-8")
        who = "signed out" if email is None else email
        print(f"  {name}.html  ({who})")
        index_rows.append(
            f'<li><a href="{name}.html">{name}</a>'
            f'<span>{note}</span><code>{path}</code></li>'
        )

    (OUT / "index.html").write_text(f"""<!doctype html>
<meta charset="utf-8"><title>Rounds — UI snapshots</title>
<style>
 body{{font:15px/1.6 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
   max-width:760px;margin:8vh auto;padding:0 24px;color:#10131a;background:#f4f5f7}}
 h1{{font-size:24px;letter-spacing:-.02em;margin:0 0 6px}}
 p.sub{{color:#4b5563;margin:0 0 26px}}
 ul{{list-style:none;padding:0}}
 li{{background:#fff;border:1px solid #dde1e8;border-radius:10px;
   padding:13px 16px;margin-bottom:9px;display:grid;
   grid-template-columns:1fr auto;gap:2px 14px;align-items:baseline}}
 a{{color:#2a78d6;font-weight:620;text-decoration:none}} a:hover{{text-decoration:underline}}
 span{{grid-column:1;color:#4b5563;font-size:13.5px}}
 code{{grid-column:2;grid-row:1/3;color:#79818f;font-size:12px;align-self:center}}
 @media (prefers-color-scheme:dark){{
   body{{background:#0e1116;color:#eaecef}} p.sub,span{{color:#b3bac5}}
   li{{background:#1b1f26;border-color:#2e3541}} a{{color:#6aa9e9}} code{{color:#8b94a1}}}}
</style>
<h1>Rounds — UI snapshots</h1>
<p class="sub">Current state of every screen. Self-contained: no external
requests, forms disabled. Read alongside <strong>DESIGN.md</strong>.</p>
<ul>{''.join(index_rows)}</ul>
""", encoding="utf-8")

    print(f"\n{len(index_rows)} snapshots in {OUT}")
    print(f"Open: {OUT / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
