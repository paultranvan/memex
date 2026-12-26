"""`memex server eval`: the scenarios run on a throw-away server, here with the fake agent."""
import json
import os
from pathlib import Path
from unittest import mock

from helpers import Sandbox, write_pages

from memex import evals, frontmatter, i18n
from memex.pages import parse_page

LIVING = "---\ntype: project\ntitle: Solitaire\nsummary: A card game.\n---\n\n# Solitaire\n\nScores are kept nowhere yet.\n"


def body(text: str) -> int:
    return len(parse_page("page.md", text).body)


def record(title: str, date: str) -> str:
    return f"---\ntype: decision\ntitle: {title}\ndate: {date}\nstatus: active\n---\n\n## Decision\n\n{title}.\n"


class Evals(Sandbox):
    init_server = False

    def setUp(self):
        super().setUp()
        self.scenarios = self.root / "scenarios"
        patch = mock.patch.object(evals, "SCENARIOS", self.scenarios)
        patch.start()
        self.addCleanup(patch.stop)

    def scenario(self, name: str, spec: dict, files: dict) -> None:
        write_pages(self.scenarios / "en" / name, {"scenario.json": json.dumps(spec), **files})

    def run_all(self, **options) -> list[dict]:
        return evals.run(self.config, "en", evals.available("en"), root=self.root / "homes", **options)

    def test_a_session_goes_through_the_real_pipeline_and_each_check_says_what_it_found(self):
        self.scenario("scores", {
            "title": "Where the scores live", "role": "archivist",
            "projects": {"github.com/me/solitaire": "Projects/Solitaire"},
            "sessions": [{"file": "session.md", "date": "2026-11-12T09:00:00Z", "project": "solitaire",
                          "remote": "github.com/me/solitaire", "title": "Scores"}],
            "checks": [
                {"outcome": "integrated"},
                {"items": "decision", "min": 1, "max": 1},
                {"new_pages": "Projects/Solitaire/Decisions", "max": 1},
                {"page": "Projects/Solitaire/Solitaire.md", "has": [["Server-side scores", "never written"]]},
                {"page": "Projects/Solitaire/Solitaire.md", "lacks": ["kept nowhere"]},
                {"page": "Projects/Solitaire/Solitaire.md", "grows_by_at_most": 10},
                {"page": "Projects/Solitaire/Solitaire.md", "section": "Decisions", "max": 12},
                {"page": "Projects/Solitaire/Decisions/2026-11-12 Server-side scores.md", "status": "active"},
                {"anywhere": ["stored on the SERVER", ["a sentence nobody wrote"]]},
            ],
        }, {
            "wiki/Projects/Solitaire/Solitaire.md": LIVING,
            "session.md": (
                "## User\n\nWe need to choose where to store the game scores, locally or on a server.\n\n"
                "## Assistant\n\nDECISION: Server-side scores | Scores are stored on the server. | Two devices, one table.\n"
            ),
        })
        keep = self.root / "kept"
        said = []
        [result] = self.run_all(keep=keep, say=said.append)
        self.assertEqual(said, ["scores …"])
        self.assertEqual([(c["ok"], c["found"]) for c in result["checks"]], [
            (True, "integrated"),
            (True, "1"),
            (True, "1: 2026-11-12 Server-side scores.md"),
            (True, "found"),
            (False, "still there: “kept nowhere”"),        # the fake archivist only adds
            (False, f"{body(LIVING):,} → {body((keep / 'scores/wiki/Projects/Solitaire/Solitaire.md').read_text()):,}"),
            (True, "1"),
            (True, "active"),
            (False, "missing: “a sentence nobody wrote”"),
        ])
        self.assertEqual((result["items"], result["pages"], result["attempts"]), ({"decision": 1}, {"new": 1, "changed": 1}, 1))
        self.assertFalse(evals.ok([result]))
        text = evals.report([result], "fake", "en", 1)
        self.assertIn("scores — Where the scores live\n  ✓ the session is integrated — integrated\n", text)
        self.assertIn("  ✗ Solitaire.md no longer says “kept nowhere” — still there: “kept nowhere”\n", text)
        self.assertIn("items: 1 decision · pages: 1 new, 1 changed · 1 integration attempt(s)", text)
        self.assertTrue(text.endswith("0 of 1 scenario(s) hold (6 of 9 checks)."))
        # What a person needs to see why: the items, the change, what the agent was told.
        self.assertEqual(json.loads((keep / "scores/items.json").read_text())[0]["title"], "Server-side scores")
        self.assertIn("+++ b/Projects/Solitaire/Decisions/2026-11-12 Server-side scores.md", (keep / "scores/changes.diff").read_text())
        self.assertTrue(list((keep / "scores/agent").glob("*-edit-*.log")))
        # Nothing of this machine's own server or host was created, and the throw-away ones are gone.
        self.assertFalse(self.server_home.exists() or self.data.exists())
        self.assertEqual(list((self.root / "homes").iterdir()), [])
        self.assertEqual(i18n.current().lang, "en")

    def test_the_curator_s_proposals_are_checked_and_a_retirement_is_tried_by_the_code(self):
        old, new = "Projects/Solitaire/Decisions/2026-11-12 Server-side scores.md", "Projects/Solitaire/Decisions/2026-11-14 Local scores.md"
        files = {
            "wiki/Projects/Solitaire/Solitaire.md": LIVING,
            f"wiki/{old}": record("Server-side scores", "2026-11-12"),
            f"wiki/{new}": record("Local scores", "2026-11-14"),
        }
        self.scenario("retire", {"title": "A record that no longer holds", "role": "curator", "checks": [
            {"action": "retire", "on": old, "to": "superseded", "replaced_by": new[:-3], "accepted": True},
            {"action": "retire", "on": new, "min": 0, "max": 0},
            {"action": "merge"},
        ]}, files)
        os.environ["FAKE_AGENT_MODE"] = "retire"
        [result] = self.run_all()
        self.assertEqual([c["ok"] for c in result["checks"]], [True, True, False])
        self.assertEqual([c["found"] for c in result["checks"]], [
            "retire 2026-11-12 Server-side scores.md", "none", "retire 2026-11-12 Server-side scores.md"])
        self.assertEqual(result["checks"][1]["expected"], "no `retire` proposed on 2026-11-14 Local scores.md")
        self.assertIn("    actions: retire · ", evals.report([result], "fake", "en", 1))
        self.assertEqual(result["actions"], ["retire"])
        # A retirement the code would refuse does not count as one it can write.
        os.environ["FAKE_AGENT_MODE"] = "retire_wrong"
        [result] = self.run_all()
        self.assertFalse(result["checks"][0]["ok"])
        self.assertIn("(the record said to replace it is older)", result["checks"][0]["found"])

    def test_several_runs_are_counted_check_by_check_and_an_agent_that_fails_is_one_failed_check(self):
        self.scenario("scores", {
            "title": "Where the scores live", "sessions": [{"file": "session.md", "date": "2026-11-12T09:00:00Z", "project": "solitaire"}],
            "checks": [{"outcome": "integrated"}, {"items": "decision", "max": 0}],
        }, {"session.md": "## User\n\nWe need to choose where to store the game scores.\n\n## Assistant\n\nDECISION: Server | On it. | One table.\n"})
        results = self.run_all(runs=2)
        self.assertEqual([r["run"] for r in results], [1, 2])
        text = evals.report(results, "fake", "en", 2)
        self.assertIn("  ✓ 2/2 the session is integrated — integrated\n  ✗ 0/2 `decision` items extracted: 0 at most — 1\n", text)
        os.environ["FAKE_AGENT_MODE"] = "fail_work"
        [result] = self.run_all()
        self.assertEqual([(c["expected"], c["ok"]) for c in result["checks"]], [("the agent does its work", False)])

    def test_the_command_lists_the_scenarios_and_refuses_one_it_does_not_know(self):
        import contextlib
        import io

        from memex.cli import main

        self.scenario("scores", {"title": "Where the scores live", "checks": []}, {})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["server", "eval", "--list", "--lang", "en"]), 0)
            self.assertEqual(main(["server", "eval", "nope", "--lang", "en"]), 2)
        self.assertEqual(out.getvalue(), "scores — Where the scores live\n")
        self.assertIn("no such scenario in `en`: nope", err.getvalue())


class Shipped(Sandbox):
    """The scenarios that come with memex: well formed, and the same in each language."""

    init_server = False
    KEYS = {"outcome", "items", "new_pages", "anywhere", "action", "page"}

    def test_every_scenario_can_be_read_and_exists_in_each_language(self):
        names = {lang: evals.available(lang) for lang in sorted(i18n.LOCALES)}
        self.assertTrue(names["en"])
        self.assertEqual(names["en"], names["fr"])
        shapes = {}
        for lang, found in names.items():
            loc = i18n.use(lang)
            for name in found:
                folder = evals.SCENARIOS / lang / name
                spec = json.loads((folder / "scenario.json").read_text(encoding="utf-8"))
                with self.subTest(lang=lang, scenario=name):
                    self.assertTrue(spec["title"] and spec["checks"])
                    self.assertIn(spec.get("role", "archivist"), ("archivist", "curator"))
                    for check in spec["checks"]:
                        self.assertEqual(len(self.KEYS & set(check)), 1, check)
                    for session in spec.get("sessions", []):
                        body = (folder / session["file"]).read_text(encoding="utf-8")
                        self.assertRegex(body, r"(?m)^## User$")
                        self.assertRegex(body, r"(?m)^## Assistant$")
                        self.assertIn(session["remote"], spec["projects"])
                    for target in spec.get("projects", {}).values():
                        self.assertTrue((folder / "wiki" / target / f"{Path(target).name}.md").is_file(), target)
                    for path in sorted((folder / "wiki").rglob("*.md")):
                        relative = path.relative_to(folder / "wiki").as_posix()
                        self.assertIn(relative.split("/")[0], loc.content_dirs)
                        page = parse_page(relative, path.read_text(encoding="utf-8"))
                        self.assertTrue(page.title and page.meta.get(i18n.K_TYPE) in loc.types.values(), relative)
                        if f"/{loc.decisions}/" in relative:
                            self.assertEqual(frontmatter.parse(path.read_text(encoding="utf-8"))[0].get(loc.k_status), loc.status("active"))
                    for check in spec["checks"]:       # a check on a page of the start wiki names a page that is there
                        for key in ("page", "on"):
                            if key in check and "grows_by_at_most" not in check:
                                known = (folder / "wiki" / check[key]).is_file()
                                self.assertTrue(known or "has" in check or "max_chars" in check, check[key])
                shapes.setdefault(name, []).append(
                    (spec.get("role", "archivist"), [sorted(set(c) - {"why"}) for c in spec["checks"]], len(spec.get("sessions", []))))
        for name, (first, *others) in shapes.items():
            for other in others:
                self.assertEqual(first, other, name)
