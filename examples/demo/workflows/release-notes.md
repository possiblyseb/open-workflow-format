---
type: Workflow
title: Release notes page
description: Builds release notes from the git history since a date and writes them to a page. Use it before a release.
tags: [release]
status: draft
generated: { by: "human:alex", at: "2026-11-30T09:00:00Z" }
x-owf-version: "0.1"
x-owf-inputs:
  - { name: since, type: date, required: true, description: First day of the range. }
  - { name: product, type: string, default: the product, description: Name to use in the heading. }
x-owf-connectors:
  - id: git
    kind: cli
  - id: page
    kind: host
    capability: Create or update an HTML file that the user can open.
    optional: true
    fallback: note
  - id: note
    kind: host
    capability: Write a Markdown file to the working folder.
x-owf-steps:
  - id: log
    title: Read the commit subjects
    command: git log --since=${inputs.since} --pretty=format:%s
    connector: git
    effect: read
    checks:
      - assert: type_of(output) == "string"
  - id: commits
    title: Split the log into lines
    convert: text-to-lines
    input: "${steps.log.output}"
    checks:
      - assert: len(output) > 0
        message: No commits since that date.
  - id: group
    title: Group the commits
    prompt: { section: "Step: group" }
    input: "${steps.commits.output}"
    output_schema:
      type: object
      required: [groups]
      properties:
        groups:
          type: array
          minItems: 1
          items:
            type: object
            required: [heading, count, items]
            properties:
              heading: { type: string, minLength: 1 }
              count: { type: integer, minimum: 1 }
              items: { type: array, minItems: 1, items: { type: string } }
    checks:
      - assert: sum(pluck(output.groups, "count")) == len(steps.commits.output)
        message: Each commit must be in exactly one group.
      - judge: Each item says the same thing as its commit subject and adds no claim.
  - id: publish
    title: Write the page
    prompt: { section: "Step: publish" }
    input: "${steps.group.output}"
    connector: page
    effect: write
    output_schema:
      type: object
      required: [path]
      properties:
        path: { type: string, minLength: 1 }
x-owf-success:
  - assert: steps.publish.status == "passed"
---

# Step: group

Put each commit subject in the input into one group: Added, Changed, Fixed, or
Other. Rewrite each subject as one plain sentence for a reader who does not
know the code. Do not drop a commit and do not add one.

Return `groups`: a list of `{ heading, count, items }`, where `count` is the
number of items in the group.

# Step: publish

Write release notes for ${inputs.product}, for changes since ${inputs.since},
from the groups in the input. Use one heading for each group and one list item
for each entry. Return `path`: where the result is.
