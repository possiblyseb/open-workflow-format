# Setup guide

This guide takes you from nothing to a workflow that your agent runs. It has seven parts.

1. [Requirements](#1-requirements)
2. [Install the skill](#2-install-the-skill)
3. [Create a bundle](#3-create-a-bundle)
4. [Write a workflow](#4-write-a-workflow)
5. [Validate it](#5-validate-it)
6. [Check the connectors](#6-check-the-connectors)
7. [Review it and run it](#7-review-it-and-run-it)

You can do parts 3 to 7 by hand, or ask your agent to do them with the skill: "Set up an OWF workflow that ...".

## 1. Requirements

- **Python 3.9 or later, and PyYAML**, where the agent runs commands: `pip install pyyaml`.
- **An agent host that loads Agent Skills** and can run a Python script.
- **Your connectors, already connected.** OWF does not install or connect anything. A workflow names the MCP servers, programs, and host capabilities that it needs, and the preflight confirms that they are there.

## 2. Install the skill

The skill is the directory `skills/owf/`. It contains `SKILL.md`, two reference files, and `scripts/owf.py`. Install it in one of these ways.

- **As a plugin.** This repository has plugin manifests in the same layout as the OKF repository. In a host with a plugin marketplace command, add the repository as a marketplace and install the `owf` plugin. In Claude Code: `/plugin marketplace add possiblyseb/open-workflow-format`, then `/plugin install owf@open-workflow-format`.
- **As a skill directory.** Copy `skills/owf/` to the skills directory of your host.
- **In the bundle.** Copy `skills/owf/` into your bundle repository. OKF ignores a `SKILL.md`, because it has no `type` (OKF §3.2).

To confirm, ask the agent: "Validate the OWF examples in `examples/demo`."

## 3. Create a bundle

A bundle is a directory of Markdown files with a root `index.md`. Keep it in git.

```
python3 skills/owf/scripts/owf.py init my-workflows --title "My workflows"
```

This creates:

```
my-workflows/
  index.md            # bundle metadata: okf_version, title, description, x-owf-version
  workflows/
    index.md          # the list of workflows
  schemas/            # JSON Schema files for outputs
  .gitignore          # ignores .owf/
```

If you already have an OKF bundle, do not run `init`. Add a `workflows/` directory to it.

## 4. Write a workflow

```
python3 skills/owf/scripts/owf.py new my-workflows weekly-report --title "Weekly report"
```

This creates `workflows/weekly-report.md` from a template that is valid as it is. Edit it. The short form of the format is [skills/owf/references/format.md](../skills/owf/references/format.md), and two complete examples are in [examples/demo/workflows/](../examples/demo/workflows/).

Work in this order:

1. **Describe it.** Write a `description` that says what the workflow does and when to use it.
2. **Declare the inputs** that change from run to run.
3. **Declare the connectors.** For an MCP server, list the tools that you use. Use the real tool names of your host, and add other names in `aliases` so that the workflow also works on a host that names the tool differently.
4. **Write the steps**, one action for each step:
   - `tool`: call a tool on an MCP connector.
   - `command`: run a program.
   - `convert`: a known conversion, with no model.
   - `prompt`: work that needs judgment, or a host-specific result such as a deck or a page.

   To do a step for each item of a list, add `for_each` to the step. Example: one Linear issue for each outcome of a meeting, in [meeting-outcomes-to-linear.md](../examples/demo/workflows/meeting-outcomes-to-linear.md).
5. **Say what success is.** Give each step an `output_schema` or an `assert`. Add `x-owf-success` for the whole run.
6. **Mark the writes.** A step that creates, changes, sends, or deletes something has `effect: write`. It then needs approval in each run.

## 5. Validate it

```
python3 skills/owf/scripts/owf.py validate my-workflows
```

```
.../workflows/weekly-report.md: valid (0 error(s), 2 warning(s)) [status: draft, trust: unverified]
  warning W131  status is 'draft': a runner confirms with the user before a run
  warning W133  trust tier is unverified: 'approval: auto' will not apply until a person verifies the workflow
```

- An **error** stops a run. Fix each one.
- A **warning** does not stop a run. Read each one: a warning such as `W111` shows a step that cannot tell if it succeeded.
- `--json` gives the findings in a form for agents. `--strict` makes warnings fail, which is useful in CI.

Each code and its fix is in [skills/owf/references/findings.md](../skills/owf/references/findings.md).

## 6. Check the connectors

The preflight needs an **inventory**: a JSON file that lists what the host has. The agent writes it from its own tool list. To see what a workflow needs, and the shape of the inventory:

```
python3 skills/owf/scripts/owf.py requirements my-workflows
```

Then:

```
python3 skills/owf/scripts/owf.py preflight my-workflows --inventory my-workflows/.owf/inventory.json
```

The preflight matches each connector to a server, a program, or a capability, and writes the result to `.owf/bindings.json`. It fails when a required connector or tool is missing. When two servers match one connector, choose one: `--bind mail=Gmail`.

Bindings are specific to one host, so `.owf/` is not committed. A second person, or a second host, runs the preflight again.

## 7. Review it and run it

**Dry run first.** Ask the agent: "Dry-run the weekly report workflow for the week of 2026-11-23." A dry run does all steps except the writes, and shows what each write would do.

**Review it.** When the workflow does what you want, mark it as reviewed in the frontmatter:

```yaml
status: stable
verified: { by: "human:<your id>", at: "2026-12-01T10:00:00Z" }
```

The time must be equal to or later than `generated.at`. When anyone changes the workflow later, they update `generated`, and the workflow is not human-reviewed again until you verify it again. This is the OKF trust rule (OKF §5.3). It means that an agent cannot change a workflow and keep your sign-off.

**Run it.** Ask the agent: "Run the weekly report workflow for the week of 2026-11-23." The agent validates, does the preflight, and then does the steps in order. Before each write step, it shows you the action and asks.

`approval: auto` on a write step removes that question, but only while the workflow is human-reviewed. Use it for writes that you are content to have happen without you.

**Read the result.** The agent reports the status of each step. The full record of the run is in `.owf/runs/<run id>.json`: the inputs, each output, and the result of each check.

## Schedules

OWF has no triggers. To run a workflow on a schedule, use the scheduling feature of your host, with an instruction such as: "Run the workflow `workflows/weekly-report.md` in the bundle `my-workflows` with the owf skill. Input: week_start is the last Monday."

In a scheduled run, nobody is there to approve. The run stops before the first write step that needs approval and reports that it waits. To let a scheduled run write, review the workflow and set `approval: auto` on that step.

## Use it in CI

```
pip install pyyaml
python3 skills/owf/scripts/owf.py validate my-workflows --strict
```

Exit status 0 means that all workflows are valid and have no warnings.

## Troubleshooting

| Problem | Cause and fix |
| :---- | :---- |
| `No workflow found` | No file has an `x-owf-version` key. Add `x-owf-version: "0.1"` to the frontmatter. |
| A path such as `/schemas/x.json` is not found | The tool did not find the bundle root. Add frontmatter to the root `index.md`, or use `--root <bundle-dir>`. |
| `E001` with a message about a mapping | A YAML value contains `: ` and is not quoted. Quote it. |
| The preflight says `ambiguous` | Two servers match. Run it again with `--bind <id>=<server name>`. |
| `the workflow file changed after the run started` | The file was edited during a run. Start a new run. |
| A step fails on a correct result | Read the `reason` in the result. The schema or the `assert` is too strict, or the tool returns a different shape than the workflow expects. Fix the workflow, not the output. |
