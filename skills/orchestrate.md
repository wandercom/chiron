# /orchestrate — the resident supervisory seat

Read `$FACTORY_HOME/prompts/orchestrate.md` and follow it as this command's
complete instructions. That file is the single canonical source, and the harness copies it
into each run as `orchestrator/ROLE.md`. This file is a thin pointer so that no second copy
can drift.

Locations: `$FACTORY_HOME` is this repository's checkout (default: the root of this checkout);
defined in `prompts/README.md`, Locations.

The Factory has exactly four roles: Validator, Orchestrator, Coder, Tester. The Orchestrator
is resident and always running for every run, watching every lane and speaking up without
being asked. There is no one-shot, wake-only, or orchestrator-less mode.

The Coder and Tester work only in their own project. Their outside requests are refused and
become needs; the Orchestrator diagnoses each one (starting from the view that it was
misunderstood or imagined) and the Validator decides. See `prompts/orchestrate.md`.
