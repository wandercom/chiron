# Run rules

An operator can hold every run on a machine to rules: which models may start, how much effort
they may use, and who may use Fast mode. Factory does not judge the rules. It asks a rules
engine before each start, obeys the answer and records which rules it was given.

## Turn it on

Name a rules file in `~/.config/factory/config.toml` (or `FACTORY_CONFIG`):

```toml
[run_rules]
file = "/path/to/runs.yaml"
engine = "signet-eval"      # optional; a name on PATH, or a path
```

Without this section nothing applies and nothing extra runs. The engine is
[Signet Eval](https://github.com/wandercom/signet-eval), in a version that has `judge`. That
mode reads only the named file, so a Signet policy already on the machine is neither used nor
changed.

A run keeps the file and the engine it was created with, so its seats and every lane it starts
later answer to the same rules, and a run created without rules stays without them. The file is
read again at each start.

Whoever packages Factory for others can name both in the environment instead, as
`FACTORY_RUN_RULES` and `FACTORY_RUN_RULES_ENGINE`. Those outrank the operator's file.

## Write the rules

```yaml
version: 1                  # raise it with each change
default_action: ALLOW
rules:                      # the first match wins
  - name: no_big_models_on_docs
    tool_pattern: '^factory\.run\.start$'
    conditions: ["param_eq(project, 'acme/docs')", "matches(model, '^big-')"]
    action: DENY
    reason: Documentation does not need the largest models
    alternative: leave the model out, or name small-1

  - name: launch_week_fast
    tool_pattern: '^factory\.run\.fast$'
    conditions: ["param_eq(project, 'acme/web')", "param_lt(day, 20300201)"]
    action: ALLOW
    reason: Launch week, until the end of January
```

Factory asks two questions about each start:

| Question | An allow | Anything else |
|---|---|---|
| `factory.run.start` | the session starts | it is refused, with the rule, its reason and the way on |
| `factory.run.fast` | Fast is on, when a rule allows it | Fast is off, and the session starts |

Fast costs more, so `default_action: ALLOW` does not turn it on: a rule has to. Fast is set for
Codex, whose faster Ultrafast tier stays off either way. Claude Code has only a switch to turn it
off, which is used when Fast is off. Other agents have no such setting, or choose it by the
model's name, which a start rule can refuse.

Every question carries all of these facts, and one that is not known is empty:

| Fact | What it is |
|---|---|
| `project` | `owner/name` from the repository's `origin`, or its folder's name |
| `person`, `email` | the account's login name, and Git's global `user.email` |
| `run` | the run's name |
| `machine` | the host's name, up to the first dot |
| `role` | `validator`, `orchestrator`, `coder` or `tester` |
| `agent` | `codex`, `claude`, `cursor-agent` and so on |
| `model`, `effort` | what was selected; empty when the agent's own default applies |
| `day` | today as a number, 20300131, so that a rule can end |

An empty `model` means the agent chooses, except that Claude Code is always given one. A cap that
must hold should refuse an empty one too.
A configuration that rules require goes in the role defaults in the same file; a rule can then
refuse everything else and name it as the `alternative`.

## What is certain

- **One set of rules per start.** Both answers come from the same bytes. Their version and
  SHA-256 are kept in the lane's launch record, or in the run's `coordinator-starts.jsonl` for
  the Validator and Orchestrator. A later change to the file does not change what a run started
  on.
- **No answer is not a yes.** If the engine is missing, cannot understand the rules or replies
  in any other form, nothing new starts. The same goes for a configuration or a fact that cannot
  be read. The refusal says what to put right.
- **A run keeps its rules.** `run-rules.json` in the run's folder names the file and engine it
  was created with, or says there were none, and `harness.json` holds its digest. Every later
  start in the run goes by it. If either part is missing or changed, nothing new starts there.
  `harness.json` also says which generation of run it is. Only `factory-harness/3`, from before
  rules were kept, goes by what is configured now. If the generation cannot be told, nothing new
  starts. An earlier Factory does not know `factory-harness/4` and refuses to work on such a run.
- **Nothing underway is stranded.** A running session is never touched. One that ended comes
  back on the selection it began with, whatever the rules say now and even while they or the
  configuration cannot be read; only Fast is settled again, and it is off until they can.
- **Began means seen to begin.** `coordinator-starts.jsonl` has a `planned` row before a
  coordinator's window opens and a `started` row once its own process has registered. Only a
  `started` row for the same role, conversation and selection makes a start a restart. A
  conversation whose id came later is added once, as a `bound` row, just before the next start
  that is let through, while that same process is still the last to have registered. If any of
  this is missing or damaged, the start is judged as a new one. Only a `factory-harness/3` run
  may be without this record: it is held to the selection in the launcher its registered process
  came from.
- **The facts are the machine's own word.** Rules scope settings and catch mistakes. They do not
  prove who somebody is, and whoever can edit the configuration can edit the rules.

Share one file across machines the way any configuration is shared. Its history belongs in the
repository it comes from.
