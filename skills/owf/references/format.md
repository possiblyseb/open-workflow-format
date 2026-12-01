# OWF v0.1 in short

The full rules are in `SPEC.md` in the OWF repository. This file is the short form for authors.

## A workflow file

```
---
type: Workflow
title: <display name>
description: <one sentence: what it does and when to use it>
status: draft                              # draft | stable | deprecated
generated: { by: "<actor>", at: "<RFC 3339 time>" }
verified: { by: "human:<id>", at: "<RFC 3339 time>" }   # only after a person reviewed it
x-owf-version: "0.1"
x-owf-inputs: [ ... ]
x-owf-connectors: [ ... ]
x-owf-steps: [ ... ]
x-owf-success: [ ... ]
---

# Step: <id>

<the prompt of a prompt step>
```

The file is in a bundle: a directory with a root `index.md`. It cannot be named `index.md` or `log.md`.

Quote YAML strings that look like other types: `"0.1"`, `"2026-11-23"`, `"yes"`, `"no"`, `"on"`, `"off"`.

## Inputs

```
x-owf-inputs:
  - { name: week_start, type: date, required: true, description: Monday of the week. }
  - { name: unit, type: string, default: km, enum: [km, mi] }
```

Types: `string`, `integer`, `number`, `boolean`, `date`, `timestamp`, `object`, `array`.

## Connectors

```
x-owf-connectors:
  - id: strava                 # kind: mcp is the default
    match: [strava]            # names that identify the server; the default is the id
    tools:
      - list_activities
      - { name: get_activity, aliases: [get_activity_detail], args: [id] }
  - id: git
    kind: cli
    command: git               # the default is the id
  - id: deck
    kind: host
    capability: Create a slide deck that the user can open.
    optional: true             # when it is missing, steps that use it are skipped
    fallback: note             # or use this host connector in its place
  - id: note
    kind: host
    capability: Write a Markdown file to the working folder.
```

Ids match `^[a-z][a-z0-9_]*$`.

## Steps

Each step has an `id` and exactly one action key.

```
  - id: fetch                                   # a tool on an MCP connector
    tool: strava.list_activities
    args: { after: "${inputs.week_start}" }
    effect: read

  - id: log                                     # a program
    command: git log --since=${inputs.since} --pretty=format:%s
    connector: git
    effect: read

  - id: rows                                    # a known conversion; no model
    convert: csv-to-json
    input: "${steps.export.output}"

  - id: summarise                               # work that needs judgment
    prompt: { section: "Step: summarise" }      # or an inline string
    input: "${steps.fetch.output}"

  - id: publish                                 # a host-specific result
    prompt: Make a deck with one slide for each group in the input.
    input: "${steps.group.output}"
    connector: deck
    effect: write
```

Repeat a step for each item of a list with `for_each`:

```
  - id: issues
    tool: linear.create_issue
    for_each: "${steps.outcomes.output.outcomes}"   # one reference to a list
    max_items: 15                                    # 1 to 100; the default is 25
    args: { title: "${item.title}", description: "${item.detail}" }
    effect: write
    checks:
      - assert: exists(output.id)                    # applies to each item
```

Inside that step, `${item}` is the present item and `${index}` is its position from 0. The output of the step is the list of the item outputs. An empty list passes. A list longer than `max_items` fails before the first item.

Other step keys:

| Key | Values | Default |
| :---- | :---- | :---- |
| `effect` | `none`, `read`, `write`. Required for `tool` and `command` steps, and for `prompt` steps with a `connector`. | `none` |
| `approval` | `required`, `auto`. Only for `write`. `auto` applies only while the workflow is human-reviewed. | `required` |
| `output_schema` | A JSON Schema mapping, or a path to a JSON file (`/schemas/x.json` from the bundle root). | |
| `checks` | A list of `{ assert: <expression> }` or `{ judge: <sentence> }`, each with an optional `message`. | |
| `when` | An expression. False means that the step is skipped. | |
| `needs` | Ids of earlier steps that must have passed. | |
| `on_fail` | `stop`, `continue`. | `stop` |
| `retries` | 0 to 3. A `write` step needs `idempotent: true` to have retries. | 0 |

## References

`${inputs.<name>}`, `${steps.<id>.output}`, `${steps.<id>.status}`, `${run.id}`, `${run.started_at}`, `${run.date}`. In a step with `for_each`, also `${item}` and `${index}`.

- Go deeper with `.key`, `[0]`, and `["key with spaces"]`.
- A string that is exactly one reference keeps the type of the value. Inside a longer string, the value becomes text.
- Quote YAML values that contain a reference: `input: "${steps.fetch.output}"`.
- A step can refer only to earlier steps.

## Expressions

For `assert`, `when`, and `x-owf-success`.

- Names: `output` (step checks only), `inputs`, `steps`, `run`. In the checks of a `for_each` step, also `item` and `index`.
- Operators: `==` `!=` `<` `<=` `>` `>=` `in` `not in` `and` `or` `not` `+` `-` `*` `/`.
- Functions: `len` `exists` `matches` `contains` `starts_with` `ends_with` `type_of` `lower` `upper` `sum` `min` `max` `pluck`.
- A path that does not resolve is *missing*. `exists()` of it is false, a comparison with it is false, and any other use is an error.

```
checks:
  - assert: len(output) > 0
    message: No rides in that week.
  - assert: output.total_km == sum(pluck(steps.fetch.output, "distance_km"))
  - assert: exists(output.id) and matches(output.url, "^https://")
  - judge: The text mentions no ride that is not in the input.
```

Quote an expression in YAML when it contains `: ` or ` #`, or starts with a quote, `[`, `{`, `!`, `*`, or `&`.

## Schemas

The supported JSON Schema keywords are: `type`, `properties`, `required`, `additionalProperties` (boolean), `items`, `enum`, `const`, `minItems`, `maxItems`, `minLength`, `maxLength`, `minimum`, `maximum`, `pattern`. Other keywords are ignored with a warning.

## Conversions

`csv-to-json`, `json-to-csv`, `yaml-to-json`, `json-to-yaml`, `jsonl-to-json`, `json-to-jsonl`, `json-to-markdown-table`, `text-to-lines`.

`json-to-csv` and `json-to-markdown-table` accept `options: { columns: [a, b] }`. The CSV conversions accept `options: { delimiter: ";" }`.

## Success

```
x-owf-success:
  - assert: steps.draft.status == "passed"
```

Without `x-owf-success`, a run succeeded when each step passed or was skipped.

## What makes a workflow repeatable

- Reach systems with `tool` and `command` steps, not with a prompt that says "look up".
- Put a schema or an `assert` on each step whose output a later step uses.
- Keep `prompt` steps small, and make them return JSON that a schema can check.
- Test numbers against their source: totals with `sum(pluck(...))`, counts with `len(...)`.
- Make each write its own step, as late as possible.
- Put a `maxItems` in the schema of a list that a `for_each` write step uses, and a `max_items` on the step.
