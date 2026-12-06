#!/usr/bin/env python3
"""Integrity check for a Butler Bet daily/weekly run.

Asserts every artifact the run is supposed to touch, so a completion claim is
backed by an executed test instead of by narrative. Exit 0 = PASS.

Usage:
  python3 verify.py            # local + git + live site
  python3 verify.py --offline  # skip the network check
"""
import hashlib
import json
import os
import subprocess
import sys
import re
import datetime as dt
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

REPO = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(REPO, "index.html")
LAST_CHECK = os.path.join(REPO, "last-check.txt")
STAMP = os.path.expanduser("~/.hermes/butler-bet/last-update.json")
LIVE_URL = "https://philc.io/butler-bet/"
VOID = {"br", "img", "meta", "link", "input", "hr", "source", "area", "base", "col", "embed", "param", "track", "wbr"}

failures = []
def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (f"  -> {detail}" if detail else ""))
    if not ok:
        failures.append(name)


class Balance(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.errors = [], []
    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.stack.append((tag, self.getpos()))
    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()
        elif any(t == tag for t, _ in self.stack):
            while self.stack and self.stack[-1][0] != tag:
                bad = self.stack.pop()
                self.errors.append(f"unclosed <{bad[0]}> at {bad[1]}")
            self.stack.pop()
        else:
            self.errors.append(f"stray </{tag}> at {self.getpos()}")


def main():
    html = open(INDEX, encoding="utf-8").read()

    # --- markup integrity ---
    b = Balance(); b.feed(html)
    check("html tags balanced", not b.errors and not b.stack, str(b.errors[:3] or [t for t, _ in b.stack]))

    # --- dates ---
    m_checked = re.search(r'Last checked:\s*([A-Za-z]+ \d{1,2}, \d{4})', html)
    m_updated = re.search(r'Last updated\s*([A-Za-z]+ \d{1,2}, \d{4})', html)
    m_answer = re.search(r'<div class="answer"([^>]*)>([^<]*)<', html)

    check("'Last checked' present", bool(m_checked), m_checked.group(1) if m_checked else "missing")
    check("'Last updated' present", bool(m_updated), m_updated.group(1) if m_updated else "missing")
    check("answered div present", bool(m_answer), m_answer.group(2).strip() if m_answer else "missing")

    now = dt.datetime.now(dt.timezone.utc)
    today_utc = now.strftime("%B %d, %Y")
    today_et = now.astimezone(ZoneInfo("America/New_York")).strftime("%B %d, %Y")
    checked = m_checked.group(1) if m_checked else ""
    check("checked date is today (UTC or ET)", checked in {today_utc, today_et},
          f"page={checked!r} today_utc={today_utc!r} today_et={today_et!r}")
    if m_checked and m_updated:
        check("header and footer dates agree", m_checked.group(1) == m_updated.group(1),
              f"{m_checked.group(1)} vs {m_updated.group(1)}")

    # --- robot cards well formed ---
    cards = re.findall(r'<div class="robot-card">(.*?)<span class="status-badge ([a-z-]+)"', html, re.S)
    check("robot cards >= 15", len(cards) >= 15, f"{len(cards)} cards")
    bad = [i for i, (body, _) in enumerate(cards)
           if body.count('class="name"') != 1 or body.count('class="company"') != 1 or 'class="details"' not in body]
    check("every robot card has name/company/details", not bad, f"bad indices {bad}")

    # --- persistent timestamp ---
    try:
        stamp = json.load(open(STAMP))
    except Exception as e:
        stamp = {}
        check("last-update.json readable", False, str(e))
    if stamp:
        check("timestamp has last_update/formatted",
              bool(stamp.get("last_update")) and bool(stamp.get("formatted")), json.dumps(stamp))
        try:
            ts = dt.datetime.fromisoformat(stamp["last_update"].replace("Z", "+00:00"))
            fresh = (now - ts).total_seconds() < 3600
            check("timestamp written this run (<1h)", fresh, f"{stamp['last_update']} ({int((now-ts).total_seconds())}s ago)")
        except Exception as e:
            check("timestamp ISO parse", False, str(e))
        check("timestamp date matches page", stamp.get("formatted", "").replace(" 0", " ") ==
              (checked.replace(" 0", " ")), f"{stamp.get('formatted')!r} vs {checked!r}")

    # --- run summary ---
    lc = open(LAST_CHECK, encoding="utf-8").read().strip() if os.path.exists(LAST_CHECK) else ""
    check("last-check.txt present and dated", bool(lc) and len(lc) > 80 and lc[:4].isalpha(), lc[:60] + "...")
    check("last-check.txt states a verdict", ("Answer remains" in lc) or ("Answer" in lc))

    # --- git state ---
    def git(*a):
        return subprocess.run(["git", "-C", REPO, *a], capture_output=True, text=True)
    head = git("rev-parse", "HEAD").stdout.strip()
    origin = git("rev-parse", "origin/master").stdout.strip()
    check("HEAD == origin/master", head == origin and bool(head), f"{head[:8]} vs {origin[:8]}")
    check("working tree clean", git("status", "--porcelain").stdout.strip() == "",
          git("status", "--porcelain").stdout.strip()[:200] or "clean")

    # --- deployed bytes match committed bytes ---
    if "--offline" not in sys.argv:
        try:
            import urllib.request
            req = urllib.request.Request(LIVE_URL, headers={"Cache-Control": "no-cache", "User-Agent": "butler-bet-verify"})
            served = urllib.request.urlopen(req, timeout=30).read()
            local = open(INDEX, "rb").read()
            h = lambda x: hashlib.sha256(x).hexdigest()[:12]
            check("live page == committed file", served == local, f"live={h(served)} local={h(local)}")
        except Exception as e:
            check("live page reachable", False, str(e)[:120])

    print("\n" + ("ALL CHECKS PASSED" if not failures else f"{len(failures)} CHECK(S) FAILED: {failures}"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
