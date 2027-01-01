# The sampler

Once a week, a fresh copy of the Factory takes one small ticket from start to finish. The sampler
then reads the logs that run left and says which of the Factory's rules held, with the lines that
show it. It reports. It never fixes, blocks or changes a run.

## Run it

```bash
work=$(mktemp -d ~/Code/factory-sampler-XXXXXX)   # anywhere that is yours
git clone --quiet https://github.com/wandercom/chiron "$work/factory"
make -C "$work/factory" venv
cd "$work/factory" && .venv/bin/python -m sampler.weekly run --home ~/Code/factory-sampler-weeks
```

It prints the week's verdict. `--home` keeps each week's run, `verdict.md` with every check and its
proof, and `verdict.json`, which the next week compares itself to. The clone can go afterwards.
`--config FILE` takes a Factory configuration file, to choose other agents. `check --week DIR`
reads a kept week again without running anything.

It needs macOS or Linux with tmux, `kindex-lite`, and the agents signed in that the configuration
names. Start it from a shell outside any sandbox. It uses the seats' own subscriptions, as any run
does, and one more Codex request to judge what code can't.

## What is fresh and what is the machine's

The Factory, its Python environment, its configuration, its run directory and the repository it works
on are new each week, and the machine's own `FACTORY_*` settings are left out, except the two named
below. The agents' sign-ins
and their own settings stay the machine's, and so do the shared Kindex and Kinbase that the
Validator and the Orchestrator reach. So a broken sign-in or connection there shows up as a broken
rule here.

The repository is made up each time, has no remote, and is the only thing the ticket may change.

## Nobody is there to answer

An agent in a folder it has never seen may ask whether to trust it, and a seat may ask before it runs
a command. The sampler never answers. It keeps what every window showed (`screens/` in the week's
folder), ends the run once nothing has moved, or the Validator has stood at a question, for 30
minutes, and names the question or the usage limit in the verdict. A role kept out that way is
COULDN'T TELL, because no Factory rule broke.

So the machine's owner settles those questions beforehand, as for any run without a person: with
`FACTORY_SEAT_TRUST=1`, which marks the made-up repository trusted in the agent's own settings, and
`FACTORY_LANE_SANDBOX=off`, which lets agents work without asking and without a sandbox. The sampler
passes both on only when they are set, and sets neither.

## The three parts

1. **The drill** (`drill.py`) starts a run with stand-in agents, which are scripts, and tries what a
   good run never shows: whether the Orchestrator's block really holds up a launch. It takes about
   ten seconds and calls no model.
2. **The sample** (`sample.py`) is a refund rule. Two of its documents disagree and only one has the
   authority, one rule is written only in `.kin`, and the numbers change each week. Two different
   right answers and seven wrong ones come with it, to test the tests the Tester writes.
3. **The checks** (`checks.py`), one for each rule.

## The three answers

- **PASS** comes with the lines that prove it. Without them it turns into the next one.
- **COULDN'T TELL** means the log that would settle it is missing or unreadable. It is never a pass.
- **FAIL** comes with the line that broke the rule.

Code settles most checks. Four questions need a reader (`judge.py`): whether a text gives away how
the code or the tests are made, whether a disagreement was settled by a reason, and whether two
briefs hold the same plan. Each request mixes in texts whose answers are known. A judge that gets
one of those wrong, or quotes words that aren't there, is not believed.

`tests/test_sampler_checks.py` breaks every rule on purpose, one at a time, and expects its check to
fail. A new check needs its own way of being broken there.
