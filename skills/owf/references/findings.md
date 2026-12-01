# Validator findings and fixes

`owf.py validate --json` gives each finding a level, a code, and a message. An error stops a run. A warning does not.

## Errors

| Code | Meaning | Fix |
| :---- | :---- | :---- |
| `E001` | The frontmatter is missing, is not a YAML mapping, or has a duplicate key. | Start the file with a line that is exactly `---`, and close the block with a second `---`. Remove the duplicate key. Quote values that contain `: `. |
| `E002` | `x-owf-version` is missing or not supported. | Add `x-owf-version: "0.1"`. |
| `E003` | `type` is missing, or the file has a reserved name. | Add `type: Workflow`. Do not name the file `index.md` or `log.md`. |
| `E010` | An input is malformed. | Give each input a unique `name` (lowercase, digits, `_`) and a `type` from the list. Make `default` and `enum` values agree with the type. Quote dates: `"2026-11-23"`. |
| `E020` | A connector is malformed. | Give it a unique `id`. An `mcp` connector needs `tools`. A `host` connector needs `capability`. A `fallback` must be the id of another `host` connector, with no cycle. |
| `E030` | `x-owf-steps` is missing or empty, or a step id is bad or duplicate. | Add at least one step. Step ids use lowercase letters, digits, and `_`. |
| `E031` | A step does not have exactly one action key. | Keep one of `tool`, `command`, `prompt`, `convert`. Make a second step for the second action. |
| `E032` | A step uses a connector or tool that is not declared, or a connector of the wrong kind. | Declare the connector in `x-owf-connectors`, and add the tool to its `tools`. A `command` step needs `connector:` with a `cli` connector, and the command must start with its program. A `prompt` step can only use a `host` connector. |
| `E033` | `effect` is missing where it is required, or a step key has a value that is not permitted. | Add `effect: read` or `effect: write` to `tool` and `command` steps. Remove `retries` from a `write` step, or add `idempotent: true` when a second call cannot do harm. |
| `E034` | A prompt section is not in the body, or a convert step is wrong. | Add a heading with the same text as `section`, with the prompt under it. Use a conversion name from the list, and give the step an `input`. |
| `E035` | `for_each` or `max_items` is wrong. | Give `for_each` one reference to a list, in quotes: `"${steps.find.output}"`. `max_items` is an integer from 1 to 100. |
| `E040` | A reference is malformed or points at nothing. | Use `${inputs.<declared name>}` or `${steps.<earlier id>.output}`. Move the step later, or declare the input. `${item}` and `${index}` work only in a step with `for_each`. |
| `E041` | `needs` names a step that is unknown or later in the list. | Name only earlier steps. |
| `E050` | An expression does not parse, or uses an unknown name or function. | Use only the names and functions in the format reference. In step checks, the output of the step is `output`. Quote the expression in YAML when it contains `: `. |
| `E051` | A check is malformed. | Each check has `assert` or `judge`, not both and not neither. A `convert` step can only have `assert` checks. |
| `E052` | An output schema is wrong. | Use a mapping, or a path to a JSON file in the bundle. `type` is one of `string`, `number`, `integer`, `boolean`, `object`, `array`, `null`. |

## Warnings

| Code | Meaning | What to do |
| :---- | :---- | :---- |
| `W100` | `type` is not `Workflow`. | Use `type: Workflow` unless there is a reason. |
| `W101` | `x-owf-version` is not quoted. | Write `"0.1"`. |
| `W102` | No `description`. | Add one sentence. Agents use it to choose a workflow. |
| `W103`, `W104` | A key is not defined by OWF. | Check for a typing error. For your own keys, use the prefix `x-`. |
| `W105` | An input or connector is declared and not used. | Remove it or use it. |
| `W110` | `approval` is on a step that does not write. | Remove it, or set `effect: write`. |
| `W111` | A step has no `output_schema` and no checks. | Add one. Without it, nothing says that the step succeeded. |
| `W112` | A `write` step uses data from a step with no deterministic check. | Add an `output_schema` or an `assert` to the earlier step. |
| `W113` | A step has `approval: auto`. | It applies only while the workflow is human-reviewed. Confirm that the user wants it. |
| `W120` | A schema keyword is outside the subset. | Remove it, or express the rule as an `assert`. |
| `W121` | A conversion is an extension that this tool cannot run. | Use a known conversion, or a `prompt` step with an `output_schema`. |
| `W130` | The workflow is deprecated. | Use the workflow in `superseded_by`. |
| `W131` | The status is `draft` or unknown. | The runner confirms with the user before a run. Set `stable` after a review. |
| `W132` | The workflow is past its `stale_after`. | Ask the owner to check it again, then update `verified` and `stale_after`. |
| `W133` | The workflow is not human-reviewed. | Normal for a new or changed workflow. `approval: auto` does not apply until a person verifies it. |

## Run-time failures

| Message | Meaning | What to do |
| :---- | :---- | :---- |
| `no bindings: run 'owf.py preflight' first` | The run has no connector bindings. | Write the inventory and run the preflight. |
| `preflight has not passed for this workflow` | A required connector is not available. | Tell the user what to connect. |
| `the inputs are not valid` | An input is missing, not declared, or of the wrong type. | Ask the user for the value. |
| `step ... is not the current step` | Steps run in list order. | Use `next` to see the current step. |
| `this step writes and needs the approval of a person` | The step has `effect: write`. | Show the action, get a yes, do it, then record with `--approved-by human:<id>`. |
| `for_each has N items and max_items is M` | The list is longer than the limit of the step. No item was done. | Confirm that the list is correct. Then raise `max_items` in the workflow, or reduce the list in an earlier step. |
| `the workflow file changed after the run started` | The file is different from the one that the run started with. | Start a new run. |
