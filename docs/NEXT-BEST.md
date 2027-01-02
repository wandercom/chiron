# When a model is used up

A model at its plan's usage limit looks alive and does nothing until the limit resets. That need
not stop a run: the next best model takes the role over, even if it already holds another one.

No agent Factory runs reports its limit as an event, so Factory only ever sees a *possible* limit:
what a seat's own screen or log says. It tells both coordinators, and one of them looks and hands
the role on with one command, without waiting for the reset and without asking a person.

## Say who takes over

In `~/.config/factory/config.toml` (or `FACTORY_CONFIG`), best first:

```toml
[[next_best]]
agent = "claude"

[[next_best]]
agent = "codex"
model = "your-selected-model"
effort = "high"
```

One list serves all four roles. A `claude` entry without a model is `claude-opus-5-6`. A choice is
passed over when it is itself used up, when its CLI is not installed or cannot hold that role,
when the run's [rules](RUN-RULES.md) refuse it, or when its model is kept for exceptional jobs
and the run was created without a reason.

Without a list, the run's own other models are used, so a model the operator did not choose is
never brought in. `next_best = []` turns this off: a used-up role waits for its limit to reset.

## Say where paid use is approved

```toml
[overage]
approved = ["codex", "claude/your-selected-model"]   # or ["*"] for every model
```

For an approved model a limit or a budget is there just in case, and does not stop the work:

- The model keeps its role past its usage limit, and both coordinators are told. If the limit
  still stands unchanged after ten minutes, they are told that too, with the command.
- An author lane that passes its spend cap keeps working. The estimate that passed it is on record
  and told to both coordinators, so somebody looks into why.

Factory does not know what a provider has charged and does not say so. What it reports is the
approval, and for a metered lane an estimate at the hourly rate declared at launch.

The approval belongs to the run it was given for. A run takes the list and the approvals it was
started with (`run-models.json`); start or resume the whole run to give it new ones. Taking an
approval out of the configuration ends it at once, for runs under way too. The record names its
run, so one that is lost, damaged or copied from another run approves nothing. Starting a single
seat again never renews an approval.

A metered lane must still name its cap and hourly rate at launch. A `--wall-cap-minutes` somebody
sets, and every cap of a qualification probe, still stop a lane whatever is approved. An
`agent/model` entry matches only a seat that names that model: one that takes its model from the
CLI's own configuration is covered by naming the agent alone.

Factory does not turn paid use on at a provider and never changes an account.

## Hand a role on

```sh
factory hand-on RUN --slot orchestrator     # or validator, coder, tester, coder-NAME
```

The message about a possible limit gives the exact command. Asking ends nothing by itself. The run
looks at the seat again and hands it on only if that same session still stands at the very limit
that was there when you asked. Work, a new session, a screen that cannot be read or a restarted
watcher ends the request: the seat stays as it is and both coordinators are told. A limit that
stands after any of these is told again, whether or not a request was waiting, and takes a request
of its own. A stop that is already on record goes on after a restart. Asking is refused while Factory sees no
limit that has stood for two minutes.

| Role | Who makes the move | The conversation |
|---|---|---|
| Orchestrator | the run's host watcher, when asked | a new one, told where the run is |
| Validator started by Factory | the run's host watcher, when asked | a new one, told where the run is |
| Validator in the conversation that started the run (`kickoff`) | nobody: Factory never replaces a person's own conversation | stays |
| Coder, Tester | the lane's watcher ends the lane, then both coordinators get the launch command and the Validator runs it | a new one, with the lane's clone, commits and files |

A coordinator's replacement is checked before its seat is touched: run rules, CLI and model. The
old session is seen to be gone before the new one starts, with every process that was seen under
it, also one that outlives its parent. A process that detached before it was ever seen is not
known, as with any lane Factory stops. Each step is on record first
(`seat-handoff.json`), so a watcher that ends half way is followed by one that carries on, and a
replacement that does not start gives way to the next one. If none starts, both coordinators and
the person at the run are told, with the command that starts the seat again.

A moved coordinator stays moved for the rest of the run, also after a restart. The Coder's and the
Tester's inputs stay separate whoever holds the roles. A launch that names `--agent` or `--model`
is followed as given. A qualification probe is never handed on.

If both coordinators are at their limits there may be nobody left to run the command, so the
person at the run gets it as a desktop notification as well. If no choice is left, the role waits
for its limit, and the message says that naming another model or approving paid use and resuming
the run would let the work go on. A run started under [Dash admission](DASH-ADMISSION.md) is bound
to the seats it was admitted with, so its coordinators are told and not moved.

## What counts as a possible limit

Only a provider's own usage-limit notice at the end of a seat's screen or log, with nothing new
after it for two minutes. A seat that is still at work, one that quotes another's limit, a failed
sign-in, an outage and a slow answer do not count. When the notice does not say when the limit
resets, Factory takes five hours.

The run keeps `used-up.jsonl` (which model was handed on, who asked, and until when) and
`seat-choices.json` (which coordinator moved to what).
