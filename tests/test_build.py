import html
import json
import os
import re
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from pipeline import build as B
from pipeline import store as S

SITE = "https://theguysaccount.github.io/alternative-paths-opportunities"


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


class Build(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        cls.ctx = B.build(cls.out, site_url=SITE, env={})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out)

    def page(self, rel):
        return read(os.path.join(self.out, rel))

    def test_pages(self):
        for rel in ("index.html", "washington/index.html", "about/index.html", "404.html", "feed.xml", "sitemap.xml",
                    "robots.txt", "data/opportunities.json", "og/home.png", "og/washington.png"):
            self.assertTrue(os.path.exists(os.path.join(self.out, rel)), rel)
        for g in self.ctx.groups:
            self.assertTrue(os.path.exists(os.path.join(self.out, "washington", B.slug(g), "index.html")), g)
        for p in S.apps():
            page = self.page(f"programs/{p['slug']}/index.html")
            for _w, _f, ev in S.evidence(p):
                self.assertIn(html.escape(ev["quote"]), page)
            self.assertIn('class="correction"', page)

    def test_unread_sources_are_flagged(self):
        # Whatever the current state: a program page says so exactly when a page it quotes could not be read.
        st = S.state()
        for p in S.apps():
            statuses = [st["docs"].get(f"{p['slug']}/{ev['doc']}", {}).get("status") for _w, _f, ev in S.evidence(p)]
            unread = any(s and s != "ok" for s in statuses)
            self.assertEqual("could not read" in self.page(f"programs/{p['slug']}/index.html"), unread, p["slug"])

    def test_every_listing_is_shown_with_its_source(self):
        p = self.page("washington/index.html")
        self.assertIn(f'data-count="{len(self.ctx.listings)}"', p)
        self.assertEqual(p.count('<tr id="l'), len(self.ctx.listings))
        self.assertEqual(p.count('class="src"'), len(self.ctx.listings))
        total = sum(self.page(f"washington/{B.slug(g)}/index.html").count('<tr id="l') for g in self.ctx.groups)
        self.assertEqual(total, len(self.ctx.listings))

    def test_no_personal_data_and_no_job_claims(self):
        blob = self.page("data/opportunities.json") + self.page("washington/index.html")
        self.assertNotIn("contactemail", blob)
        self.assertNotRegex(blob, r"[\w.+-]+@[\w-]+\.[\w.]+")       # no e-mail addresses at all
        self.assertNotIn("openings registered", self.page("index.html"))

    def test_sitemap_canonicals_links_feed(self):
        locs = [el.text for el in ET.fromstring(self.page("sitemap.xml")).iter() if el.tag.endswith("loc")]
        self.assertEqual(len(locs), 3 + len(self.ctx.groups) + len(self.ctx.programs))
        for loc in locs:
            canon = re.search(r'<link rel="canonical" href="([^"]+)"', self.page(loc[len(SITE) + 1:] + "index.html")).group(1)
            self.assertEqual(canon, loc)
        ET.fromstring(self.page("feed.xml"))
        for root, _d, files in os.walk(self.out):
            for name in files:
                if name.endswith(".html") and name != "404.html":
                    rel = os.path.relpath(os.path.join(root, name), self.out)
                    for href in re.findall(r'(?:href|src)="([^"#]+)', read(os.path.join(root, name))):
                        href = html.unescape(href)
                        if re.match(r"^(https?:|mailto:|//)", href):
                            continue
                        target = urlsplit(urljoin("http://x/" + rel, href)).path.lstrip("/")
                        target += "index.html" if target == "" or target.endswith("/") else ""
                        self.assertTrue(os.path.exists(os.path.join(self.out, target)), f"{rel} -> {href}")

    def test_settings(self):
        out = tempfile.mkdtemp()
        try:
            B.build(out, site_url="https://paths.example.org", env={"SUPPORT_URL": "https://example.org/s"})
            home = read(os.path.join(out, "index.html"))
            self.assertIn('<link rel="canonical" href="https://paths.example.org/">', home)
            self.assertIn('href="https://example.org/s"', home)
            self.assertIn("Sitemap: https://paths.example.org/sitemap.xml", read(os.path.join(out, "robots.txt")))
        finally:
            shutil.rmtree(out)
        self.assertNotIn("example.org/s", self.page("index.html"))

    def build_with_dates(self, published, reviewed):
        """Build from a copy of the data with every program's dates set; returns {slug: (page, feed item)}."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        data, out = os.path.join(tmp, "data"), os.path.join(tmp, "out")
        shutil.copytree(S.DATA, data)
        for p in S.apps():
            p.pop("published", None)
            p["reviewed"] = reviewed
            if published:
                p["published"] = published
            with open(os.path.join(data, "programs", p["slug"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(p, f)
        B.build(out, data=data, site_url=SITE, env={})
        items = {i.findtext("guid"): i for i in ET.fromstring(read(os.path.join(out, "feed.xml"))).iter("item")}
        return {p["slug"]: (read(os.path.join(out, "programs", p["slug"], "index.html")), items[f"program-{p['slug']}"])
                for p in S.apps()}

    def test_a_re_review_does_not_change_the_publication_date(self):
        before = self.build_with_dates("2026-01-02", "2026-01-02")
        after = self.build_with_dates("2026-01-02", "2031-03-04")
        for slug, (page, item) in after.items():
            with self.subTest(p=slug):
                self.assertIn('"datePublished": "2026-01-02"', page)
                self.assertEqual(parsedate_to_datetime(item.findtext("pubDate")).date().isoformat(), "2026-01-02")
                self.assertEqual(item.findtext("guid"), before[slug][1].findtext("guid"))
                # No page states a publication date in its text today; if one is added, it must not be the review date.
                text = re.sub(r"<[^>]+>", "", re.sub(r"<script.*?</script>", "", page, flags=re.S))
                for day in ("2031-03-04", B.fmt_day("2031-03-04")):
                    self.assertNotRegex(text, r"(?i)\b(published|listed)\b[^.\n]*" + re.escape(day))

    def test_publication_date_falls_back_to_reviewed(self):
        for slug, (page, item) in self.build_with_dates(None, "2026-03-04").items():
            with self.subTest(p=slug):
                self.assertIn('"datePublished": "2026-03-04"', page)
                self.assertEqual(parsedate_to_datetime(item.findtext("pubDate")).date().isoformat(), "2026-03-04")


if __name__ == "__main__":
    unittest.main()
