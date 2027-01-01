"""Keep machine policy and relative storage names independent of any one checkout."""

from pathlib import Path

DEFAULT_HOME = Path("~/.local/state/factory/keeper")
# The Synedrion settings of a machine whose work is planned there and nowhere else.
PLANNER = "FACTORY_KEEPER_SYNEDRION"
DEFAULT_RUNS = Path(".factory/runs")
TEMPORARY_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")

SLOTS = 3
EVERY = 30
QUIET = 1800
ANSWER = 600
RESTARTS = 2
LEASE = 3600
# A run that cannot even be started again gives its task back after this many tries in a row.
START_TRIES = 10
# How long before its claim can lapse a run is stopped. It covers a launch that has just
# begun, the watcher's next look, a slow shutdown and clocks that differ, so nobody else
# can start while it still runs. A claim too short to hold that much is refused.
FENCE = 120
SHORTEST_LEASE = 4 * FENCE
SLEEP_GAP = 300
# How often GitHub is asked again about a pull request that nobody has finished with yet.
LOOK = 60
GIB = 2**30
FREE = 5 * GIB
SOCKET_TIMEOUT = 8
LOCK_RETRY = 0.05
# A remote that says nothing for this long is not there. The first fetch brings all history.
ASK_REMOTE = 30
FETCH = 900
# Longer than a watcher takes to ask a stubborn run to end and then force it.
STOP_WAIT = 45
# The one run of a claim kept by a version that did not name runs yet. Synedrion agrees.
UNNAMED = "unnamed"
LOOPBACK = ("localhost", "127.0.0.1", "::1")
WAITS = {
    "waiting": "answer the run's question",
    "parked": "answer the run's question",
    "limit": "the role goes to the next best model, or the provider's usage limit resets",
    "review": "somebody reviews its pull request",
    "undecided": "somebody settles what became of its pull request",
    "needs-independent-validation": "somebody who never held the task validates its commit",
    "not-validated": "somebody who never held the task validates its commit",
    "validated-another-commit": "somebody who never held the task validates its commit",
    "validation-failed": "somebody looks at the validation that failed on its commit",
    "validation-unreadable": "somebody looks at the damaged validation record of its run",
    "receipts-unsupported": "somebody upgrades this ledger to one with receipts",
    "contract-not-landed": "somebody lands the contract that its task changes",
    "coding-waits": "somebody lands the contract that its task builds to",
}
ASK = "What are you waiting on? A reply in your own session is enough."
ASK_HELD = (
    "No question of yours is open, so nobody knows that this run waits for them. "
    "Explain the job back as a question to the operator in your Validator inbox."
)
# Only the Validator can tell a finished run from one that waits for a check or an author.
ASK_DRAFT = (
    "Your draft {url} is open and your turn has ended, but this run is still open. "
    "If its work is complete, run the inbox_wake.py stop command from your start message. "
    "If something is still to do, carry on, and run that command once it is done."
)
STARTUP_TAIL_BYTES = 64 * 1024
# The name goes into paths, a branch, a tmux session and scoped event keys. A longer one is
# shortened to this, so none of them has to make room for it.
MAX_WORKSTREAM_LENGTH = 64
NAME_DIGEST_LENGTH = 32
MARK = 12
COMPLETION = (
    "The handover defines where this run ends. The keeper never merges, deploys or releases."
)

# Relative to the operator-selected home.
RUNS = "runs"
REPOS = "repos"
CLONES = "clones"
# What came from the remotes that runs start from, and nothing from any checkout.
ORIGINS = "origins"
HANDOVER = "handover"
TASKS = "tasks"
HOLDS = "holds"
LEASES = "leases"
STATE = "keeper.json"
EVENTS = "events.jsonl"
RUN_LOCK = "run.lock"
STATE_LOCK = "state.lock"
# Held by a pause or stop that waits for the state lock, so that a pass starts nothing more.
WAITING_LOCK = "waiting.lock"
DEFAULT_TASK_FILE = "tasks.json"
CLAIMS_SUFFIX = ".claims"
BRANCH_PREFIX = "keeper/"
# A prepared request's own document, as the run gets it with its handover.
DOCUMENT = "approved-request.json"

# Existing run-record layout, relative to each run root.
RECORD = "harness.json"
TASK = "TASK.md"
INBOX_STOP = Path("inbox-wake/stop.json")
VALIDATOR_EVENTS = "validator-native-events.jsonl"
VALIDATOR_PROCESS = "validator-process.json"
DIALOGUE = "dialogue/journal.jsonl"
LANE_WATCH = "tmux-lanes/*-watch.json"
PROGRESS_FILES = ("*/inbox.jsonl", "validation/*/result.json", DIALOGUE)
EXPLAINING = ("elicitation_dialog", "agent_needs_input")
LINUX_SOCKETS = Path("/proc/net/unix")
COORDINATORS = ("validator", "orchestrator")
COORDINATOR_LOGS = tuple(f"{role}-lane.log" for role in COORDINATORS)
SOCKET_DIGEST_LENGTH = 20
