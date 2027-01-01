# When a model is used up

A model at its plan's usage limit looks alive and does nothing until the limit resets. Factory
does not let that stop a run: the next best model takes the role over, even if it already holds
another one.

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

One list serves all four roles. A choice is passed over when it is itself used up, when its CLI
is not installed or cannot hold that role, or when the machine's [run rules](RUN-RULES.md)
refuse it.

Without a list, the run's own other models are used, so a model the operator did not choose is
never brought in. `next_best = []` turns this off: a used-up role waits for its limit to reset.

## Say where paid use is approved

```toml
[overage]
approved = ["codex", "claude/your-selected-model"]   # or ["*"] for every model
```

For an approved model a limit or a budget is there just in case, and does not stop the work:

- The model keeps its role past its usage limit. Both coordinators are told once that the work is
  now billed. The next best model takes over only if the provider still does not answer after ten
  minutes.
- An author lane that passes its spend cap keeps working. The cap, and the spend past it, are on
  record and told to both coordinators, so somebody can look into why.

A metered lane must still name its cap and hourly rate at launch. A `--wall-cap-minutes` somebody
sets on a lane, and the cap of a qualification run, still stop it. An `agent/model` entry matches
only a lane that names that model: one that takes its model from the CLI's own configuration is
covered by naming the agent alone.

Factory does not turn paid use on at a provider and never changes an account. If the provider has
it off, the limit stands and the next best model takes over.

## What happens

| Role | Who makes the move | The conversation |
|---|---|---|
| Orchestrator | the run itself, after the limit has stood for two minutes | a new one, told where the run is |
| Validator started by Factory | the run itself, the same way | a new one, told where the run is |
| Validator in the conversation that started the run (`kickoff`) | nobody: Factory never replaces a person's own conversation | stays |
| Coder, Tester | the lane ends and both coordinators get the exact command; the Validator runs it | a new one, with the lane's clone, commits and files |

A moved coordinator stays moved for the rest of the run, also after a restart. The Coder's and the
Tester's inputs stay separate whoever holds the roles. A launch that names `--agent` or `--model`
is followed as given.

If no choice is left, the role waits for its limit, both coordinators are told once, and they tell
the person that naming another model or approving paid use would let the work go on. A seat checks
again every five minutes for a choice whose own limit has reset. A run started under
[Dash admission](DASH-ADMISSION.md) is bound to the seats it was admitted with, so its
coordinators are told and not moved.

## What counts as used up

Only a provider's own usage-limit notice at the end of a seat's screen or log, with nothing new
after it for two minutes. A seat that is still at work, one that quotes another's limit, a failed
sign-in, an outage and a slow answer do not count. When the notice does not say when the limit
resets, Factory takes five hours.

The run keeps `used-up.jsonl` (which model, which role found out, and until when) and
`seat-choices.json` (which coordinator moved to what).
