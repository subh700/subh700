#!/usr/bin/env python3
"""Generate the profile README cards from live GitHub data.

Runs in GitHub Actions with the built-in GITHUB_TOKEN (public data only),
so the profile never depends on a third-party stats service.

    python scripts/profile.py                 # fetch live data
    python scripts/profile.py --fixture f.json  # render from saved data

Writes assets/<card>-dark.svg and assets/<card>-light.svg, and refreshes
the "latest pushes" block in README.md between the RECENT markers.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
README = ROOT / "README.md"
CONFIG = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))
IST = timezone(timedelta(hours=5, minutes=30))

SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,monospace"

THEMES = {
    "dark": {
        "mode": "dark", "bg": "#0b1120", "bg2": "#101a30", "panel": "#0f172a", "border": "#1e2a44",
        "grid": "#15203a", "text": "#e6edf3", "muted": "#8b9bb4",
        "accent": "#2dd4bf", "accent2": "#f59e0b", "accent3": "#a78bfa",
        "down": "#f43f5e",
        "heat": ["#141d33", "#0f3f3f", "#0f766e", "#14b8a6", "#5eead4"],
    },
    "light": {
        "mode": "light", "bg": "#ffffff", "bg2": "#f3f7f9", "panel": "#f6f8fa", "border": "#d0d7de",
        "grid": "#eaeef2", "text": "#1f2328", "muted": "#57606a",
        "accent": "#0f766e", "accent2": "#b45309", "accent3": "#6d28d9",
        "down": "#e11d48",
        "heat": ["#ebedf0", "#a7f3d0", "#34d399", "#0d9488", "#115e59"],
    },
}
LEVELS = {"NONE": 0, "FIRST_QUARTILE": 1, "SECOND_QUARTILE": 2,
          "THIRD_QUARTILE": 3, "FOURTH_QUARTILE": 4}


# --------------------------------------------------------------------------
# data
# --------------------------------------------------------------------------
QUERY = """
query($login: String!, $after: String) {
  user(login: $login) {
    name login
    followers { totalCount }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalPullRequestReviewContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount contributionLevel } }
      }
    }
    repositories(first: 100, after: $after, ownerAffiliations: OWNER,
                 privacy: PUBLIC, orderBy: {field: PUSHED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name description url isFork isArchived stargazerCount forkCount pushedAt
        primaryLanguage { name color }
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name color } }
        }
      }
    }
  }
}
"""


def graphql(token: str, variables: dict) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": QUERY, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "User-Agent": "profile-cards"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.load(resp)
    if body.get("errors"):
        raise RuntimeError(body["errors"])
    return body["data"]["user"]


def fetch(login: str, token: str) -> dict:
    """Fetch and normalise everything the cards need."""
    repos, after, user = [], None, None
    while True:
        user = graphql(token, {"login": login, "after": after})
        page = user["repositories"]
        repos.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    cc = user["contributionsCollection"]
    days = [
        {"date": d["date"], "count": d["contributionCount"],
         "level": LEVELS.get(d["contributionLevel"], 0)}
        for w in cc["contributionCalendar"]["weeks"] for d in w["contributionDays"]
    ]
    return {
        "name": user["name"] or login,
        "login": user["login"],
        "followers": user["followers"]["totalCount"],
        "totals": {
            "contributions": cc["contributionCalendar"]["totalContributions"],
            "commits": cc["totalCommitContributions"],
            "prs": cc["totalPullRequestContributions"],
            "reviews": cc["totalPullRequestReviewContributions"],
            "issues": cc["totalIssueContributions"],
        },
        "days": days,
        "repos": [
            {
                "name": r["name"], "description": r["description"] or "",
                "url": r["url"], "fork": r["isFork"], "archived": r["isArchived"],
                "stars": r["stargazerCount"], "forks": r["forkCount"],
                "pushed": r["pushedAt"],
                "lang": (r["primaryLanguage"] or {}).get("name"),
                "lang_color": (r["primaryLanguage"] or {}).get("color"),
                "languages": [[e["node"]["name"], e["node"]["color"], e["size"]]
                              for e in r["languages"]["edges"]],
            }
            for r in repos
        ],
    }


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def x(s) -> str:
    return escape(str(s), quote=True)


def fmt(n: int) -> str:
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def ago(iso: str, now: datetime) -> str:
    """Day-level relative time: cards refresh twice a day, so minutes would go stale."""
    then = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IST).date()
    days = (now.astimezone(IST).date() - then).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 30:
        return f"{days}d ago"
    if days < 365:
        return f"{days // 30}mo ago"
    return f"{days // 365}y ago"


def wrap(text: str, size: float, width: float, lines: int) -> list[str]:
    """Greedy word wrap using an average glyph width estimate."""
    per_line = max(10, int(width / (size * 0.54)))
    words, out, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + (1 if cur else 0) <= per_line:
            cur = f"{cur} {w}".strip()
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: per_line - 1].rstrip(" ,.;:") + "…"
    return out


def readable(color: str | None, mode: str) -> str:
    """Lift language colours that vanish on the dark card (e.g. PowerShell navy)."""
    color = color or "#8b949e"
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
    if mode == "dark" and lum < 0.22:
        k = 0.45
        r, g, b = (round(v + (255 - v) * k) for v in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def streaks(days: list[dict], today: date) -> tuple[int, int]:
    counts = {d["date"]: d["count"] for d in days}
    longest = run = 0
    for d in sorted(counts):
        run = run + 1 if counts[d] else 0
        longest = max(longest, run)
    cur, day = 0, today
    if not counts.get(day.isoformat()):
        day -= timedelta(days=1)  # today not finished yet: start from yesterday
    while counts.get(day.isoformat()):
        cur += 1
        day -= timedelta(days=1)
    return cur, longest


def frame(w: int, h: int, t: dict, body: str, title: str = "", sub: str = "",
          uid: str = "c") -> str:
    head = ""
    if title:
        head = (f'<text x="28" y="40" font-family="{SANS}" font-size="17" '
                f'font-weight="700" fill="{t["text"]}">{x(title)}</text>')
        if sub:
            head += (f'<text x="{w - 28}" y="40" text-anchor="end" font-family="{MONO}" '
                     f'font-size="11.5" fill="{t["muted"]}">{x(sub)}</text>')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{x(title or CONFIG["name"])}">
<defs>
  <linearGradient id="{uid}-bg" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0" stop-color="{t["bg"]}"/><stop offset="1" stop-color="{t["bg2"]}"/>
  </linearGradient>
  <linearGradient id="{uid}-edge" x1="0" y1="0" x2="1" y2="0">
    <stop offset="0" stop-color="{t["accent"]}" stop-opacity=".55"/>
    <stop offset=".5" stop-color="{t["border"]}" stop-opacity="1"/>
    <stop offset="1" stop-color="{t["accent3"]}" stop-opacity=".55"/>
  </linearGradient>
  <linearGradient id="{uid}-ink" x1="0" y1="0" x2="1" y2="0">
    <stop offset="0" stop-color="{t["accent"]}"/><stop offset="1" stop-color="{t["accent3"]}"/>
  </linearGradient>
</defs>
<rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="16" fill="url(#{uid}-bg)" stroke="url(#{uid}-edge)" stroke-width="1.5"/>
{head}
{body}
</svg>
'''


# --------------------------------------------------------------------------
# cards
# --------------------------------------------------------------------------
def card_header(t: dict, summary: list[tuple[str, str]]) -> str:
    w, h = 1200, 300
    rng = random.Random(700)  # deterministic candles
    # background grid
    grid = "".join(f'<line x1="{gx}" y1="0" x2="{gx}" y2="{h}"/>' for gx in range(0, w, 40))
    grid += "".join(f'<line x1="0" y1="{gy}" x2="{w}" y2="{gy}"/>' for gy in range(0, h, 40))
    # candlestick tape on the right
    candles, closes, price = [], [], 150.0
    x0, n, cw = 700, 30, 15
    for i in range(n):
        o = price
        c = o + rng.gauss(0.9, 6.5)
        hi, lo = max(o, c) + abs(rng.gauss(0, 3.5)), min(o, c) - abs(rng.gauss(0, 3.5))
        price = c
        closes.append(c)
        candles.append((i, o, c, hi, lo))
    lo_all = min(c[4] for c in candles)
    hi_all = max(c[3] for c in candles)

    def py(v):  # price -> y within 56..186 (clear of the tagline)
        return 186 - (v - lo_all) / (hi_all - lo_all) * 130

    cs = []
    for i, o, c, hi, lo in candles:
        cx = x0 + i * cw
        col = t["accent"] if c >= o else t["down"]
        top, bot = py(max(o, c)), py(min(o, c))
        cs.append(
            f'<g class="cd" style="animation-delay:{i * 0.06:.2f}s">'
            f'<line x1="{cx + 4}" y1="{py(hi):.1f}" x2="{cx + 4}" y2="{py(lo):.1f}" stroke="{col}" stroke-width="1.2"/>'
            f'<rect x="{cx}" y="{top:.1f}" width="8" height="{max(bot - top, 1.5):.1f}" rx="1.5" fill="{col}"/></g>'
        )
    line = " ".join(f"{x0 + i * cw + 4},{py(v):.1f}" for i, v in enumerate(closes))
    ln = sum(math.dist((x0 + i * cw, py(a)), (x0 + (i + 1) * cw, py(b)))
             for i, (a, b) in enumerate(zip(closes, closes[1:])))

    # rotating, typed role lines
    roles = CONFIG["roles"]
    k, slot = len(roles), 4.0
    cycle = k * slot
    role_svg = []
    for i, role in enumerate(roles):
        rw = len(role) * 13.2 + 6
        a = max(i / k, 0.0005)
        b, c, d = a + 0.32 / k, a + 0.86 / k, a + 0.96 / k
        kt = f"0;{a:.4f};{b:.4f};{c:.4f};{d:.4f};1"
        vals = f"0;0;{rw:.0f};{rw:.0f};0;0"
        role_svg.append(f'''
  <clipPath id="r{i}"><rect x="60" y="186" height="34" width="{rw if i == 0 else 0:.0f}">
    <animate attributeName="width" values="{vals}" keyTimes="{kt}" dur="{cycle}s" repeatCount="indefinite"/></rect></clipPath>
  <text clip-path="url(#r{i})" x="60" y="212" font-family="{MONO}" font-size="22" fill="{t["accent2"]}">{x(role)}</text>
  <rect y="190" width="11" height="26" fill="{t["accent2"]}" opacity="0">
    <animate attributeName="x" values="60;60;{60 + rw:.0f};{60 + rw:.0f};60;60" keyTimes="{kt}" dur="{cycle}s" repeatCount="indefinite"/>
    <animate attributeName="opacity" values="0;1;1;1;1;0" keyTimes="0;{a:.4f};{b:.4f};{c:.4f};{d:.4f};{min(d + 0.001, 1):.4f}" dur="{cycle}s" repeatCount="indefinite"/>
  </rect>''')

    strip = "  ·  ".join(
        f'<tspan fill="{t["accent"]}" font-weight="700">{x(v)}</tspan> {x(k)}' for v, k in summary)
    body = f'''
<style>
  .cd {{ opacity: .38; animation: rise .5s ease-out both, breathe 6s ease-in-out 2.5s infinite; }}
  @keyframes rise {{ from {{ opacity: 0; transform: translateY(8px); }} to {{ opacity: .38; transform: none; }} }}
  @keyframes breathe {{ 0%,100% {{ opacity: .38; }} 50% {{ opacity: .22; }} }}
  .trace {{ stroke-dasharray: {ln:.0f}; stroke-dashoffset: 0; animation: draw 2.6s ease-out .3s both; }}
  @keyframes draw {{ from {{ stroke-dashoffset: {ln:.0f}; }} to {{ stroke-dashoffset: 0; }} }}
  .dot {{ animation: pulse 2s ease-in-out infinite; transform-origin: center; transform-box: fill-box; }}
  @keyframes pulse {{ 0%,100% {{ opacity: 1; }} 50% {{ opacity: .35; }} }}
  @media (prefers-reduced-motion: reduce) {{ .cd, .trace, .dot {{ animation: none; opacity: .38; stroke-dashoffset: 0; }} }}
</style>
<defs>
  <radialGradient id="glow" cx=".18" cy=".1" r=".7">
    <stop offset="0" stop-color="{t["accent"]}" stop-opacity=".16"/><stop offset="1" stop-color="{t["accent"]}" stop-opacity="0"/>
  </radialGradient>
  <linearGradient id="fade" x1="0" x2="1">
    <stop offset=".52" stop-color="{t["bg"]}" stop-opacity="1"/><stop offset=".66" stop-color="{t["bg"]}" stop-opacity="0"/>
  </linearGradient>
  <clipPath id="clip"><rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="16"/></clipPath>
</defs>
<g clip-path="url(#clip)">
  <g stroke="{t["grid"]}" stroke-width="1">{grid}</g>
  <rect width="{w}" height="{h}" fill="url(#glow)"/>
  {"".join(cs)}
  <polyline class="trace" points="{line}" fill="none" stroke="{t["accent2"]}" stroke-width="1.6" stroke-opacity=".7"/>
  <rect width="{w}" height="{h}" fill="url(#fade)"/>
</g>
<text x="60" y="84" font-family="{MONO}" font-size="16" fill="{t["muted"]}">{x(CONFIG["prompt"])}</text>
<text x="60" y="158" font-family="{SANS}" font-size="62" font-weight="800" letter-spacing="-1.5" fill="url(#hd-ink)">{x(CONFIG["name"])}</text>
{"".join(role_svg)}
<text x="60" y="258" font-family="{SANS}" font-size="16.5" fill="{t["muted"]}">{x(CONFIG["tagline"])}</text>
<g transform="translate({w - 34} 222)"><text text-anchor="end" font-family="{MONO}" font-size="13.5" fill="{t["muted"]}">{strip}</text></g>
<g transform="translate(1012 34)">
  <rect width="160" height="30" rx="15" fill="{t["panel"]}" stroke="{t["border"]}"/>
  <circle class="dot" cx="20" cy="15" r="5" fill="{t["accent"]}"/>
  <text x="34" y="20" font-family="{MONO}" font-size="12.5" fill="{t["text"]}">IN · UTC+05:30</text>
</g>'''
    return frame(w, h, t, body, uid="hd")


def card_stats(t: dict, data: dict, now: datetime) -> str:
    w, h = 600, 272
    own = [r for r in data["repos"] if not r["fork"]]
    tt = data["totals"]
    metrics = [
        ("Contributions", tt["contributions"], "last 12 months", "M2 13h3l2-6 3 10 2-4h4"),
        ("Commits", tt["commits"], "last 12 months", "M2 8h4m4 0h4M8 8m-3 0a3 3 0 1 0 6 0a3 3 0 1 0-6 0"),
        ("Pull requests", tt["prs"] + tt["reviews"], "opened + reviewed", "M4 3v10M4 3a1.5 1.5 0 1 1 0 .01M12 13V6a2 2 0 0 0-2-2H8m4 9a1.5 1.5 0 1 1 0 .01"),
        ("Repositories", len(own), "original, public", "M3 2h8l2 2v10H3zM6 2v5l1.5-1 1.5 1V2"),
        ("Stars earned", sum(r["stars"] for r in own), "across own repos", "M8 1.5l2 4.2 4.6.6-3.4 3.2.9 4.5L8 11.8 3.9 14l.9-4.5L1.4 6.3 6 5.7z"),
        ("Followers", data["followers"], "on GitHub", "M6 7a2.5 2.5 0 1 0 0-.01M1.5 14c.5-3 2.4-4.5 4.5-4.5s4 1.5 4.5 4.5M11 4.5a2 2 0 1 1 1 3.7M12.5 9.6c1.3.5 2.1 1.9 2.3 4.4"),
    ]
    cells = []
    for i, (label, val, sub, icon) in enumerate(metrics):
        cx, cy = 28 + (i % 3) * 186, 68 + (i // 3) * 74
        cells.append(f'''
<g transform="translate({cx} {cy})">
  <rect width="34" height="34" rx="9" fill="{t["panel"]}" stroke="{t["border"]}"/>
  <path transform="translate(9 9)" d="{icon}" fill="none" stroke="{t["accent"] if i % 2 == 0 else t["accent3"]}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
  <text x="46" y="16" font-family="{SANS}" font-size="24" font-weight="700" fill="{t["text"]}">{fmt(val)}</text>
  <text x="46" y="33" font-family="{SANS}" font-size="12" fill="{t["muted"]}">{x(label)}</text>
  <text x="46" y="48" font-family="{SANS}" font-size="10.5" fill="{t["muted"]}" opacity=".75">{x(sub)}</text>
</g>''')
    # weekly sparkline
    weeks = [sum(d["count"] for d in data["days"][i:i + 7]) for i in range(0, len(data["days"]), 7)]
    top = max(weeks) or 1
    sx0, sx1, sy0, sy1 = 28, w - 28, 250, 222
    step = (sx1 - sx0) / max(len(weeks) - 1, 1)
    pts = [(sx0 + i * step, sy0 - (v / top) * (sy0 - sy1)) for i, v in enumerate(weeks)]
    path = "M" + " L".join(f"{px:.1f},{py:.1f}" for px, py in pts)
    area = path + f" L{sx1},{sy0} L{sx0},{sy0} Z"
    body = f'''
<defs><linearGradient id="st-area" x1="0" y1="0" x2="0" y2="1">
  <stop offset="0" stop-color="{t["accent"]}" stop-opacity=".35"/><stop offset="1" stop-color="{t["accent"]}" stop-opacity="0"/>
</linearGradient></defs>
{"".join(cells)}
<line x1="28" y1="{sy0}" x2="{w - 28}" y2="{sy0}" stroke="{t["border"]}"/>
<path d="{area}" fill="url(#st-area)"/>
<path d="{path}" fill="none" stroke="{t["accent"]}" stroke-width="1.6" stroke-linejoin="round"/>
<text x="28" y="{sy1 - 6}" font-family="{MONO}" font-size="10" fill="{t["muted"]}">weekly contributions · 52 wk</text>'''
    return frame(w, h, t, body, "GitHub at a glance", now.strftime("updated %d %b %Y"), uid="st")


def card_languages(t: dict, data: dict) -> str:
    """Rank languages by repos (primary language) or by bytes.

    "repos" is the default: notebooks store cell outputs, so byte counts
    make Jupyter swamp everything else.
    """
    w, h = 600, 272
    skip = set(CONFIG.get("exclude_languages", []))
    metric = CONFIG.get("language_metric", "repos")
    totals: dict[str, list] = {}
    own = [r for r in data["repos"] if not r["fork"]]
    for r in own:
        if metric == "bytes":
            pairs = [(n, c, sz) for n, c, sz in r["languages"]]
        else:
            pairs = [(r["lang"], r["lang_color"], 1)] if r["lang"] else []
        for name, color, size in pairs:
            if name in skip:
                continue
            totals.setdefault(name, [readable(color, t["mode"]), 0])[1] += size
    ranked = sorted(totals.items(), key=lambda kv: (-kv[1][1], kv[0]))
    total = sum(v[1] for _, v in ranked) or 1
    top = ranked[:8]
    other = total - sum(v[1] for _, v in top)
    if other > 0 and len(ranked) > 8:
        top.append(("Other", ["#6e7681", other]))
    bar, bx, bw = [], 28.0, w - 56
    for name, (color, size) in top:
        seg = bw * size / total
        bar.append(f'<rect x="{bx:.2f}" y="68" width="{max(seg, 0.5):.2f}" height="14" fill="{color}"/>')
        bx += seg
    legend = []
    for i, (name, (color, size)) in enumerate(top[:10]):
        col, row = i % 2, i // 2
        lx, ly = 28 + col * 280, 116 + row * 27
        pct = 100 * size / total
        legend.append(
            f'<circle cx="{lx + 6}" cy="{ly - 4}" r="5.5" fill="{color}"/>'
            f'<text x="{lx + 20}" y="{ly}" font-family="{SANS}" font-size="13.5" fill="{t["text"]}">{x(name)}</text>'
            f'<text x="{lx + 252}" y="{ly}" text-anchor="end" font-family="{MONO}" font-size="12.5" fill="{t["muted"]}">'
            f'{(f"{size} repo{"s" if size != 1 else ""} · ") if metric != "bytes" else ""}{pct:.0f}%</text>'
        )
    body = f'''
<clipPath id="lg-bar"><rect x="28" y="68" width="{bw}" height="14" rx="7"/></clipPath>
<g clip-path="url(#lg-bar)">{"".join(bar)}</g>
{"".join(legend)}'''
    sub = f"by code size · {len(own)} repos" if metric == "bytes" else f"main language · {len(own)} repos"
    return frame(w, h, t, body, "Languages", sub, uid="lg")


def card_activity(t: dict, data: dict, today: date) -> str:
    w, h = 1200, 250
    days = data["days"]
    cell, gap, x0, y0 = 13, 3, 28, 82
    first = date.fromisoformat(days[0]["date"])
    offset = (first.weekday() + 1) % 7  # GitHub weeks start on Sunday
    rects, months, seen = [], [], set()
    for idx, d in enumerate(days):
        pos = idx + offset
        col, row = pos // 7, pos % 7
        dt = date.fromisoformat(d["date"])
        if dt.day <= 7 and row == 0 or (idx == 0):
            key = (dt.year, dt.month)
            if key not in seen and col < 52:
                seen.add(key)
                months.append(f'<text x="{x0 + col * (cell + gap)}" y="{y0 - 10}" font-family="{SANS}" font-size="11" fill="{t["muted"]}">{dt.strftime("%b")}</text>')
        rects.append(
            f'<rect class="hc" style="animation-delay:{col * 0.018:.3f}s" x="{x0 + col * (cell + gap)}" y="{y0 + row * (cell + gap)}" '
            f'width="{cell}" height="{cell}" rx="3" fill="{t["heat"][d["level"]]}"><title>{d["count"]} on {d["date"]}</title></rect>'
        )
    cur, longest = streaks(days, today)
    best = max(days, key=lambda d: d["count"])
    active = sum(1 for d in days if d["count"])
    side = [
        ("Total", fmt(data["totals"]["contributions"]), "contributions"),
        ("Current streak", str(cur), "days" if cur != 1 else "day"),
        ("Longest streak", str(longest), "days" if longest != 1 else "day"),
        ("Active days", str(active), f"best: {best['count']} on {date.fromisoformat(best['date']).strftime('%d %b')}"),
    ]
    sx = x0 + 54 * (cell + gap) + 16
    side_svg = []
    for i, (label, val, sub) in enumerate(side):
        sy = 70 + (i // 2) * 74
        lx = sx + (i % 2) * 150
        side_svg.append(
            f'<text x="{lx}" y="{sy}" font-family="{SANS}" font-size="11.5" fill="{t["muted"]}">{x(label)}</text>'
            f'<text x="{lx}" y="{sy + 30}" font-family="{SANS}" font-size="26" font-weight="700" fill="{t["accent"] if i == 1 else t["text"]}">{x(val)}</text>'
            f'<text x="{lx}" y="{sy + 48}" font-family="{SANS}" font-size="11" fill="{t["muted"]}">{x(sub)}</text>'
        )
    legend_y = y0 + 7 * (cell + gap) + 18
    legend = (f'<text x="{x0}" y="{legend_y}" font-family="{SANS}" font-size="11" fill="{t["muted"]}">Less</text>'
              + "".join(f'<rect x="{x0 + 32 + i * 16}" y="{legend_y - 10}" width="12" height="12" rx="3" fill="{c}"/>'
                        for i, c in enumerate(t["heat"]))
              + f'<text x="{x0 + 32 + 5 * 16 + 4}" y="{legend_y}" font-family="{SANS}" font-size="11" fill="{t["muted"]}">More</text>')
    body = f'''
<style>
  .hc {{ animation: pop .35s ease-out both; }}
  @keyframes pop {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
  @media (prefers-reduced-motion: reduce) {{ .hc {{ animation: none; opacity: 1; }} }}
</style>
{"".join(months)}
{"".join(rects)}
{legend}
<line x1="{sx - 16}" y1="62" x2="{sx - 16}" y2="{h - 28}" stroke="{t["border"]}"/>
{"".join(side_svg)}'''
    return frame(w, h, t, body, "Contribution activity", "last 12 months", uid="ac")


def card_project(t: dict, feat: dict, repo: dict | None, now: datetime, uid: str) -> str:
    w, h = 590, 176
    title = feat.get("title") or feat["repo"]
    blurb = feat.get("blurb") or (repo or {}).get("description") or ""
    lines = wrap(blurb, 13.5, w - 56, 2)
    tag = feat.get("tag", "")
    tag_w = len(tag) * 7.2 + 22
    foot = []
    fx = 28
    if repo and repo.get("lang"):
        foot.append(f'<circle cx="{fx + 6}" cy="151" r="5.5" fill="{readable(repo["lang_color"], t["mode"])}"/>'
                    f'<text x="{fx + 18}" y="155" font-family="{SANS}" font-size="12.5" fill="{t["muted"]}">{x(repo["lang"])}</text>')
        fx += 18 + len(repo["lang"]) * 7.2 + 20
    if repo:
        foot.append(f'<text x="{fx}" y="155" font-family="{SANS}" font-size="12.5" fill="{t["muted"]}">★ {repo["stars"]}</text>')
        fx += 46
        foot.append(f'<text x="{fx}" y="155" font-family="{SANS}" font-size="12.5" fill="{t["muted"]}">⑂ {repo["forks"]}</text>')
        foot.append(f'<text x="{w - 28}" y="155" text-anchor="end" font-family="{MONO}" font-size="11.5" fill="{t["muted"]}">updated {ago(repo["pushed"], now)}</text>')
    body = f'''
<clipPath id="{uid}-shape"><rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="16"/></clipPath>
<rect x="1" y="1" width="5" height="{h - 2}" fill="url(#{uid}-ink)" clip-path="url(#{uid}-shape)"/>
<text x="28" y="42" font-family="{SANS}" font-size="18" font-weight="700" fill="{t["text"]}">{x(title)}</text>
<text x="28" y="62" font-family="{MONO}" font-size="11.5" fill="{t["muted"]}">{x(CONFIG["login"])}/{x(feat["repo"])}</text>
<g transform="translate({w - 28 - tag_w} 24)">
  <rect width="{tag_w:.0f}" height="24" rx="12" fill="{t["panel"]}" stroke="{t["accent"]}" stroke-opacity=".5"/>
  <text x="{tag_w / 2:.0f}" y="16.5" text-anchor="middle" font-family="{SANS}" font-size="12" font-weight="600" fill="{t["accent"]}">{x(tag)}</text>
</g>
{"".join(f'<text x="28" y="{90 + i * 20}" font-family="{SANS}" font-size="13.5" fill="{t["text"]}" opacity=".88">{x(l)}</text>' for i, l in enumerate(lines))}
<line x1="28" y1="128" x2="{w - 28}" y2="128" stroke="{t["border"]}"/>
{"".join(foot)}'''
    return frame(w, h, t, body, uid=uid)


# --------------------------------------------------------------------------
# research: ORCID discovery + Crossref metadata + citations
# --------------------------------------------------------------------------
RESEARCH = json.loads((ROOT / "research.json").read_text(encoding="utf-8"))
RESEARCH_CACHE = ROOT / "data" / "research.json"
UA = {"User-Agent": "subh700-profile-cards (+https://github.com/subh700/subh700)"}
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def get_json(url: str, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def clean_title(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")  # Crossref titles can carry MathML
    return re.sub(r"\s+", " ", s).strip().rstrip(".")


def fetch_research(cache: dict) -> dict:
    """Merge ORCID works with research.json, enrich from Crossref/OpenAlex.

    Every network step falls back to the cached copy, so a flaky API
    never blanks the research section.
    """
    cached = {p["doi"].lower(): p for p in cache.get("papers", []) if p.get("doi")}
    exclude = {d.lower() for d in RESEARCH.get("exclude", [])}
    papers: dict[str, dict] = {}

    try:
        works = get_json(f"https://pub.orcid.org/v3.0/{RESEARCH['orcid']}/works",
                         {"Accept": "application/json"})
        for g in works.get("group", []):
            s = g["work-summary"][0]
            ids = s.get("external-ids", {}) or {}
            doi = next((e["external-id-value"] for e in ids.get("external-id", [])
                        if e["external-id-type"] == "doi"), None)
            if not doi:
                continue
            papers[doi.lower()] = {
                "doi": doi,
                "title": clean_title((s.get("title") or {}).get("title", {}).get("value", "")),
                "venue": (s.get("journal-title") or {}).get("value", ""),
                "year": int(((s.get("publication-date") or {}).get("year") or {}).get("value") or 0),
                "type": s.get("type", "journal-article"),
            }
    except Exception as e:  # noqa: BLE001
        print(f"warn: ORCID unavailable ({e}); using cache", file=sys.stderr)
        papers.update({k: dict(v) for k, v in cached.items()})

    for extra in RESEARCH.get("papers", []):
        key = (extra.get("doi") or extra.get("title", "")).lower()
        papers.setdefault(key, {}).update({k: v for k, v in extra.items()})

    out = []
    for key, p in papers.items():
        if key in exclude:
            continue
        old = cached.get(key, {})
        merged = {**old, **{k: v for k, v in p.items() if v}}
        if p.get("doi"):
            try:
                m = get_json(f"https://api.crossref.org/works/{p['doi']}")["message"]
                issued = (m.get("issued", {}).get("date-parts") or [[0]])[0]
                merged.update({
                    "title": clean_title((m.get("title") or [merged.get("title", "")])[0]),
                    "authors": [[a.get("given", ""), a.get("family", "")] for a in m.get("author", [])],
                    "venue": (m.get("container-title") or [merged.get("venue", "")])[0],
                    "publisher": (m.get("publisher") or "").split(" ")[0],
                    "volume": m.get("volume", ""),
                    "number": m.get("article-number") or m.get("page", ""),
                    "year": issued[0] or merged.get("year"),
                    "month": issued[1] if len(issued) > 1 else None,
                })
            except Exception as e:  # noqa: BLE001
                print(f"warn: Crossref {p['doi']}: {e}", file=sys.stderr)
            try:
                w = get_json(f"https://api.openalex.org/works/doi:{p['doi']}")
                merged["citations"] = w.get("cited_by_count", 0)
                merged["cites_by_year"] = {str(c["year"]): c["cited_by_count"]
                                           for c in w.get("counts_by_year", [])}
            except Exception as e:  # noqa: BLE001
                print(f"warn: OpenAlex {p['doi']}: {e}", file=sys.stderr)
        for k, v in p.items():  # research.json fields always win
            if k in ("short", "issue", "tags", "links"):
                merged[k] = v
        out.append(merged)
    out.sort(key=lambda p: (p.get("year") or 0, p.get("month") or 0), reverse=True)
    return {"updated": datetime.now(IST).date().isoformat(), "papers": out}


def research_numbers(res: dict) -> dict:
    """Headline metrics: Google Scholar snapshot first, OpenAlex for the rest."""
    snap = RESEARCH.get("scholar_snapshot") or {}
    snap_papers = {k.lower(): v for k, v in snap.get("papers", {}).items()}
    counts, live = [], False
    for p in res["papers"]:
        key = (p.get("doi") or "").lower()
        if key in snap_papers:
            p["cites_shown"] = snap_papers[key]
            p["cites_src"] = "scholar"
        else:
            p["cites_shown"] = p.get("citations", 0)
            p["cites_src"] = "openalex"
            live = True
        counts.append(p["cites_shown"])
    counts.sort(reverse=True)
    h = sum(1 for i, c in enumerate(counts, 1) if c >= i)
    per_year = {int(k): v for k, v in (snap.get("per_year") or {}).items()}
    for p in res["papers"]:
        if p["cites_src"] == "openalex":
            for y, c in (p.get("cites_by_year") or {}).items():
                per_year[int(y)] = per_year.get(int(y), 0) + c
    if snap and not live:
        source = f"Google Scholar · as of {datetime.fromisoformat(snap['date']).strftime('%d %b %Y')}"
    elif snap:
        source = "Google Scholar + OpenAlex"
    else:
        source = "OpenAlex · live"
    return {
        "papers": len(res["papers"]),
        "citations": sum(counts),
        "h_index": h,
        "i10_index": sum(1 for c in counts if c >= 10),
        "first_author": sum(1 for p in res["papers"] if is_me(p.get("authors", [[]])[0])),
        "per_year": dict(sorted(per_year.items())),
        "source": source,
    }


def is_me(author) -> bool:
    if not author:
        return False
    name = " ".join(a for a in author if a).lower()
    return any(m.lower() == name for m in RESEARCH.get("me", []))


def card_research(t: dict, nums: dict) -> str:
    w, h = 1200, 262
    metrics = [("Papers", nums["papers"]), ("Citations", nums["citations"]),
               ("h-index", nums["h_index"]), ("i10-index", nums["i10_index"])]
    cells = "".join(
        f'<g transform="translate({28 + i * 132} 64)">'
        f'<text y="34" font-family="{SANS}" font-size="38" font-weight="800" fill="{t["accent"] if i == 1 else t["text"]}">{fmt(v)}</text>'
        f'<text y="56" font-family="{SANS}" font-size="12.5" fill="{t["muted"]}">{x(k)}</text></g>'
        for i, (k, v) in enumerate(metrics))
    # interest chips (wrap onto two rows)
    chips, cx, cy = [], 28.0, 160.0
    for tag in RESEARCH.get("interests", []):
        cw = len(tag) * 7.1 + 24
        if cx + cw > 560:
            cx, cy = 28.0, cy + 34
        chips.append(f'<g transform="translate({cx:.0f} {cy:.0f})"><rect width="{cw:.0f}" height="26" rx="13" fill="{t["panel"]}" stroke="{t["border"]}"/>'
                     f'<text x="{cw / 2:.0f}" y="17.5" text-anchor="middle" font-family="{SANS}" font-size="12.5" fill="{t["text"]}">{x(tag)}</text></g>')
        cx += cw + 8
    # citations per year
    py = nums["per_year"]
    years = list(range(min(py), max(py) + 1)) if py else []
    top = max(py.values()) if py else 1
    bx0, bx1, base, hmax = 640, w - 40, 214, 118
    slot = (bx1 - bx0) / max(len(years), 1)
    bw = min(56, slot * 0.56)
    bars = []
    for i, y in enumerate(years):
        v = py.get(y, 0)
        bh = max(v / top * hmax, 2 if v else 0)
        bx = bx0 + i * slot + (slot - bw) / 2
        bars.append(
            f'<rect class="bar" style="animation-delay:{i * 0.12:.2f}s" x="{bx:.1f}" y="{base - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="6" fill="url(#rs-bar)"/>'
            f'<text x="{bx + bw / 2:.1f}" y="{base - bh - 8:.1f}" text-anchor="middle" font-family="{MONO}" font-size="13" font-weight="700" fill="{t["text"]}">{v}</text>'
            f'<text x="{bx + bw / 2:.1f}" y="{base + 20}" text-anchor="middle" font-family="{MONO}" font-size="12" fill="{t["muted"]}">{y}</text>')
    body = f'''
<style>
  .bar {{ transform-box: fill-box; transform-origin: bottom; animation: grow .7s cubic-bezier(.2,.8,.2,1) both; }}
  @keyframes grow {{ from {{ transform: scaleY(0); }} to {{ transform: scaleY(1); }} }}
  @media (prefers-reduced-motion: reduce) {{ .bar {{ animation: none; }} }}
</style>
<defs><linearGradient id="rs-bar" x1="0" y1="1" x2="0" y2="0">
  <stop offset="0" stop-color="{t["accent"]}"/><stop offset="1" stop-color="{t["accent3"]}"/>
</linearGradient></defs>
{cells}
<text x="28" y="148" font-family="{SANS}" font-size="12" fill="{t["muted"]}">{x(RESEARCH.get("title", "Research"))} · interests</text>
{"".join(chips)}
<line x1="600" y1="62" x2="600" y2="{h - 26}" stroke="{t["border"]}"/>
<text x="640" y="76" font-family="{SANS}" font-size="12" fill="{t["muted"]}">Citations per year</text>
<line x1="{bx0}" y1="{base}" x2="{bx1}" y2="{base}" stroke="{t["border"]}"/>
{"".join(bars)}'''
    return frame(w, h, t, body, "Research impact", nums["source"], uid="rs")


def author_tspans(t: dict, authors: list, limit: int = 8) -> str:
    parts = []
    shown = authors[:limit]
    for i, a in enumerate(shown):
        name = " ".join(s for s in a if s)
        sep = ", " if i < len(shown) - 1 else ""
        if is_me(a):
            parts.append(f'<tspan font-weight="700" fill="{t["accent"]}">{x(name)}</tspan>{x(sep)}')
        else:
            parts.append(f"{x(name)}{x(sep)}")
    if len(authors) > limit:
        parts.append(" et al.")
    return "".join(parts)


def card_paper(t: dict, p: dict, uid: str) -> str:
    w, h = 1200, 212
    lines = wrap(p.get("title", ""), 19.5, 880, 2)
    authors = p.get("authors", [])
    venue_bits = [p.get("venue", "")]
    vol = p.get("volume", "")
    if vol:
        venue_bits.append(f"vol. {vol}" + (f" ({p['issue']})" if p.get("issue") else ""))
    if p.get("number"):
        venue_bits.append(str(p["number"]))
    when = (f"{MONTHS[p['month'] - 1]} " if p.get("month") else "") + str(p.get("year", ""))
    venue_bits.append(when)
    if p.get("publisher"):
        venue_bits.append(p["publisher"])
    pills = [("Journal article" if p.get("type") == "journal-article" else (p.get("type") or "Paper").replace("-", " ").title(), t["accent3"])]
    if authors and is_me(authors[0]):
        pills.append(("First author", t["accent2"]))
    pills += [(tag, t["accent"]) for tag in p.get("tags", [])]
    px, pill_svg = 28.0, []
    for label, col in pills:
        pw = len(label) * 6.9 + 22
        pill_svg.append(f'<g transform="translate({px:.0f} 26)"><rect width="{pw:.0f}" height="24" rx="12" fill="{col}" fill-opacity=".12" stroke="{col}" stroke-opacity=".55"/>'
                        f'<text x="{pw / 2:.0f}" y="16.5" text-anchor="middle" font-family="{SANS}" font-size="12" font-weight="600" fill="{col}">{x(label)}</text></g>')
        px += pw + 8
    cites = p.get("cites_shown", p.get("citations", 0))
    by_year = {int(k): v for k, v in (p.get("cites_by_year") or {}).items()}
    spark = ""
    if by_year:
        ys = list(range(min(by_year), max(by_year) + 1))
        top = max(by_year.values()) or 1
        sw = min(22, 150 / len(ys))
        for i, y in enumerate(ys):
            v = by_year.get(y, 0)
            bh = v / top * 34
            spark += (f'<rect x="{1010 + i * (sw + 6):.1f}" y="{168 - bh:.1f}" width="{sw:.1f}" height="{max(bh, 1.5):.1f}" rx="3" fill="{t["accent"]}" opacity=".8"/>'
                      f'<text x="{1010 + i * (sw + 6) + sw / 2:.1f}" y="184" text-anchor="middle" font-family="{MONO}" font-size="9.5" fill="{t["muted"]}">{str(y)[2:]}</text>')
    body = f'''
<clipPath id="{uid}-shape"><rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="16"/></clipPath>
<rect x="1" y="1" width="5" height="{h - 2}" fill="url(#{uid}-ink)" clip-path="url(#{uid}-shape)"/>
{"".join(pill_svg)}
{"".join(f'<text x="28" y="{84 + i * 26}" font-family="{SANS}" font-size="19.5" font-weight="700" fill="{t["text"]}">{x(l)}</text>' for i, l in enumerate(lines))}
<text x="28" y="{84 + len(lines) * 26 + 8}" font-family="{SANS}" font-size="14" fill="{t["text"]}" opacity=".9">{author_tspans(t, authors)}</text>
<text x="28" y="{84 + len(lines) * 26 + 32}" font-family="{SANS}" font-size="13.5" font-style="italic" fill="{t["muted"]}">{x(" · ".join(b for b in venue_bits if b))}</text>
<line x1="980" y1="28" x2="980" y2="{h - 28}" stroke="{t["border"]}"/>
<text x="1010" y="78" font-family="{SANS}" font-size="44" font-weight="800" fill="{t["accent"] if cites else t["text"]}">{cites}</text>
<text x="1010" y="102" font-family="{SANS}" font-size="12.5" fill="{t["muted"]}">citation{"s" if cites != 1 else ""} · {"Scholar" if p.get("cites_src") == "scholar" else "OpenAlex"}</text>
{spark if spark else f'<text x="1010" y="160" font-family="{SANS}" font-size="12" fill="{t["muted"]}">new · {when}</text>'}'''
    return frame(w, h, t, body, uid=uid)


def bibtex(p: dict) -> str:
    authors = p.get("authors", [])
    first = (authors[0][1] if authors else "paper").lower()
    word = re.sub(r"[^a-z]", "", (p.get("title", "x").split() or ["x"])[0].lower())
    key = f"{first}{p.get('year', '')}{word}"
    fields = [
        ("title", "{" + p.get("title", "") + "}"),
        ("author", " and ".join(f"{a[1]}, {a[0]}".strip(", ") for a in authors)),
        ("journal", p.get("venue", "")),
        ("volume", p.get("volume", "")),
        ("number", p.get("issue", "")),
        ("pages", str(p.get("number", ""))),
        ("year", str(p.get("year", ""))),
        ("publisher", p.get("publisher", "")),
        ("doi", p.get("doi", "")),
    ]
    body = ",\n".join(f"  {k:<9} = {{{v}}}" for k, v in fields if v)
    return f"@article{{{key},\n{body}\n}}"


def papers_block(res: dict) -> str:
    out = []
    for i, p in enumerate(res["papers"], 1):
        url = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url", "#")
        alt = escape(p.get("title", ""))
        links = [f'<a href="{url}">DOI</a>']
        for label, href in (p.get("links") or {}).items():
            links.append(f'<a href="{href}">{escape(label.title())}</a>')
        out.append(f'<p align="right"><a href="{url}"><picture><source media="(prefers-color-scheme: dark)" srcset="assets/paper-{i}-dark.svg">'
                   f'<img alt="{alt}" src="assets/paper-{i}-light.svg" width="100%"></picture></a><br>'
                   f'<sub>{" · ".join(links)}</sub></p>')
    bib = "\n\n".join(bibtex(p) for p in res["papers"] if p.get("doi"))
    out.append(f"<details>\n<summary><b>Cite</b>: BibTeX for all papers</summary>\n\n```bibtex\n{bib}\n```\n\n</details>")
    return "\n".join(out)


def card_rhythm(t: dict, data: dict) -> str:
    w, h = 1200, 230
    wd = [0] * 7  # Sun..Sat
    months: dict[tuple, int] = {}
    for d in data["days"]:
        dt = date.fromisoformat(d["date"])
        wd[(dt.weekday() + 1) % 7] += d["count"]
        months[(dt.year, dt.month)] = months.get((dt.year, dt.month), 0) + d["count"]
    mkeys = sorted(months)[-12:]
    names = "Sun Mon Tue Wed Thu Fri Sat".split()
    best = names[wd.index(max(wd))] if any(wd) else "—"
    top_w = max(wd) or 1
    bars = []
    for i, v in enumerate(wd):
        bh = v / top_w * 90
        bx = 40 + i * 74
        bars.append(f'<rect class="rb" style="animation-delay:{i * .07:.2f}s" x="{bx}" y="{186 - bh:.1f}" width="44" height="{max(bh, 2):.1f}" rx="7" fill="{t["accent"] if names[i] == best else t["accent3"]}" opacity="{1 if names[i] == best else .55}"/>'
                    f'<text x="{bx + 22}" y="{180 - bh:.1f}" text-anchor="middle" font-family="{MONO}" font-size="11" fill="{t["muted"]}" dy="-4">{v}</text>'
                    f'<text x="{bx + 22}" y="206" text-anchor="middle" font-family="{SANS}" font-size="12" fill="{t["muted"]}">{names[i]}</text>')
    top_m = max((months[k] for k in mkeys), default=1) or 1
    mbars = []
    for i, k in enumerate(mkeys):
        v = months[k]
        bh = v / top_m * 90
        bx = 640 + i * 44
        mbars.append(f'<rect class="rb" style="animation-delay:{.5 + i * .05:.2f}s" x="{bx}" y="{186 - bh:.1f}" width="28" height="{max(bh, 2):.1f}" rx="5" fill="url(#rh-m)"/>'
                     f'<text x="{bx + 14}" y="206" text-anchor="middle" font-family="{SANS}" font-size="11" fill="{t["muted"]}">{MONTHS[k[1] - 1][0]}</text>')
    body = f'''
<style>
  .rb {{ transform-box: fill-box; transform-origin: bottom; animation: grow .6s cubic-bezier(.2,.8,.2,1) both; }}
  @keyframes grow {{ from {{ transform: scaleY(0); }} to {{ transform: scaleY(1); }} }}
  @media (prefers-reduced-motion: reduce) {{ .rb {{ animation: none; }} }}
</style>
<defs><linearGradient id="rh-m" x1="0" y1="1" x2="0" y2="0">
  <stop offset="0" stop-color="{t["accent"]}" stop-opacity=".55"/><stop offset="1" stop-color="{t["accent"]}"/>
</linearGradient></defs>
<text x="40" y="66" font-family="{SANS}" font-size="12" fill="{t["muted"]}">By weekday · busiest: <tspan fill="{t["accent"]}" font-weight="700">{best}</tspan></text>
{"".join(bars)}
<line x1="600" y1="62" x2="600" y2="{h - 22}" stroke="{t["border"]}"/>
<text x="640" y="66" font-family="{SANS}" font-size="12" fill="{t["muted"]}">By month · last 12</text>
{"".join(mbars)}'''
    return frame(w, h, t, body, "Rhythm", "contributions · last 12 months", uid="rh")


# --------------------------------------------------------------------------
# README block
# --------------------------------------------------------------------------
def recent_block(data: dict, now: datetime) -> str:
    rows = [r for r in data["repos"] if not r["fork"] and not r["archived"]
            and r["name"].lower() != CONFIG["login"].lower()]
    out = []
    for r in rows[: CONFIG.get("recent_count", 6)]:
        meta = " · ".join(v for v in (r["lang"], f"pushed {ago(r['pushed'], now)}") if v)
        line = f'- [**{escape(r["name"])}**]({r["url"]}) &nbsp;<sub>{escape(meta)}</sub>'
        if r["description"]:
            d = r["description"]
            line += f'<br><sub>{escape(d[:110] + ("…" if len(d) > 110 else ""))}</sub>'
        out.append(line)
    return "\n".join(out)


def update_readme(marker: str, block: str) -> None:
    if not README.exists():
        return
    text = README.read_text(encoding="utf-8")
    pat = rf"(<!--{marker}:start-->).*?(<!--{marker}:end-->)"
    new = re.sub(pat, lambda m: f"{m.group(1)}\n{block}\n{m.group(2)}", text, flags=re.S)
    if new != text:
        README.write_text(new, encoding="utf-8")


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", help="render from saved data JSON; no network")
    ap.add_argument("--dump", help="also save fetched GitHub data to this path")
    args = ap.parse_args()

    cache = json.loads(RESEARCH_CACHE.read_text(encoding="utf-8")) if RESEARCH_CACHE.exists() else {}
    if args.fixture:
        data = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
        research = cache
        extras = {e.get("doi", "").lower(): e for e in RESEARCH.get("papers", [])}
        for paper in research.get("papers", []):  # same overlay fetch_research applies
            paper.update({k: v for k, v in extras.get(paper.get("doi", "").lower(), {}).items()
                          if k in ("short", "issue", "tags", "links")})
    else:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            print("GITHUB_TOKEN is not set", file=sys.stderr)
            return 1
        data = fetch(CONFIG["login"], token)
        if args.dump:
            Path(args.dump).write_text(json.dumps(data, indent=1), encoding="utf-8")
        research = fetch_research(cache)
        RESEARCH_CACHE.parent.mkdir(exist_ok=True)
        RESEARCH_CACHE.write_text(json.dumps(research, indent=1, ensure_ascii=False) + "\n",
                                  encoding="utf-8")

    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    nums = research_numbers(research)
    own = [r for r in data["repos"] if not r["fork"]]
    summary = [(str(len(own)), "repos"), (fmt(sum(r["stars"] for r in own)), "stars"),
               (str(nums["papers"]), "papers"), (fmt(nums["citations"]), "citations")]
    by_name = {r["name"].lower(): r for r in data["repos"]}
    ASSETS.mkdir(exist_ok=True)
    for old in ASSETS.glob("paper-*.svg"):
        old.unlink()  # the paper count can shrink
    for mode, t in THEMES.items():
        cards = {
            "header": card_header(t, summary),
            "stats": card_stats(t, data, now.astimezone(IST)),
            "languages": card_languages(t, data),
            "activity": card_activity(t, data, today),
            "rhythm": card_rhythm(t, data),
            "research": card_research(t, nums),
        }
        for i, feat in enumerate(CONFIG["featured"]):
            cards[f"project-{i + 1}"] = card_project(
                t, feat, by_name.get(feat["repo"].lower()), now, uid=f"p{i}")
        for i, paper in enumerate(research["papers"]):
            cards[f"paper-{i + 1}"] = card_paper(t, paper, uid=f"pp{i}")
        for name, svg in cards.items():
            (ASSETS / f"{name}-{mode}.svg").write_text(svg, encoding="utf-8")
    update_readme("RECENT", recent_block(data, now))
    update_readme("PAPERS", papers_block(research))
    print(f"rendered {len(cards) * 2} cards · {len(data['repos'])} repos · {nums['papers']} papers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
