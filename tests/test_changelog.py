import contextlib
import io
import json
import os
import re
import sys
import tempfile
import textwrap
import unittest
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import changelog

SLUGS = [
    "2026-12-26-secret-scanning-adds-anthropic-and-baseten-detectors",
    "2026-12-24-automations-cron-trigger-and-more-in-copilot-for-jetbrains",
    "2026-12-23-secret-scanning-adds-crowdstrike-and-godaddy-detectors",
    "2026-12-22-secret-scanning-adds-a-detector-for-confluent",
    "2026-12-22-public-monitoring-adds-alerts-for-generic-patterns",
    "2026-12-21-issue-timeline-preview-on-by-default-and-draft-issue-status",
    "2026-12-21-gpt-ada-is-now-in-private-preview-for-github-copilot",
    "2026-12-21-email-notification-fixes-on-github-com",
    "2026-12-21-new-webhook-event-for-sarif-processing-completion",
    "2026-12-21-claude-opus-5-6-and-claude-sonnet-5-6-in-github-copilot",
]


def workflow_step(filename, name, directory):
    source = (ROOT / ".github/workflows" / filename).read_text()
    step = source.split(f"  - name: {name}\n", 1)[1]
    script = step.split("      python3 <<'PY'\n", 1)[1].split("      PY\n", 1)[0]
    return textwrap.dedent(script).replace("/tmp/gh-aw/agent", str(directory))


class ChangelogTests(unittest.TestCase):
    def test_issue_109_and_aliases(self):
        body = "\n".join(f"[post](https://blog.github.com/changelog/{slug}/)" for slug in SLUGS)
        body += "\n" + body
        self.assertEqual([], re.findall(r"https://github\.blog/changelog/[^\s)>]+", body))
        self.assertEqual(10, len(changelog.article_ids(body)))
        for slug in SLUGS:
            identity = f"/changelog/{slug}"
            for host in changelog.HOSTS:
                self.assertEqual(identity, changelog.article_id(f"https://{host}{identity}/?a=1#x"))

    def test_invalid_urls_and_redirects(self):
        for url in [
            "http://github.blog/changelog/2026-12-21-post",
            "https://github.blog.evil.test/changelog/2026-12-21-post",
            "https://github.blog@evil.test/changelog/2026-12-21-post",
            "https://github.blog:443/changelog/2026-12-21-post",
            "https://github.blog/changelog/feed/",
            "https://github.blog/changelog/2026-12-21-post/other",
        ]:
            self.assertIsNone(changelog.article_id(url), url)
        url = "https://github.blog/changelog/2026-12-21-post"
        request = urllib.request.Request(url)
        redirect = changelog.ArticleRedirects(changelog.article_id(url))
        self.assertIsNotNone(redirect.redirect_request(request, None, 301, "", {}, url.replace("github.blog", "blog.github.com") + "/"))
        with self.assertRaises(ValueError):
            redirect.redirect_request(request, None, 302, "", {}, "https://evil.test/changelog/2026-12-21-post")
        with self.assertRaises(ValueError):
            changelog.FeedRedirects().redirect_request(request, None, 302, "", {}, "https://evil.test/changelog/feed/")

    def test_evidence_and_fetch_bounds(self):
        item = ET.fromstring("<item xmlns:content='http://purl.org/rss/1.0/modules/content/'><description>Short excerpt…</description><content:encoded><![CDATA[<p>Preview; admins must enable this policy.</p>]]></content:encoded></item>")
        with patch.object(changelog, "fetch_article", side_effect=AssertionError("unnecessary fetch")):
            self.assertEqual(("Preview; admins must enable this policy.", "rss_full", True), changelog.rss_evidence(item, "unused"))
        item.find("{http://purl.org/rss/1.0/modules/content/}encoded").text = "Truncated..."
        with patch.object(changelog, "fetch_article", side_effect=OSError("timeout")):
            self.assertEqual(("Short excerpt…", "rss_excerpt", False), changelog.rss_evidence(item, "unused"))
        with patch.object(changelog, "fetch_article", side_effect=AssertionError("budget exceeded")):
            self.assertFalse(changelog.rss_evidence(item, "unused", allow_fetch=False)[2])

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def geturl(self):
                return "https://blog.github.com/changelog/2026-12-21-post/"
            def read(self, size):
                self.size = size
                return b"x" * size
        response = Response()
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = response
            with self.assertRaises(ValueError):
                changelog.fetch_article("https://github.blog/changelog/2026-12-21-post")
            self.assertEqual(changelog.MAX_BYTES + 1, response.size)
            self.assertEqual(5, opener.return_value.open.call_args.kwargs["timeout"])

    def test_article_text_preserves_policy_and_preview(self):
        class Response:
            def __init__(self, text):
                self.text = text
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def geturl(self): return "https://blog.github.com/changelog/2026-12-21-post/"
            def read(self, size): return self.text.encode()

        fixtures = [
            ("<article><p>Opus requires an admin policy.</p><p>Sonnet is enabled by default.</p></article>",
             ["Opus requires an admin policy.", "Sonnet is enabled by default."]),
            ("<article><h1>SARIF webhook</h1><p>Available in public preview.</p></article>",
             ["SARIF webhook", "Available in public preview."]),
        ]
        for markup, expected in fixtures:
            with patch("urllib.request.build_opener") as opener:
                opener.return_value.open.return_value = Response(markup)
                text = changelog.fetch_article("https://github.blog/changelog/2026-12-21-post")
            for caveat in expected:
                self.assertIn(caveat, text)
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = Response("<article>Truncated...")
            with self.assertRaises(ValueError):
                changelog.fetch_article("https://github.blog/changelog/2026-12-21-post")

    def test_dry_run_tables_and_overlap(self):
        body = "\n".join(f"https://blog.github.com/changelog/{slug}/" for slug in SLUGS)
        issue = [{"number": 109, "title": "[Changelog] Dec 20, 2026 – Dec 27, 2026",
                  "html_url": "https://github.com/example/issues/109", "body": body}]
        new = "2026-12-27-new-post"
        def item(slug, host="github.blog", full=""):
            return (f"<item><title>{slug}</title><link>https://{host}/changelog/{slug}/</link>"
                    f"<pubDate>Sun, 27 Dec 2026 12:00:00 GMT</pubDate><description>Excerpt...</description>"
                    f"<category domain='changelog-type'>Release</category>"
                    f"<category domain='changelog-label'>Copilot</category>{full}</item>")
        feed = ("<rss><channel>" + item(SLUGS[0]) + item(new) +
                item(new, "blog.github.com") + "</channel></rss>").encode()

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return json.dumps(issue).encode()

        with tempfile.TemporaryDirectory() as directory:
            env = {"GITHUB_TOKEN": "test", "GITHUB_REPOSITORY": "example/repo",
                   "GITHUB_EVENT_NAME": "workflow_dispatch", "START_DATE": "2026-12-27",
                   "END_DATE": "2026-12-28"}
            with patch.dict(os.environ, env), patch("urllib.request.urlopen", return_value=Response()), contextlib.redirect_stdout(io.StringIO()):
                exec(workflow_step("changelog-weekly.md", "Compute changelog date range", directory), {})
            saved = json.loads((Path(directory) / "changelog-date-range.json").read_text())
            self.assertEqual(10, len(saved["previous_issue"]["covered_urls"]))
            with patch.object(changelog, "fetch_feed", side_effect=[feed, b"<rss><channel/></rss>"]), \
                 patch.object(changelog, "fetch_article", side_effect=OSError("timeout")), \
                 contextlib.redirect_stdout(io.StringIO()):
                exec(workflow_step("changelog-weekly.md", "Fetch changelog entries", directory), {})
            data = json.loads((Path(directory) / "changelog-entries.json").read_text())
            self.assertEqual(1, data["total"])
            self.assertEqual(f"https://github.blog/changelog/{new}/", data["entries"][0]["link"])
            self.assertFalse(data["entries"][0]["evidence_complete"])
            self.assertEqual(3, len((Path(directory) / "changelog-table.md").read_text().splitlines()))
            quick_scan = (Path(directory) / "copilot-ai-section.md").read_text()
            self.assertEqual(1, quick_scan.count("[Changelog]("))
            self.assertEqual(1, quick_scan.count("<details open>"))

    def test_article_fetch_budget(self):
        items = "".join(
            f"<item><title>Post {i}</title><link>https://github.blog/changelog/2026-12-27-post-{i}/</link>"
            "<pubDate>Sun, 27 Dec 2026 12:00:00 GMT</pubDate><description>Excerpt...</description></item>"
            for i in range(25)
        )
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "changelog-date-range.json").write_text(json.dumps({
                "start_date": "2026-12-27", "end_date": "2026-12-27", "title": "test"
            }))
            with patch.object(changelog, "fetch_feed", side_effect=[f"<rss><channel>{items}</channel></rss>".encode(), b"<rss><channel/></rss>"]), \
                 patch.object(changelog, "fetch_article", side_effect=OSError("timeout")) as fetch, \
                 contextlib.redirect_stdout(io.StringIO()):
                exec(workflow_step("changelog-weekly.md", "Fetch changelog entries", directory), {})
            entries = json.loads((Path(directory) / "changelog-entries.json").read_text())["entries"]
            self.assertEqual(20, fetch.call_count)
            self.assertEqual(25, len(entries))
            self.assertTrue(all(not entry["evidence_complete"] for entry in entries))

    def test_on_demand_validation_and_source_caveats(self):
        with tempfile.TemporaryDirectory() as directory:
            script = workflow_step("summarize-changelog.md", "Fetch requested changelog article", directory)
            for host in changelog.HOSTS:
                url = f"https://{host}/changelog/2026-12-21-post/?x=1"
                with patch.dict(os.environ, {"COMMENT_BODY": "/summarize " + url}), \
                     patch.object(changelog, "fetch_article", return_value="Public preview. Admins must enable the policy."):
                    exec(script, {})
                self.assertEqual("ok", json.loads((Path(directory) / "changelog-article.json").read_text())["status"])
            with patch.dict(os.environ, {"COMMENT_BODY": "/summarize https://github.blog.evil.test/changelog/2026-12-21-post"}), \
                 patch.object(changelog, "fetch_article", side_effect=AssertionError("invalid URL fetched")):
                exec(script, {})
            self.assertEqual("invalid", json.loads((Path(directory) / "changelog-article.json").read_text())["status"])
            with patch.dict(os.environ, {"COMMENT_BODY": "/summarize https://example.com/ https://github.blog/changelog/2026-12-21-post"}), \
                 patch.object(changelog, "fetch_article", return_value="Article text"):
                exec(script, {})
            self.assertEqual("ok", json.loads((Path(directory) / "changelog-article.json").read_text())["status"])
        weekly = (ROOT / ".github/workflows/changelog-weekly.md").read_text()
        self.assertIn("admin policy/defaults", weekly)
        self.assertIn("Never infer general availability", weekly)
        self.assertIn("evidence_complete", weekly)
        self.assertIn("including preview", weekly)


if __name__ == "__main__":
    unittest.main()
