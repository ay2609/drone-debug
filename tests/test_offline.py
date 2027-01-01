"""Small invented records. No fetcher entry points are run."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from scrapers import stats

class RepositoryStats(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.source = self.base / "github" / "example__controller"
        self.source.mkdir(parents=True)
        change = patch.object(stats, "RAW", str(self.base))
        change.start()
        self.addCleanup(change.stop)

    def summary(self):
        return stats.stats_github(None)["subs"]["example/controller"]

    def test_completed_issue(self):
        issue = {"state":"CLOSED","stateReason":"COMPLETED","createdAt":"2024-02-01","_meta":{}}
        (self.source/"issues.jsonl").write_text(json.dumps(issue)+"\n")
        row = self.summary()
        self.assertEqual((row["records"],row["closed_as_completed"],row["with_meta"]), (1,1,1))

    def test_accepted_answer(self):
        (self.source/"discussions.jsonl").write_text('{"answer":{"id":1}}\n{}\n')
        self.assertEqual(self.summary()["discussions_with_accepted_answer"], 1)

    def test_empty(self):
        self.assertEqual(self.summary()["records"], 0)

class HarvestHelpers(unittest.TestCase):
    def test_page_selection(self):
        with patch("subprocess.run"):
            from scrapers.forums.fetch_forums import wanted_pages, ranges
        self.assertEqual(ranges(wanted_pages(30, 2, 3)), [[1, 2], [28, 30]])
        self.assertEqual(wanted_pages(3, 3, 3), [1, 2, 3])

    def test_comment_link(self):
        with patch("subprocess.run"):
            from scrapers.reddit.fetch_reddit import canonical
        url = canonical({"id":"abc","link_id":"t3_example"}, "comments")
        self.assertTrue(url.endswith("/comments/example/_/abc/"))

    def test_discourse_roundtrip(self):
        with patch("subprocess.run"):
            from scrapers.discourse.fetch_discourse import atomic_write
        with TemporaryDirectory() as tmp:
            dst = str(Path(tmp) / "example.json")
            atomic_write(dst, {"id": 42})
            self.assertEqual(json.loads(Path(dst).read_text()), {"id": 42})

    def test_resume_state(self):
        with patch("subprocess.run"):
            from scrapers.github.fetch_github import save_state, load_state
        with TemporaryDirectory() as tmp:
            dst = str(Path(tmp) / "state.json")
            self.assertEqual(load_state(dst), {})
            save_state(dst, {"issues":{"count": 3}})
            self.assertEqual(load_state(dst)["issues"]["count"], 3)
