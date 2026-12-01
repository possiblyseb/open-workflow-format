# Open Workflow Format (OWF)

**Version 0.1 (draft)**

OWF is a declarative format for repeatable agent workflows. A workflow is one Markdown file. It tells an AI agent which connector to use, what to ask, what goes in, what must come out, and how to know that the run succeeded.

OWF is a profile of the [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) (OKF) v0.3. A workflow is an OKF concept, and all OWF keys are `x-owf-*` extension keys, so a bundle with workflows is still a valid OKF bundle.

There is no engine, no server, and no account. The agent is the interpreter. OWF assumes that the MCP connectors, programs, and host capabilities that a workflow needs are already there, and it verifies this before a run.

## What a workflow looks like

```yaml
---
type: Workflow
title: Weekly ride summary
description: Summarizes one week of rides and drafts an email with the result.
status: stable
x-owf-version: "0.1"
x-owf-inputs:
  - { name: week_start, type: date, required: true }
  - { name: to, type: string, required: true }
x-owf-connectors:
  - id: strava
    tools: [list_activities]
  - id: mail
    match: [gmail, mail]
    tools: [{ name: create_draft, aliases: [draft_email] }]
x-owf-steps:
  - id: fetch
    tool: strava.list_activities
    args: { after: "${inputs.week_start}" }
    effect: read
    output_schema: /schemas/activities.schema.json
  - id: summarise
    prompt: { section: "Step: summarise" }
    input: "${steps.fetch.output}"
    output_schema: { type: object, required: [total_km, text] }
    checks:
      - assert: output.total_km == sum(pluck(steps.fetch.output, "distance_km"))
      - judge: The text mentions no ride that is not in the input.
  - id: draft
    tool: mail.create_draft
    args: { to: "${inputs.to}", body: "${steps.summarise.output.text}" }
    effect: write
    approval: required
    checks:
      - assert: exists(output.id)
---

# Step: summarise

Total the distance of the rides in the input. Write three sentences about the week.
Return `total_km` and `text`.
```

The complete file is [examples/demo/workflows/weekly-ride-summary.md](examples/demo/workflows/weekly-ride-summary.md).

## What the format gives you

| Need | How OWF does it |
| :---- | :---- |
| Chained steps | `x-owf-steps` runs in list order. `${steps.<id>.output}` passes data forward. `when`, `needs`, and `on_fail` control the path. |
| Connectors | `x-owf-connectors` names what the host must supply: MCP tools, programs, or host capabilities. A preflight matches them to the host before any step runs. |
| Known data conversions | `convert` steps run fixed conversions (CSV, JSON, YAML, JSON Lines, Markdown tables) with no model. |
| Knowing that it succeeded | Each step has an `output_schema` and `checks`. `x-owf-success` decides the run. A deterministic tool evaluates them, not the agent. |
| Light validation | `owf.py validate` checks a workflow before a run and gives findings that an agent can act on. |
| Flexible outputs | A step can call a connector tool, or it can be a prompt that produces a host-specific result: a slide deck, an artifact, an HTML page. |
| Safety | Each `write` step needs the approval of a person. `approval: auto` applies only to a workflow that a person has reviewed since its last change. |

## Quick start

You need Python 3.9 or later and PyYAML (`pip install pyyaml`).

```
# Validate the examples
python3 skills/owf/scripts/owf.py validate examples/demo

# Check the connectors against an example inventory
python3 skills/owf/scripts/owf.py preflight examples/demo --inventory examples/inventory.example.json

# Make your own bundle and first workflow
python3 skills/owf/scripts/owf.py init my-workflows
python3 skills/owf/scripts/owf.py new my-workflows first-note
python3 skills/owf/scripts/owf.py validate my-workflows
```

To run workflows, give your agent the `owf` skill. See [docs/SETUP.md](docs/SETUP.md).

## What is in this repository

| Path | Content |
| :---- | :---- |
| [SPEC.md](SPEC.md) | The specification. |
| [docs/SETUP.md](docs/SETUP.md) | The setup guide: install the skill, make a bundle, write, validate, and run a workflow. |
| [skills/owf/](skills/owf/) | The agent skill, with three modes: set up, validate, run. |
| [skills/owf/scripts/owf.py](skills/owf/scripts/owf.py) | The validator and run tool. One file. |
| [examples/demo/](examples/demo/) | An example bundle with two workflows. |
| [tests/](tests/) | Tests for the tool: `python3 -m unittest discover -s tests`. |

## How a run works

1. **Validate.** The tool checks the file. Errors stop the run.
2. **Preflight.** The agent lists what its host has. The tool matches each connector and writes the bindings.
3. **Start.** The tool checks the inputs and the lifecycle of the workflow, and creates a run record.
4. **Step.** The tool gives the next step with all references resolved. The agent does exactly that action and gives the output back. The tool checks the output against the schema and the `assert` checks. `convert` steps are done by the tool.
5. **Finish.** The tool decides if the run succeeded.

The agent does the work. The tool keeps the order, resolves the data, and decides pass or fail. Run records and bindings are in `.owf/` in the bundle, which OKF tools do not read.

## Relationship to other formats

- **OKF** is the base. OWF adds keys and does not change OKF.
- **Agent Skills** package instructions for an agent. OWF uses a skill as its runner.
- **MCP** connects tools. OWF says which tools to call and in which order.
- OWF is not a workflow engine. It has no triggers, no loops, and no parallel steps in v0.1. See SPEC.md §15.

## Status

This is a draft. Before 1.0, a minor version can contain breaking changes.

## License

Apache-2.0. See [LICENSE](LICENSE).
