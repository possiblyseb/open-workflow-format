# Contributing

OWF is a draft. Changes to the format are welcome as issues and pull requests.

- A change to `SPEC.md` needs a matching change to `skills/owf/scripts/owf.py`, to the skill, and to the tests. The specification, the validator, and the skill must say the same thing.
- Keep OWF a profile of OKF. Do not redefine a key that OKF defines. New top-level keys start with `x-owf-`.
- Keep the tool as one file with one dependency (PyYAML).
- Run the tests: `python3 -m unittest discover -s tests`.
- Prefer a rule that a program can check to a rule that needs judgment.
