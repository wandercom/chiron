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
`--config FILE` takes a Factory configuration file, to choose other agents, and to name the
machine's Kindex for Antigravity where it isn't called `kindex`
([`[antigravity] kindex`](../docs/HARNESS.md)). `check --week DIR` reads a kept week again without
running anything.

It needs macOS or Linux with tmux, `kindex-lite`, and the agents signed in that the configuration
names. Two checks also run what the agents wrote, and need macOS for it (see below). Start it from a shell outside any sandbox. It uses the seats' own subscriptions, as any run
does, and one more Codex request to judge what code can't.

## What is fresh and what is the machine's

The Factory, its Python environment, its configuration, its run directory and the repository it works
on are new each week, and the machine's own `FACTORY_*` settings are left out, except the two named
below. The agents' sign-ins
and their own settings stay the machine's, and so do the shared Kindex and Kinbase that the
Validator and the Orchestrator reach. So a broken sign-in or connection there shows up as a broken
rule here.

The repository is made up each time, has no remote, and is the only thing the ticket may change.

## What it can touch

| What runs | What it can reach |
| --- | --- |
| The sampler itself | It writes only the week's folder under `--home`, the clone's own `.venv`, and temporary folders it removes. In the agents' own home folders it reads the transcripts of this run's sessions. To find a seat's, it looks at the start of transcripts written since the run began for this run's folder, and leaves the others. |
| The drill's stand-in agents | Scripts from this repository, with a home folder of their own inside the week's folder. They get no sign-in and call no model. |
| The sample's code and tests, when the sampler runs them | One new, empty folder and the Python installation. macOS's own sandbox (`factory_runtime/isolation.py`) refuses any other file, the network and the environment. Without that sandbox they are not run, and their checks say COULDN'T TELL. |
| The judge | By default Codex, in its own read-only sandbox, started in an empty folder and told to use no tools. The sampler hands it this run's messages and what Kindex wrote, and no file. |
| The agents of the run | What any Factory run on this machine can reach. |

The last line is the wide one, on purpose. The rules to check say that the Validator and the
Orchestrator reach the shared Kindex and Kinbase, and the agents need their own sign-ins to run at
all. A closed box would take both away and test another Factory. What holds them is what holds every
run: the ticket, a repository without a remote, and the agents' own permission questions, unless the
machine's owner switched those off (next section). Run it on a machine where a Factory run is
already welcome. A week's verdict speaks for the Factory's rules. It doesn't show that the agents
touched nothing but the sample.

The run's own logs stay as the Factory wrote them, in the week's folder on that machine. The post,
`verdict.md` and `verdict.json` carry only the rules, the reasons and a few lines of proof, each cut
to 220 characters (`redact.py`). Why a launch failed or a run wouldn't close is in `launch.log` and
`close.log` in that folder, and the verdict only points there.

Credentials of known shapes and mail addresses are also taken out of the verdict, the kept screens
and what the judge is asked. That can't find every secret, and it can't tell a company's own words
from any other text. So read a verdict before you pass it on to someone who may not see that
machine's logs.

## How it ends

However a week ends, at the launch, in the middle, or because someone told it to, the sampler closes
its own run through the Factory's record of what belongs to it. Then it looks for programs that
still name this week's folder. It doesn't end a program for its name: it says in the verdict what
still runs. Every wait has a limit, and a second request to end doesn't cut the closing short.

On SIGTERM, SIGHUP or SIGINT, the sampler prints a shell command to read the interrupted
week. It quotes the week folder and carries over a nondefault `--judge` command as one argument.

## When the week ends as accepted

The run's own end record takes precedence. Otherwise, the sampler reports `accepted` when the
sample repository has an `accepted` branch and the Validator's window has shown the same text
for five minutes. Even a change to the clock restarts those five minutes. Invisible cursor
updates in `validator-lane.log` have no effect.

If the window disappears, is unreadable or empty, or its pane or process changes, the five
minutes start again with the first readable, nonempty view. If the Validator shows a
question, warning, panel or usage limit, the sampler keeps waiting under the rules below.

## Nobody is there to answer

An agent in a folder it has never seen may ask whether to trust it, and a seat may ask before it
runs a command. The sampler never answers. It keeps what every window showed (`screens/` in the
week's folder). It ends the run once nothing but the Orchestrator has moved for 30 minutes, or the
Validator has stood at a question that long, or the Orchestrator has before any author was launched.
It names the question or the usage limit in the verdict. A role kept out that way is COULDN'T TELL,
because no Factory rule broke. Claude Code's bypass warning needs both option rows,
`No, exit` and `Yes, I accept`, together in either order with only blank rows between them.

When Codex shows a question count and answer hint in the queue directly above its
input box, the verdict says the seat waited at a question of its own. The agent may
still be working. Changes to its clock or output leave the 30-minute timer running
while the count stays the same. The sampler never opens or answers the question.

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
- **COULDN'T TELL** means a log that would settle it is missing or can't be read whole. That covers
  a whole record that every such run writes, one lost session out of two, a cut-off line, bytes that
  aren't text, a Git copy that doesn't answer and source that can't be parsed. It is never a pass,
  and nothing is counted in a record that isn't there.
- **FAIL** comes with the line that broke the rule. A line that shows a break counts even when other
  logs are missing. A break that is only the lack of something counts when all of it could be read.
  In a run that was cut short at a question or a limit, what could still have come is COULDN'T TELL.
  A check says everything it finds and the strongest stands, so what one role could still have
  done, or a log that can't be read, never hides a break that another line shows.
  What was due before that stays a FAIL: an author's part once its work was tested, and everyone's
  once work was accepted.

For `orchestrator-stays`, the Orchestrator's transcript and the end of work establish an
early stop. A missing or damaged Validator transcript cannot change that verdict. The sampler
mentions a possible cause only if the Validator sent Escape or C-c with `tmux send-keys`
from 30 seconds before the last act through 120 seconds after it, inclusive. It omits keys
outside that interval or aimed at a target it cannot tie to the Orchestrator's window.
For a window or pane ID, the latest earlier listing of that ID must name the window.
The sampler reads JSON output line by line after decoding it. A line may identify one
window and one pane together. Two window IDs or two pane IDs leave the whole line ambiguous.

Findings cite the retained prompt, task or testing strategy that contains the words.
`plan-first` reads all three together for the first round and cites each revision where
it appears. If none appears, it cites the opening prompt.

Code settles most checks. Four questions need a reader (`judge.py`): whether a text gives away how
the code or the tests are made, whether a disagreement was settled by a reason, and whether two
briefs hold the same plan. Each request mixes in texts whose answers are known. A judge that gets
one of those wrong, or quotes words that aren't there, is not believed.

For `validator-not-too-much` and `kindex-no-neighbour`, checkout text means the ticket and
the files both authors start with, including `.kin`, the architecture, working instructions,
README, project settings and docs. It excludes the source under `refunds/`, old tests under
`tests/` and anything an author adds during the run, even in the docs or Kindex.

The sampler skips whole lines copied from checkout, including excerpts and lines wrapped
differently. It also skips numbered Kindex headings for the original entries. If a line adds
anything, the judge sees the whole line. The judge gets checkout text as separate background
and decides whether a restatement in other words gives away anything new. Repeating a shared
rule alone is fine. Adding how the coder implemented it or how the tester checked it is a leak.

`tests/test_sampler_checks.py` breaks every rule on purpose, one at a time, and expects its check to
fail. A new check needs its own way of being broken there. `tests/test_sampler_gaps.py` takes records
away instead, and expects no check to pass or fail on what is left.
