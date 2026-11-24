"""The decision log, the reviewer, and taking an action back."""
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from helpers import Sandbox, git, write_pages

from memex.decisions import DecisionLog, extends, merge, since, verify
from memex.reviewer import compare, tokens


class Log(unittest.TestCase):
    def setUp(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "deep" / "decisions.jsonl"
        self.log = DecisionLog(self.path, "laptop")

    def test_an_entry_is_opened_then_closed(self):
        number = self.log.open("reviewer", "apply", "condense a page", "nothing lost", pages=["A.md"])
        self.assertIn("unknown", self.log.decisions()[0]["result"])
        self.log.close(number, "applied", commit="abc")
        [item] = self.log.decisions()
        self.assertEqual((item["actor"], item["result"], item["details"]["commit"]), ("reviewer", "applied", "abc"))
        self.assertEqual(self.log.verify(), [])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_changed_removed_or_reordered_line_shows(self):
        for index in range(4):
            self.log.record("weaver", "record", f"run {index}")
        lines = self.path.read_text(encoding="utf-8").splitlines(True)
        for bad in (
            [lines[0].replace("run 0", "run 9"), *lines[1:]], [lines[0], *lines[2:]], [lines[1], lines[0], *lines[2:]],
            [*lines[:2], "not json\n", *lines[2:]], lines[1:],
        ):
            self.path.write_text("".join(bad), encoding="utf-8")
            self.assertTrue(verify(self.path), bad)
        self.path.write_text("".join(lines), encoding="utf-8")
        self.assertEqual(verify(self.path), [])

    def test_a_torn_write_shows_but_does_not_block(self):
        self.log.record("weaver", "record", "one")
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write('{"seq": 2, "act')
        self.log.record("weaver", "record", "two")
        self.assertEqual([i["subject"] for i in self.log.decisions()], ["one", "two"])
        self.assertEqual(len(self.log.verify()), 1)

    def test_an_unreadable_log_refuses_new_entries(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("garbage\n", encoding="utf-8")
        with self.assertRaises(OSError):
            self.log.open("reviewer", "apply", "x")

    def test_a_link_in_place_of_the_log_is_refused(self):
        self.path.parent.mkdir(parents=True)
        self.path.symlink_to(self.path.parent / "elsewhere")
        with self.assertRaises(OSError):
            self.log.open("reviewer", "apply", "x")

    def test_text_is_cleaned_before_it_is_kept(self):
        self.log.record("rev\x1b[2Jiewer", "hold", "a\nb\r‮c", "password = hunter2hunter2 " + "x" * 5000)
        [item] = self.log.decisions()
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", raw)
        self.assertNotIn("\x1b", raw)
        self.assertNotIn("‮", raw)
        self.assertEqual(raw.count("\n"), 1)
        self.assertLess(len(item["why"]), 1300)

    def test_a_copy_shows_a_truncated_log(self):
        self.log.record("weaver", "record", "one")
        copy = self.path.read_bytes()
        self.log.record("weaver", "record", "two")
        self.assertTrue(extends(copy, self.path.read_bytes()))
        self.assertFalse(extends(self.path.read_bytes(), copy))

    def test_several_machines_can_be_read_together(self):
        other = DecisionLog(self.path.with_name("other.jsonl"), "other")
        first = self.log.open("reviewer", "apply", "here")
        other.open("reviewer", "apply", "there")
        self.log.close(first, "applied")
        items = merge([*self.log.entries(), *other.entries()])
        self.assertEqual({i["subject"]: i["result"].split(":")[0] for i in items}, {"here": "applied", "there": "unknown"})

    def test_since(self):
        self.assertEqual(since(""), "")
        self.assertEqual(since("2026-11-01"), "2026-11-01")
        self.assertRegex(since("7d"), r"^\d{4}-\d\d-\d\dT")


class Tokens(unittest.TestCase):
    def test_what_is_compared_without_a_model(self):
        found = tokens("Port 5984 on https://example.org/x, see `Super+Alt+F`, /etc/fleet/x, 2026-11-16, 1 926 Mo, 12 %, CouchDB.")
        for wanted in ("5984", "https://example.org/x", "Super+Alt+F", "/etc/fleet/x", "2026-11-16", "926", "12", "CouchDB"):
            self.assertIn(wanted, found)

    def test_moved_detail_is_not_lost_and_a_dropped_one_is(self):
        before = "Listens on 5984. Uses `bwrap`."
        self.assertEqual(compare(before, "Short.", before, "Short.\nElsewhere: 5984 and `bwrap`"), ([], []))
        self.assertEqual(compare(before, "Short.", before, "Short. `bwrap`"), (["5984"], []))
        self.assertEqual(compare(before, before + " Since 2026-01-02.", before, before + " Since 2026-01-02."), ([], ["2026-01-02"]))


class Review(Sandbox):
    overrides = {"MEMEX_REVIEWER": "1"}

    LONG = "---\ntype: topic\ntitle: Long\nsummary: A page.\n---\n\n# Long\n\nFact one, port 5984.\n\nRepetition.\nRepetition.\n"

    def setUp(self):
        super().setUp()
        from memex.pipeline import Server
        from memex.review import Reviews

        write_pages(self.server_home / "wiki", {
            "Topics/Long/Long.md": self.LONG,
            "Topics/Duplicate/Duplicate.md": "---\ntype: topic\ntitle: Duplicate\nsummary: Twice.\n---\n\n# Duplicate\n\nText.\n",
            "Topics/Isolated/Isolated.md": "---\ntype: topic\ntitle: Isolated\nsummary: Alone.\n---\n\n# Isolated\n\nText.\n",
        })
        wiki = self.server_home / "wiki"
        git(wiki, "add", "-A")
        git(wiki, "commit", "-qm", "pages")
        self.server = Server(self.config)
        self.reviews = Reviews(self.server)
        self.wiki = wiki

    def run_curator(self, mode="ok"):
        with mock.patch.dict(os.environ, {"FAKE_AGENT_MODE": mode}), mock.patch("builtins.print"):
            self.assertEqual(self.reviews.run(), 0)
        return self.reviews.all()[-1]

    def by_kind(self, review):
        return {a["kind"]: a for a in review["actions"]}

    def held(self):
        return [d for d in self.server.decisions.decisions() if d["action"] == "hold"]

    def test_the_harmless_is_applied_and_the_destructive_waits(self):
        review = self.run_curator()
        kinds = self.by_kind(review)
        self.assertEqual(kinds["condense"]["status"], "applied")
        self.assertEqual(kinds["condense"]["by"], "reviewer")
        self.assertEqual(kinds["link"]["status"], "applied")
        self.assertEqual(kinds["delete"]["status"], "pending")
        self.assertEqual(review["status"], "pending")
        self.assertTrue((self.wiki / "Topics/Duplicate/Duplicate.md").exists())
        self.assertNotIn("Repetition", (self.wiki / "Topics/Long/Long.md").read_text())
        self.assertIn("always yours", self.held()[0]["why"])
        done = [d for d in self.server.decisions.decisions() if d["action"] == "apply"]
        self.assertEqual({d["result"] for d in done}, {"applied"})
        self.assertEqual(self.server.decisions.verify(), [])
        self.assertEqual(git(self.wiki, "status", "--porcelain"), "")
        # the person answers the rest
        self.assertIn("1 action(s) applied", self.reviews.decide())
        self.assertFalse((self.wiki / "Topics/Duplicate/Duplicate.md").exists())
        self.assertIsNone(self.reviews.pending())

    def test_a_loss_or_an_addition_reported_by_the_reviewer_waits(self):
        for mode, word in (("review_lost", "the port was not checked"), ("review_added", "it is now fixed")):
            with self.subTest(mode):
                self.tearDown(); self.doCleanups(); self.setUp()
                action = self.by_kind(self.run_curator(mode))["condense"]
                self.assertEqual(action["status"], "pending")
                self.assertIn(word, action["verdict"]["why"])
                self.assertIn("Repetition", (self.wiki / "Topics/Long/Long.md").read_text())

    def test_a_reviewer_that_did_not_read_or_does_not_answer_applies_nothing(self):
        for mode in ("review_lazy", "review_garbage"):
            with self.subTest(mode):
                self.tearDown(); self.doCleanups(); self.setUp()
                action = self.by_kind(self.run_curator(mode))["condense"]
                self.assertEqual(action["status"], "pending")

    def test_a_detail_lost_or_invented_is_seen_without_asking_a_model(self):
        for mode, said in (("lossy", "absent afterwards: 5984"), ("inventive", "written nowhere before: 2026-01-02")):
            with self.subTest(mode):
                self.tearDown(); self.doCleanups(); self.setUp()
                action = self.by_kind(self.run_curator(mode))["condense"]
                self.assertEqual(action["status"], "pending")
                self.assertIn(said, action["verdict"]["why"])
                self.assertNotIn("review", [c["role"] for c in self.agent_calls()])

    def test_nothing_is_applied_when_the_log_cannot_be_written(self):
        log = self.server.decisions.path
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("garbage\n")
        with self.assertRaises(OSError):
            self.run_curator()
        self.assertIn("Repetition", (self.wiki / "Topics/Long/Long.md").read_text())
        self.assertTrue((self.wiki / "Topics/Duplicate/Duplicate.md").exists())

    def test_an_applied_action_can_be_taken_back(self):
        from memex.review import undo

        commit = self.by_kind(self.run_curator())["condense"]["landed"]
        self.assertNotIn("Repetition", (self.wiki / "Topics/Long/Long.md").read_text())
        self.assertIn("Undone", undo(self.server, commit))
        self.assertIn("Repetition", (self.wiki / "Topics/Long/Long.md").read_text())
        self.assertIn("undo", [d["action"] for d in self.server.decisions.decisions()])
        for bad in ("nothing", "--help", git(self.wiki, "rev-list", "--max-parents=0", "main")):
            self.assertNotIn("Undone", undo(self.server, bad))
        (self.wiki / "Topics/Long/Long.md").write_text("---\ntype: topic\n---\n\nAll different.\n")
        git(self.wiki, "commit", "-qam", "human")
        self.assertIn("changed since", undo(self.server, commit))
        self.assertIn("All different", (self.wiki / "Topics/Long/Long.md").read_text())

    def test_examine_applies_nothing(self):
        self.set(MEMEX_REVIEWER="0")
        from memex.pipeline import Server
        from memex.review import Reviews

        self.server = Server(self.config)
        self.reviews = Reviews(self.server)
        review = self.run_curator()
        self.assertEqual({a["status"] for a in review["actions"]}, {"pending"})
        head = git(self.wiki, "rev-parse", "main")
        shown = self.reviews.format(self.reviews.examine(self.reviews.pending(), save=False))
        self.assertIn("would apply it", shown)
        self.assertIn("leaves it to you", shown)
        self.assertEqual(git(self.wiki, "rev-parse", "main"), head)

    def test_the_reviewer_never_sees_the_reason(self):
        self.run_curator()
        logs = list((self.server_home / "logs/agent").glob("*review-*.log"))
        self.assertTrue(logs)
        for log in logs:
            self.assertNotIn("Repetitive page", log.read_text())

    def test_a_waiting_review_is_recalled_once_a_day_and_does_not_rerun(self):
        self.run_curator()
        with mock.patch("memex.review.notify") as notify:
            self.reviews.run()
            self.reviews.run()
        self.assertEqual(notify.call_count, 1)
        self.assertIn("expires in", notify.call_args[0][2])

    def test_reviews_of_an_older_version_are_moved_into_the_wiki(self):
        state = self.server_home / "state"
        (state / "reviews").mkdir(parents=True)
        (state / "reviews/20200101-0000.json").write_text(json.dumps({
            "id": "20200101-0000", "status": "rejected", "actions": [], "created": "2020-01-01T00:00:00Z"}))
        (state / "curator.json").write_text(json.dumps({"links_due": ["Topics/Long"]}))
        self.reviews.migrate()
        self.assertEqual(self.reviews.all()[0]["id"], "20200101-0000")
        self.assertFalse((state / "curator.json").exists())
        self.assertEqual(git(self.wiki, "status", "--porcelain"), "")
        self.assertTrue(re.search("curator", git(self.wiki, "log", "-1", "--format=%s")))


if __name__ == "__main__":
    unittest.main()
