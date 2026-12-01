---
type: Workflow
title: Weekly ride summary
description: Summarizes one week of rides and drafts an email with the result. Use it for the Monday review.
tags: [cycling, weekly]
status: stable
generated: { by: "human:alex", at: "2026-11-30T09:00:00Z" }
verified: { by: "human:alex", at: "2026-11-30T09:30:00Z" }
x-owf-version: "0.1"
x-owf-inputs:
  - { name: week_start, type: date, required: true, description: Monday of the week to report. }
  - { name: to, type: string, required: true, description: Address that gets the draft. }
x-owf-connectors:
  - id: strava
    title: Strava
    tools:
      - { name: list_activities, args: [after] }
  - id: mail
    title: Email
    match: [gmail, mail]
    tools:
      - { name: create_draft, aliases: [draft_email] }
x-owf-steps:
  - id: fetch
    title: Get the rides of the week
    tool: strava.list_activities
    args: { after: "${inputs.week_start}" }
    effect: read
    retries: 1
    output_schema: /schemas/activities.schema.json
  - id: table
    title: Make a table of the rides
    convert: json-to-markdown-table
    input: "${steps.fetch.output}"
    options: { columns: [name, distance_km] }
  - id: summarise
    title: Write the summary
    prompt: { section: "Step: summarise" }
    input: "${steps.fetch.output}"
    output_schema:
      type: object
      required: [total_km, text]
      properties:
        total_km: { type: number, minimum: 0 }
        text: { type: string, minLength: 20 }
    checks:
      - assert: output.total_km == sum(pluck(steps.fetch.output, "distance_km"))
        message: The total does not agree with the rides.
      - judge: The text mentions no ride that is not in the input.
  - id: draft
    title: Draft the email
    tool: mail.create_draft
    args:
      to: "${inputs.to}"
      subject: "Rides, week of ${inputs.week_start}"
      body: "${steps.summarise.output.text}\n\n${steps.table.output}"
    effect: write
    approval: required
    checks:
      - assert: exists(output.id)
        message: The connector returned no draft id.
x-owf-success:
  - assert: steps.draft.status == "passed"
---

# Step: summarise

Total the distance of the rides in the input. Write three sentences about the
week: the total, the longest ride, and one thing that stands out.

Return a JSON object with two keys: `total_km` (a number) and `text`.

# Notes

The draft is a write step. The runner shows the resolved email and asks before
it creates anything.
