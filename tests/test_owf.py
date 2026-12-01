"""Tests for skills/owf/scripts/owf.py. Run: python3 -m unittest discover -s tests -v"""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "skills" / "owf" / "scripts" / "owf.py"
DEMO = REPO / "examples" / "demo"
INVENTORY = REPO / "examples" / "inventory.example.json"

spec = importlib.util.spec_from_file_location("owf", SCRIPT)
owf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owf)

BASE = """---
type: Workflow
title: Test
description: A test workflow. Use it in tests.
x-owf-version: "0.1"
x-owf-inputs:
  - { name: topic, type: string, required: true }
x-owf-connectors:
  - id: notes
    tools: [search, { name: create_note, aliases: [add_note] }]
x-owf-steps:
  - id: find
    tool: notes.search
    args: { query: "${inputs.topic}" }
    effect: read
    output_schema: { type: array }
  - id: write
    tool: notes.create_note
    args: { text: "${steps.find.output[0].title}" }
    effect: write
    checks:
      - assert: exists(output.id)
---

# Step: think

Think about it.
"""


def run(*args, cwd=None):
    proc = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, cwd=cwd)
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = None
    return proc.returncode, data, proc.stdout + proc.stderr


class Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "bundle"
        shutil.copytree(DEMO, self.root, ignore=shutil.ignore_patterns(".owf"))

    def write(self, text, name="t.md"):
        path = self.root / "workflows" / name
        path.write_text(text, encoding="utf-8")
        return path

    def codes(self, text):
        code, data, _ = run("validate", self.write(text), "--json")
        return code, {f["code"] for f in data["workflows"][0]["findings"]}

    def preflight(self, *extra):
        return run("preflight", self.root, "--inventory", INVENTORY, *extra)


class TestValidate(Bundle):
    def test_examples_are_valid(self):
        code, data, out = run("validate", self.root, "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(data["workflows"]), 3)
        self.assertTrue(all(w["valid"] for w in data["workflows"]))

    def test_base_is_valid(self):
        code, found = self.codes(BASE)
        self.assertEqual(code, 0, found)

    def test_errors(self):
        cases = {
            "E001": BASE.replace("---\ntype", "type", 1),
            "E002": BASE.replace('x-owf-version: "0.1"', 'x-owf-version: "9.9"'),
            "E003": BASE.replace("type: Workflow\n", ""),
            "E010": BASE.replace("type: string, required: true", "type: text"),
            "E020": BASE.replace("    tools: [search, { name: create_note, aliases: [add_note] }]\n", ""),
            "E030": BASE.replace("id: find", "id: Find-It"),
            "E031": BASE.replace("    effect: write\n", "    effect: write\n    prompt: also this\n"),
            "E032": BASE.replace("tool: notes.search", "tool: notes.delete_everything"),
            "E033": BASE.replace("    effect: read\n", ""),
            "E034": BASE.replace("x-owf-steps:\n", "x-owf-steps:\n  - id: p\n    prompt: { section: Nowhere }\n"),
            "E035": BASE.replace("    effect: write\n", "    effect: write\n    for_each: all of them\n"),
            "E040": BASE.replace("${inputs.topic}", "${inputs.nope}"),
            "E041": BASE.replace("    effect: read\n", "    effect: read\n    needs: [write]\n"),
            "E050": BASE.replace("exists(output.id)", "launch(output.id)"),
            "E051": BASE.replace("      - assert: exists(output.id)\n", "      - message: nothing\n"),
            "E052": BASE.replace("{ type: array }", "{ type: list }"),
        }
        for want, text in cases.items():
            with self.subTest(code=want):
                code, found = self.codes(text)
                self.assertEqual(code, 1)
                self.assertIn(want, found)

    def test_more_errors(self):
        cases = {
            "E001": BASE.replace("title: Test\n", "title: Test\ntitle: Again\n"),
            "E033": BASE.replace("    effect: write\n", "    effect: write\n    retries: 2\n"),
            "E040": BASE.replace("${steps.find.output[0].title}", "${steps.write.output}"),
            "E050": BASE.replace("exists(output.id)", "exists(steps.later.output)"),
            "E052": BASE.replace("{ type: array }", "/schemas/missing.json"),
            "E035": BASE.replace("    effect: write\n", '    effect: write\n    for_each: "${steps.find.output}"\n    max_items: 500\n'),
        }
        for want, text in cases.items():
            with self.subTest(code=want):
                code, found = self.codes(text)
                self.assertEqual(code, 1)
                self.assertIn(want, found)

    def test_item_is_only_defined_inside_for_each(self):
        outside = BASE.replace("${steps.find.output[0].title}", "${item.title}")
        self.assertIn("E040", self.codes(outside)[1])
        inside = outside.replace("    effect: write\n", '    effect: write\n    for_each: "${steps.find.output}"\n')
        inside = inside.replace("exists(output.id)", "exists(output.id) and index >= 0 and exists(item.title)")
        self.assertEqual(self.codes(inside)[0], 0)
        self.assertIn("E040", self.codes(inside.replace("${item.title}", "${index.title}"))[1])
        self.assertIn("E050", self.codes(BASE.replace("exists(output.id)", "exists(item.title)"))[1])

    def test_fallback_cycle(self):
        text = BASE.replace("x-owf-connectors:\n", "x-owf-connectors:\n  - { id: a, kind: host, capability: A., fallback: b }\n"
                                                   "  - { id: b, kind: host, capability: B., fallback: a }\n")
        self.assertIn("E020", self.codes(text)[1])

    def test_strict_fails_on_warnings(self):
        code, _, _ = run("validate", self.root / "workflows" / "release-notes.md", "--strict")
        self.assertEqual(code, 1)

    def test_not_a_workflow(self):
        path = self.root / "workflows" / "plain.md"
        path.write_text("---\ntype: Playbook\n---\nText.\n")
        code, data, _ = run("validate", path, "--json")
        self.assertEqual(code, 1)
        self.assertEqual(data["workflows"][0]["findings"][0]["code"], "E002")
        code, data, _ = run("validate", self.root, "--json")
        self.assertEqual((code, len(data["workflows"])), (0, 3))


class TestPreflight(Bundle):
    def test_pass_with_fallback(self):
        code, data, out = self.preflight()
        self.assertEqual(code, 0, out)
        self.assertFalse(data["connectors"]["page"]["available"])
        self.assertEqual(data["connectors"]["mail"]["server"], "Gmail")
        self.assertTrue((self.root / ".owf" / "bindings.json").is_file())

    def test_missing_tool_and_alias(self):
        inv = json.loads(INVENTORY.read_text())
        inv["servers"][1]["tools"] = ["draft_email"]
        inv["servers"][0]["tools"] = ["get_gear"]
        path = self.tmp / "inv.json"
        path.write_text(json.dumps(inv))
        code, data, _ = run("preflight", self.root, "--inventory", path)
        self.assertEqual(code, 1)
        self.assertEqual(data["connectors"]["mail"]["tools"], {"create_draft": "draft_email"})
        self.assertFalse(data["connectors"]["strava"]["available"])

    def test_ambiguous_then_pinned(self):
        inv = json.loads(INVENTORY.read_text())
        # A name that only contains a match string does not compete with an exact match.
        inv["servers"].append({"name": "Fastmail", "tools": ["create_draft"]})
        path = self.tmp / "inv.json"
        path.write_text(json.dumps(inv))
        code, data, _ = run("preflight", self.root, "--inventory", path)
        self.assertEqual((code, data["connectors"]["mail"]["server"]), (0, "Gmail"))
        # Two exact matches are ambiguous until a person pins one.
        inv["servers"].append({"name": "Mail", "tools": ["create_draft"]})
        path.write_text(json.dumps(inv))
        code, data, _ = run("preflight", self.root, "--inventory", path)
        self.assertEqual(code, 1)
        self.assertIn("ambiguous", data["connectors"]["mail"]["reason"])
        code, data, _ = run("preflight", self.root, "--inventory", path, "--bind", "mail=Mail")
        self.assertEqual(code, 0)
        self.assertEqual(data["connectors"]["mail"]["server"], "Mail")


RIDES = [{"name": "Loop", "distance_km": 42.5}, {"name": "Hills", "distance_km": 0.1}, {"name": "Commute", "distance_km": 0.2}]
SUMMARY = {"total_km": 42.8, "text": "A steady week with one long ride on Saturday."}
JUDGE = json.dumps([{"ok": True, "reason": "Only listed rides."}])


class TestRun(Bundle):
    def start(self, *extra):
        self.assertEqual(self.preflight()[0], 0)
        code, data, out = run("start", self.root / "workflows" / "weekly-ride-summary.md",
                              "--input", "week_start=2026-11-23", "--input", "to=a@example.com", *extra)
        self.assertEqual(code, 0, out)
        return data["run"], data

    def test_needs_preflight(self):
        code, data, _ = run("start", self.root / "workflows" / "weekly-ride-summary.md",
                            "--input", "week_start=2026-11-23", "--input", "to=a@example.com")
        self.assertEqual(code, 1)
        self.assertIn("preflight", data["reason"])

    def test_bad_inputs(self):
        self.preflight()
        wf = self.root / "workflows" / "weekly-ride-summary.md"
        for args in (["--input", "week_start=23/11/2026", "--input", "to=x"], ["--input", "to=x"],
                     ["--input", "week_start=2026-11-23", "--input", "to=x", "--input", "extra=1"]):
            code, data, _ = run("start", wf, *args)
            self.assertEqual(code, 1)
            self.assertTrue(data["problems"])

    def test_happy_path(self):
        rp, data = self.start()
        self.assertEqual(data["next"]["step"], "fetch")
        self.assertEqual(data["next"]["action"]["args"], {"after": "2026-11-23"})
        code, data, _ = run("record", rp, "fetch", "--output", json.dumps(RIDES))
        self.assertEqual(code, 0)
        self.assertEqual(data["steps"]["table"]["status"], "passed")
        code, data, _ = run("record", rp, "summarise", "--output", json.dumps(SUMMARY), "--judge", JUDGE)
        self.assertEqual(code, 0)
        nxt = data["next"]
        self.assertEqual((nxt["step"], nxt["approval"]), ("draft", "required"))
        self.assertEqual(nxt["action"]["server"], "Gmail")
        self.assertIn("| Loop | 42.5 |", nxt["action"]["args"]["body"])
        self.assertEqual(nxt["action"]["args"]["subject"], "Rides, week of 2026-11-23")
        code, data, _ = run("record", rp, "draft", "--output", '{"id": "d1"}')
        self.assertEqual((code, data["recorded"]), (1, False))
        code, data, _ = run("record", rp, "draft", "--output", '{"id": "d1"}', "--approved-by", "agent")
        self.assertEqual(code, 1)
        code, data, _ = run("record", rp, "draft", "--output", '{"id": "d1"}', "--approved-by", "human:alex")
        self.assertEqual((code, data["done"]), (0, True))
        code, data, _ = run("finish", rp)
        self.assertEqual((code, data["status"]), (0, "succeeded"))
        record = json.loads(Path(rp).read_text())
        self.assertEqual(record["steps"]["draft"]["approved_by"], "human:alex")
        self.assertEqual(record["trust_tier"], "human-reviewed")

    def test_retry_then_fail_stops_the_run(self):
        rp, _ = self.start()
        code, data, _ = run("record", rp, "fetch", "--output", "[]")
        self.assertEqual((code, data["result"]), (1, "retry"))
        code, data, _ = run("record", rp, "fetch", "--error", "timeout")
        self.assertEqual((code, data["result"], data["halted_by"]), (1, "failed", "fetch"))
        code, data, _ = run("finish", rp)
        self.assertEqual((code, data["status"]), (1, "failed"))
        self.assertEqual(data["steps"]["draft"]["status"], "skipped")

    def test_wrong_total_is_caught(self):
        rp, _ = self.start()
        run("record", rp, "fetch", "--output", json.dumps(RIDES))
        code, data, _ = run("record", rp, "summarise", "--output", json.dumps(dict(SUMMARY, total_km=50)), "--judge", JUDGE)
        self.assertEqual((code, data["result"]), (1, "failed"))
        self.assertIn("does not agree", data["reason"])

    def test_judge_verdict_is_required_and_can_fail(self):
        rp, _ = self.start()
        run("record", rp, "fetch", "--output", json.dumps(RIDES))
        code, _, out = run("record", rp, "summarise", "--output", json.dumps(SUMMARY))
        self.assertEqual(code, 2)
        self.assertIn("judge", out)
        code, data, _ = run("record", rp, "summarise", "--output", json.dumps(SUMMARY),
                            "--judge", '[{"ok": false, "reason": "Mentions a ride that is not there."}]')
        self.assertEqual((code, data["result"]), (1, "failed"))

    def test_steps_run_in_order(self):
        rp, _ = self.start()
        code, _, out = run("record", rp, "draft", "--output", "{}")
        self.assertEqual(code, 2)
        self.assertIn("not the current step", out)

    def test_dry_run_skips_writes_and_shows_them(self):
        rp, _ = self.start("--dry-run")
        run("record", rp, "fetch", "--output", json.dumps(RIDES))
        code, data, _ = run("record", rp, "summarise", "--output", json.dumps(SUMMARY), "--judge", JUDGE)
        self.assertTrue(data["done"])
        self.assertEqual(data["steps"]["draft"]["status"], "skipped")
        self.assertEqual(data["steps"]["draft"]["preview"]["args"]["to"], "a@example.com")

    def test_changed_workflow_stops_the_run(self):
        rp, _ = self.start()
        wf = self.root / "workflows" / "weekly-ride-summary.md"
        wf.write_text(wf.read_text().replace("Monday review", "Tuesday review"))
        code, _, out = run("next", rp)
        self.assertEqual(code, 1)
        self.assertIn("changed", out)

    def test_auto_approval_needs_human_review(self):
        wf = self.root / "workflows" / "weekly-ride-summary.md"
        wf.write_text(wf.read_text().replace("approval: required", "approval: auto"))
        rp, _ = self.start()
        run("record", rp, "fetch", "--output", json.dumps(RIDES))
        _, data, _ = run("record", rp, "summarise", "--output", json.dumps(SUMMARY), "--judge", JUDGE)
        self.assertEqual(data["next"]["approval"], "not needed")
        # An agent edit after the review makes the verification not current: auto no longer applies.
        wf.write_text(wf.read_text().replace('at: "2026-11-30T09:00:00Z" }', 'at: "2026-12-01T09:00:00Z" }', 1))
        rp, _ = self.start()
        run("record", rp, "fetch", "--output", json.dumps(RIDES))
        _, data, _ = run("record", rp, "summarise", "--output", json.dumps(SUMMARY), "--judge", JUDGE)
        self.assertEqual(data["next"]["approval"], "required")

    def test_command_step_quotes_values_and_host_fallback(self):
        self.preflight()
        wf = self.root / "workflows" / "release-notes.md"
        wf.write_text(wf.read_text().replace("type: date, required: true", "type: string, required: true"))
        code, data, out = run("start", wf, "--input", "since=2026-01-01; rm -rf /")
        self.assertEqual(code, 0, out)
        self.assertTrue(data["notices"])
        self.assertEqual(data["next"]["action"]["command"], "git log --since='2026-01-01; rm -rf /' --pretty=format:%s")
        rp = data["run"]
        code, data, _ = run("record", rp, "log", "--output-text", "Add export\n\nFix crash on start\n")
        self.assertEqual(data["steps"]["commits"]["status"], "passed")
        groups = {"groups": [{"heading": "Added", "count": 1, "items": ["Adds export."]},
                             {"heading": "Fixed", "count": 1, "items": ["Fixes a crash on start."]}]}
        code, data, _ = run("record", rp, "group", "--output", json.dumps(groups), "--judge", JUDGE)
        self.assertEqual(code, 0)
        host = data["next"]["action"]["host"]
        self.assertEqual((host["connector"], host["fallback_for"]), ("note", "page"))
        self.assertIn("for the product", data["next"]["action"]["prompt"])

    def test_deprecated_needs_explicit_flag(self):
        self.preflight()
        wf = self.root / "workflows" / "weekly-ride-summary.md"
        wf.write_text(wf.read_text().replace("status: stable", "status: deprecated"))
        args = ["start", wf, "--input", "week_start=2026-11-23", "--input", "to=a@example.com"]
        self.assertEqual(run(*args)[0], 1)
        self.assertEqual(run(*args, "--allow-deprecated")[0], 0)


BRANCH = """---
type: Workflow
description: Tries a primary path, and uses a second path when the first fails. Use it in tests.
x-owf-version: "0.1"
x-owf-steps:
  - id: primary
    prompt: Do the first thing.
    on_fail: continue
    output_schema: { type: object, required: [ok] }
  - id: backup
    prompt: Do the second thing.
    when: steps.primary.status == "failed"
    output_schema: { type: string, minLength: 1 }
  - id: polish
    prompt: Improve the result of the first thing.
    input: "${steps.primary.output}"
    output_schema: { type: string }
  - id: tidy
    convert: text-to-lines
    input: "${steps.backup.output}"
x-owf-success:
  - assert: steps.primary.status == "passed" or steps.tidy.status == "passed"
  - judge: The result answers the request.
---
"""


class TestBranching(Bundle):
    def test_failure_path_with_continue_when_and_success_judge(self):
        wf = self.write(BRANCH, "branch.md")
        self.assertEqual(run("validate", wf)[0], 0)
        code, data, out = run("start", wf)
        self.assertEqual(code, 0, out)
        rp = data["run"]
        code, data, _ = run("record", rp, "primary", "--error", "no luck")
        self.assertEqual((data["result"], data["done"], data["next"]["step"]), ("failed", False, "backup"))
        code, data, _ = run("record", rp, "backup", "--output-text", "one\ntwo")
        self.assertEqual(data["steps"]["polish"]["status"], "skipped")
        self.assertEqual(data["steps"]["tidy"]["status"], "passed")
        self.assertTrue(data["done"])
        self.assertEqual(run("finish", rp)[0], 2)  # the success judge needs a verdict
        code, data, _ = run("finish", rp, "--judge", '[{"ok": true, "reason": "It does."}]')
        self.assertEqual((code, data["status"]), (0, "succeeded"))

    def test_primary_path_skips_the_backup(self):
        wf = self.write(BRANCH, "branch.md")
        rp = run("start", wf)[1]["run"]
        code, data, _ = run("record", rp, "primary", "--output", '{"ok": true}')
        self.assertEqual((data["steps"]["backup"]["status"], data["next"]["step"]), ("skipped", "polish"))
        code, data, _ = run("record", rp, "polish", "--output-text", "better")
        self.assertEqual(data["steps"]["tidy"]["status"], "skipped")
        code, data, _ = run("finish", rp, "--judge", '[{"ok": false, "reason": "It does not."}]')
        self.assertEqual((code, data["status"]), (1, "failed"))


OUTCOMES = {"outcomes": [
    {"title": "Ship the export fix", "detail": "The CSV export drops rows over ten thousand lines.", "owner": "Mia",
     "quote": "Mia: I will ship the export fix this week."},
    {"title": "Move the launch to March", "detail": "The team agreed that the launch moves by four weeks.", "owner": "",
     "quote": "So we all agree, the launch moves to March."},
    {"title": "Write the pricing page", "detail": "Marketing needs the new pricing page before the launch.",
     "owner": "Tom", "quote": "Tom: the pricing page is mine."},
]}
LOOP = """---
type: Workflow
description: Repeats steps over a list. Use it in tests.
x-owf-version: "0.1"
x-owf-inputs:
  - { name: rows, type: array, required: true }
x-owf-steps:
  - id: tables
    convert: json-to-markdown-table
    for_each: "${inputs.rows}"
    input: "${item}"
    checks:
      - assert: len(output) > 0
  - id: notes
    prompt: "Describe table ${index}: ${steps.tables.output[0]}"
    for_each: "${steps.tables.output}"
    max_items: 2
    input: "${item}"
    retries: 1
    output_schema: { type: string, minLength: 3 }
x-owf-success:
  - assert: len(steps.notes.output) == len(inputs.rows)
---
"""


class TestForEach(Bundle):
    def start_meeting(self, *extra):
        self.assertEqual(self.preflight()[0], 0)
        wf = self.root / "workflows" / "meeting-outcomes-to-linear.md"
        code, data, out = run("start", wf, "--input", "recording_id=rec_42", "--input", "team=Product", *extra)
        self.assertEqual(code, 0, out)
        rp = data["run"]
        self.assertEqual(data["next"]["action"]["args"], {"recording_id": "rec_42"})
        self.assertEqual(run("record", rp, "transcript", "--output-text", "Mia: I will ship the export fix.")[0], 0)
        return rp

    def test_one_issue_for_each_outcome(self):
        rp = self.start_meeting()
        code, data, out = run("record", rp, "outcomes", "--output", json.dumps(OUTCOMES), "--judge", JUDGE)
        self.assertEqual(code, 0, out)
        nxt = data["next"]
        self.assertEqual((nxt["step"], nxt["approval"], nxt["iteration"]["index"], nxt["iteration"]["total"]),
                         ("issues", "required", 0, 3))
        self.assertEqual([a["args"]["title"] for a in nxt["batch"]],
                         ["Ship the export fix", "Move the launch to March", "Write the pricing page"])
        self.assertEqual(nxt["action"]["args"]["team"], "Product")
        self.assertIn('Owner: Mia\nFrom the meeting: "Mia: I will ship', nxt["action"]["args"]["description"])
        self.assertEqual(run("record", rp, "issues", "--output", '{"id": "PRO-1"}')[0], 1)  # no approval
        for i in range(3):
            code, data, out = run("record", rp, "issues", "--output", json.dumps({"id": f"PRO-{i + 1}"}),
                                  "--approved-by", "human:alex")
            self.assertEqual((code, data["iteration"]), (0, {"index": i, "total": 3}), out)
            if i < 2:
                self.assertEqual(data["next"]["iteration"]["index"], i + 1)
                self.assertEqual(data["steps"]["issues"], {"status": "pending", "items_done": f"{i + 1}/3"})
        self.assertTrue(data["done"])
        code, data, _ = run("finish", rp)
        self.assertEqual((code, data["status"]), (0, "succeeded"))
        record = json.loads(Path(rp).read_text())
        self.assertEqual(record["steps"]["issues"]["output"], [{"id": "PRO-1"}, {"id": "PRO-2"}, {"id": "PRO-3"}])
        self.assertEqual(len(record["steps"]["issues"]["iterations"]), 3)

    def test_a_failed_item_stops_the_step_and_keeps_what_was_done(self):
        rp = self.start_meeting()
        run("record", rp, "outcomes", "--output", json.dumps(OUTCOMES), "--judge", JUDGE)
        run("record", rp, "issues", "--output", '{"id": "PRO-1"}', "--approved-by", "human:alex")
        code, data, _ = run("record", rp, "issues", "--output", '{"error": "rate limit"}', "--approved-by", "human:alex")
        self.assertEqual((code, data["result"], data["halted_by"]), (1, "failed", "issues"))
        self.assertIn("item 1:", data["reason"])
        code, data, _ = run("finish", rp)
        self.assertEqual((code, data["status"]), (1, "failed"))
        record = json.loads(Path(rp).read_text())
        self.assertEqual(record["steps"]["issues"]["output"], [{"id": "PRO-1"}])
        self.assertEqual(record["steps"]["issues"]["failed_item"]["index"], 1)

    def test_no_outcomes_is_a_success_with_no_issues(self):
        rp = self.start_meeting()
        code, data, _ = run("record", rp, "outcomes", "--output", '{"outcomes": []}', "--judge", JUDGE)
        self.assertEqual((data["done"], data["steps"]["issues"]["status"]), (True, "passed"))
        self.assertEqual(run("finish", rp)[1]["status"], "succeeded")

    def test_dry_run_previews_every_item(self):
        rp = self.start_meeting("--dry-run")
        code, data, _ = run("record", rp, "outcomes", "--output", json.dumps(OUTCOMES), "--judge", JUDGE)
        self.assertTrue(data["done"])
        self.assertEqual(data["steps"]["issues"]["status"], "skipped")
        self.assertEqual(len(data["steps"]["issues"]["preview"]), 3)

    def test_an_item_without_a_used_key_fails_before_any_write(self):
        rp = self.start_meeting()
        broken = json.loads(json.dumps(OUTCOMES))
        del broken["outcomes"][2]["owner"]
        wf = self.root / "workflows" / "meeting-outcomes-to-linear.md"
        self.assertIn("required: [title, detail, owner, quote]", wf.read_text())
        code, data, _ = run("record", rp, "outcomes", "--output", json.dumps(broken), "--judge", JUDGE)
        self.assertEqual((code, data["result"]), (1, "failed"))  # the schema catches it first
        self.assertEqual(data["steps"]["issues"]["status"], "pending")

    def test_convert_loop_item_retry_and_max_items(self):
        wf = self.write(LOOP, "loop.md")
        self.assertEqual(run("validate", wf)[0], 0)
        rows = [[{"a": 1}], [{"b": 2}]]
        code, data, out = run("start", wf, "--inputs", json.dumps({"rows": rows}))
        self.assertEqual(code, 0, out)
        rp = data["run"]
        self.assertEqual(data["steps"]["tables"]["status"], "passed")
        self.assertEqual(data["next"]["action"]["prompt"], "Describe table 0: | a |\n| --- |\n| 1 |")
        self.assertEqual(data["next"]["action"]["input"], "| a |\n| --- |\n| 1 |")
        code, data, _ = run("record", rp, "notes", "--output-text", "x")
        self.assertEqual((data["result"], data["next"]["iteration"]["index"], data["next"]["attempt"]), ("retry", 0, 2))
        run("record", rp, "notes", "--output-text", "first")
        code, data, _ = run("record", rp, "notes", "--output-text", "second")
        self.assertTrue(data["done"])
        self.assertEqual(run("finish", rp)[1]["status"], "succeeded")
        self.assertEqual(json.loads(Path(rp).read_text())["steps"]["notes"]["output"], ["first", "second"])
        # Three items are more than max_items: 2. Nothing runs.
        code, data, _ = run("start", wf, "--inputs", json.dumps({"rows": rows + [[{"c": 3}]]}))
        self.assertEqual((data["done"], data["halted_by"]), (True, "notes"))
        self.assertIn("max_items is 2", data["steps"]["notes"]["reason"])


class TestSetup(unittest.TestCase):
    def test_init_and_new_give_a_valid_workflow(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        root = tmp / "my-flows"
        self.assertEqual(run("init", root)[0], 0)
        self.assertEqual(run("init", root)[1]["created"], [])
        code, data, _ = run("new", root, "first-note")
        self.assertEqual(code, 0)
        self.assertEqual(run("new", root, "first-note")[0], 1)
        code, data, out = run("validate", root, "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(data["workflows"][0]["errors"], 0)
        code, data, out = run("start", root / "workflows" / "first-note.md", "--input", "topic=tides")
        self.assertEqual(code, 0, out)
        self.assertEqual(data["next"]["action"]["input"], "tides")
        self.assertIn(".owf/", (root / ".gitignore").read_text())


class TestExpressions(unittest.TestCase):
    CTX = {"output": {"id": "x1", "n": 3, "items": [{"k": 1}, {"k": 2.5}], "name": "Road Ride", "none": None},
           "inputs": {"unit": "km"}, "steps": {"a": {"status": "passed", "output": [1, 2]}}, "run": {"id": "r"}}

    def ev(self, src):
        return owf.eval_expr(src, self.CTX)

    def test_true(self):
        for src in ("output.n == 3", "output.n > 2 and output.n <= 3", 'output.id != "x2"', "exists(output.id)",
                    "not exists(output.missing.deeper)", "not exists(output.none)", "len(output.items) == 2",
                    'sum(pluck(output.items, "k")) == 3.5', 'matches(output.name, "^Road")',
                    'contains(lower(output.name), "ride")', 'inputs.unit in ["km", "mi"]',
                    'type_of(output.items) == "array"', "output.items[1].k == 2.5", "output.items[-1].k > 2",
                    'steps.a.status == "passed" and max(steps.a.output) == 2', "0.1 + 0.2 == 0.3",
                    'output["id"] == "x1"', "true and not false and null == null", "(output.n - 1) * 2 == 4"):
            with self.subTest(src=src):
                self.assertTrue(self.ev(src))

    def test_false(self):
        for src in ("output.missing == 1", "output.missing != 1", "output.items[9].k == 1", "output.n == true",
                    'steps.b.status == "passed"'):
            with self.subTest(src=src):
                self.assertFalse(self.ev(src))

    def test_errors(self):
        for src in ("len(output.missing) > 0", 'output.n < "3"', "output.n / 0 == 1", 'pluck(output.items, "zz")',
                    "__import__('os')", "output.n ** 2", "[x for x in output.items]", "lambda: 1", "output.n = 3",
                    "open('f')", "len(output.items, 2)", "unknown_name == 1"):
            with self.subTest(src=src):
                with self.assertRaises(owf.ExprError):
                    self.ev(src)

    def test_paths_only_read_data(self):
        # A path is a key lookup in JSON data. It never reaches a Python attribute.
        self.assertIs(self.ev("output.__class__"), owf.MISSING)
        self.assertIs(self.ev("output.items.append"), owf.MISSING)

    def test_references(self):
        ctx = {"inputs": {"q": "a b"}, "steps": {"s": {"status": "passed", "output": {"list": [1, 2]}}}, "run": {}}
        self.assertEqual(owf.resolve("${steps.s.output.list}", ctx), [1, 2])
        self.assertEqual(owf.resolve("n=${steps.s.output.list} $${x}", ctx), "n=[1, 2] ${x}")
        self.assertEqual(owf.resolve("grep ${inputs.q}", ctx, quote=True), "grep 'a b'")
        with self.assertRaises(owf.ResolveError):
            owf.resolve("${steps.s.output.nope}", ctx)


class TestConversions(unittest.TestCase):
    def test_round_trips(self):
        rows = [{"a": "1", "b": "x,y"}, {"a": "2", "b": ""}]
        self.assertEqual(owf.run_conversion("csv-to-json", owf.run_conversion("json-to-csv", rows, {}), {}), rows)
        self.assertEqual(owf.run_conversion("jsonl-to-json", owf.run_conversion("json-to-jsonl", rows, {}), {}), rows)
        self.assertEqual(owf.run_conversion("yaml-to-json", owf.run_conversion("json-to-yaml", rows, {}), {}), rows)
        self.assertEqual(owf.run_conversion("text-to-lines", " a \n\n b\n", {}), ["a", "b"])
        table = owf.run_conversion("json-to-markdown-table", [{"n": "a|b", "v": 1.5}], {"columns": ["n", "v"]})
        self.assertEqual(table, "| n | v |\n| --- | --- |\n| a\\|b | 1.5 |")
        with self.assertRaises(owf.ConvertError):
            owf.run_conversion("json-to-csv", "not rows", {})


if __name__ == "__main__":
    unittest.main()
