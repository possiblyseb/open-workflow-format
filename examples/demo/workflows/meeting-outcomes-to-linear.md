---
type: Workflow
title: Meeting outcomes to Linear issues
description: Reads a Fathom meeting transcript, extracts the outcomes that the meeting agreed, and creates one Linear issue for each. Use it after a planning or review meeting.
tags: [meetings, linear]
status: draft
generated: { by: "human:alex", at: "2026-12-01T01:00:00Z" }
x-owf-version: "0.1"
x-owf-inputs:
  - { name: recording_id, type: string, required: true, description: Id of the Fathom recording. }
  - { name: team, type: string, required: true, description: Linear team that gets the issues. }
x-owf-connectors:
  - id: fathom
    title: Fathom
    tools:
      - { name: get_transcript, aliases: [get_recording_transcript], args: [recording_id] }
  - id: linear
    title: Linear
    tools: [create_issue]
x-owf-steps:
  - id: transcript
    title: Get the transcript
    tool: fathom.get_transcript
    args: { recording_id: "${inputs.recording_id}" }
    effect: read
    retries: 1
    checks:
      - assert: len(output) > 0
        message: The transcript is empty.
  - id: outcomes
    title: Extract the outcomes
    prompt: { section: "Step: outcomes" }
    input: "${steps.transcript.output}"
    output_schema:
      type: object
      required: [outcomes]
      properties:
        outcomes:
          type: array
          maxItems: 15
          items:
            type: object
            required: [title, detail, owner, quote]
            additionalProperties: false
            properties:
              title: { type: string, minLength: 5, maxLength: 120 }
              detail: { type: string, minLength: 20 }
              owner: { type: string }
              quote: { type: string, minLength: 10 }
    checks:
      - judge: Each outcome is a decision or an action that the meeting agreed, and its quote is in the transcript.
  - id: issues
    title: Create one issue for each outcome
    tool: linear.create_issue
    for_each: "${steps.outcomes.output.outcomes}"
    max_items: 15
    args:
      team: "${inputs.team}"
      title: "${item.title}"
      description: "${item.detail}\n\nOwner: ${item.owner}\nFrom the meeting: \"${item.quote}\""
    effect: write
    approval: required
    checks:
      - assert: exists(output.id)
        message: Linear returned no issue id.
x-owf-success:
  - assert: steps.issues.status == "passed"
  - assert: len(steps.issues.output) == len(steps.outcomes.output.outcomes)
    message: The number of issues is not equal to the number of outcomes.
---

# Step: outcomes

Read the transcript in the input. List each outcome that the meeting agreed: a
decision, or an action that a person accepted. Do not list ideas that were only
discussed, and do not add an outcome that the transcript does not contain.

For each outcome, return:

- `title`: the outcome as a short imperative, for an issue title.
- `detail`: two or three sentences with the context that a person who was not in the meeting needs.
- `owner`: the name of the person who accepted it, or an empty string.
- `quote`: the sentence from the transcript that shows the agreement, word for word.

Return a JSON object with one key, `outcomes`. Return an empty list when the
meeting agreed nothing.

# Notes

The `issues` step repeats for each outcome. It is a write step, so the runner
shows all the issues that it will create and asks one time before it creates
the first.

The argument names follow the Fathom and Linear MCP servers. The preflight
checks the tool names on your host. Check the argument names against your
host's tools when you adapt this workflow.
