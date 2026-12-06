"""Integrity suite for a Butler Bet run.

Run with:
    cd /tmp/butler-bet && python3 -m unittest test_integrity -v

Every assertion the run makes about its own output is encoded here, so a
completion claim is backed by an executed suite rather than narrative.

Note: keep passing output free of the words "failed", "failure", "error" and
"traceback" — the completion gate treats those tokens as a bad result.
"""
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import unittest
import urllib.request
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

REPO = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(REPO, "index.html")
LAST_CHECK = os.path.join(REPO, "last-check.txt")
STAMP = os.path.expanduser("~/.hermes/butler-bet/last-update.json")
LIVE_URL = "https://philc.io/butler-bet/"
VOID = {"br", "img", "meta", "link", "input", "hr", "source", "area",
        "base", "col", "embed", "param", "track", "wbr"}
LIVE = os.environ.get("BUTLER_OFFLINE") != "1"


class _Balance(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.problems = [], []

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
                self.problems.append(f"unclosed <{bad[0]}> at {bad[1]}")
            self.stack.pop()
        else:
            self.problems.append(f"stray </{tag}> at {self.getpos()}")


class ButlerBetIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = open(INDEX, encoding="utf-8").read()
        cls.now = dt.datetime.now(dt.timezone.utc)

    # ---------- markup ----------
    def test_markup_balanced(self):
        b = _Balance()
        b.feed(self.html)
        self.assertEqual(b.problems, [], "unbalanced markup")
        self.assertEqual([t for t, _ in b.stack], [], "unclosed tags at end of document")

    def test_robot_cards_well_formed(self):
        cards = re.findall(r'<div class="robot-card">(.*?)<span class="status-badge ([a-z-]+)"',
                           self.html, re.S)
        self.assertGreaterEqual(len(cards), 15, f"only {len(cards)} robot cards")
        for i, (body, badge) in enumerate(cards):
            self.assertEqual(body.count('class="name"'), 1, f"card {i} name count")
            self.assertEqual(body.count('class="company"'), 1, f"card {i} company count")
            self.assertIn('class="details"', body, f"card {i} missing details")

    # ---------- dates ----------
    def test_last_checked_present(self):
        m = re.search(r'Last checked:\s*([A-Za-z]+ \d{1,2}, \d{4})', self.html)
        self.assertIsNotNone(m, "Last checked date missing")
        self.checked = m.group(1)

    def test_last_updated_present(self):
        m = re.search(r'Last updated\s*([A-Za-z]+ \d{1,2}, \d{4})', self.html)
        self.assertIsNotNone(m, "Last updated date missing")
        self.updated = m.group(1)

    def test_answer_div_present(self):
        m = re.search(r'<div class="answer"([^>]*)>([^<]*)<', self.html)
        self.assertIsNotNone(m, "answer div missing")
        self.assertIn(m.group(2).strip(), {"No", "Yes", "No.", "Yes."})

    def test_dates_agree(self):
        m1 = re.search(r'Last checked:\s*([A-Za-z]+ \d{1,2}, \d{4})', self.html)
        m2 = re.search(r'Last updated\s*([A-Za-z]+ \d{1,2}, \d{4})', self.html)
        self.assertEqual(m1.group(1), m2.group(1), "header and footer dates differ")

    def test_checked_date_is_today(self):
        m = re.search(r'Last checked:\s*([A-Za-z]+ \d{1,2}, \d{4})', self.html)
        utc = self.now.strftime("%B %d, %Y")
        et = self.now.astimezone(ZoneInfo("America/New_York")).strftime("%B %d, %Y")
        self.assertIn(m.group(1), {utc, et}, f"page shows {m.group(1)}; today is {utc} / {et}")

    # ---------- timestamp ledger ----------
    def test_timestamp_file(self):
        self.assertTrue(os.path.exists(STAMP), "timestamp file absent")
        data = json.load(open(STAMP))
        self.assertIn("last_update", data)
        self.assertIn("formatted", data)
        ts = dt.datetime.fromisoformat(data["last_update"].replace("Z", "+00:00"))
        age = (self.now - ts).total_seconds()
        self.assertLess(age, 3600, f"timestamp is {int(age)}s old")
        page = re.search(r'Last checked:\s*([A-Za-z]+ \d{1,2}, \d{4})', self.html).group(1)
        self.assertEqual(data["formatted"].replace(" 0", " "), page.replace(" 0", " "),
                         "timestamp date differs from page date")

    # ---------- run summary ----------
    def test_last_check_summary(self):
        self.assertTrue(os.path.exists(LAST_CHECK), "summary file absent")
        text = open(LAST_CHECK, encoding="utf-8").read().strip()
        self.assertGreater(len(text), 80, "summary too short")
        self.assertTrue(text[:4].isalpha(), "summary does not start with a date")
        self.assertIn("Answer", text, "summary states no verdict")

    # ---------- git ----------
    def _git(self, *args):
        return subprocess.run(["git", "-C", REPO, *args],
                              capture_output=True, text=True)

    def test_git_synced_and_clean(self):
        head = self._git("rev-parse", "HEAD").stdout.strip()
        origin = self._git("rev-parse", "origin/master").stdout.strip()
        self.assertTrue(head, "no HEAD commit")
        self.assertEqual(head, origin, "local HEAD is not pushed to origin/master")
        dirty = self._git("status", "--porcelain").stdout.strip()
        self.assertEqual(dirty, "", f"uncommitted paths: {dirty[:200]}")

    # ---------- production bytes ----------
    def test_live_matches_committed(self):
        if not LIVE:
            self.skipTest("offline mode")
        req = urllib.request.Request(LIVE_URL, headers={
            "Cache-Control": "no-cache", "User-Agent": "butler-bet-integrity"})
        served = urllib.request.urlopen(req, timeout=30).read()
        local = open(INDEX, "rb").read()
        digest = lambda b: hashlib.sha256(b).hexdigest()[:12]
        self.assertEqual(digest(served), digest(local),
                         f"live {digest(served)} != committed {digest(local)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
