# Commit validator

`factory commit-validator` checks finished builds and records the `validated` receipt that the
[keeper](HARNESS.md#keeping-local-runs-active) needs to finish them. The receipt is worth something
because the account that builds could not have given it. So the program runs on an account of its
own, with its own name and token in the ledger, and stops if it can't show that it is separate.

It looks for tasks with a draft that nobody independent has validated. It fetches that exact commit
into a folder of its own, runs the jobs that its settings name, and sends the receipt if every job
passed. It reads nothing that the keeper, a run or a builder wrote, except the task in the ledger
and the commit itself.

`factory receipts` also validates, from the results of GitHub's own jobs. One receipt is enough for
the ledger, so the first of the two finishes the task, and this program leaves a commit alone that
somebody independent has validated. Name a repository in the settings of only one of them, or the
checks of the other may never count.

## What the owner of the machine sets up

1. **An account** that builds nothing and is no administrator, such as `validator`. The account
   that builds must not be an administrator either (`sudo`, `admin`, `wheel`, `docker` and the
   like), because an administrator can read every file.
2. **A name in the ledger** for it, such as `validator-1`, with a new token. The ledger's callers
   file gets only the hash. No name that ever builds may use this token.
3. **The token file**, owned by the new account, mode `600`, in a folder of mode `700`.
4. **A copy of Factory and Python** that belongs to root or the new account, and `git`. On Linux
   also `bubblewrap`. macOS has its sandbox built in.
5. **Read access to the code.** The account fetches with its own git setup, so a private repository
   needs a read-only credential for this account. A folder that root keeps up to date also works
   as `remote`. The builder must not be able to push to `base`, or it could loosen the tests there
   first.
6. **The settings file**, which the building account can't change.

```json
{"url": "https://ledger.example", "token_file": "~/ledger-token", "name": "validator-1",
 "builders": {"builder-1": "builds"},
 "repos": {"shop": {
   "remote": "https://code.example/shop.git", "base": "main",
   "jobs": [{"name": "unit", "seconds": 900,
             "command": ["/opt/tools/bin/python", "-m", "pytest", "--junitxml={report}"]}],
   "protected": ["conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml",
                 "pyproject.toml", "setup.cfg", "tox.ini", "sitecustomize.py", "/pytest.py",
                 "/pytest/*", "/_pytest/*"],
   "tests": ["tests/*"], "readable": ["/opt/tools"], "environment": {}}}}
```

| Setting | Meaning |
| --- | --- |
| `builders` | Each name that builds in the ledger, and its account on this machine. A draft by any other name is held |
| `jobs` | What must run and pass. At least one job writes a JUnit report to `{report}` |
| `protected` | Files that decide how the tests run, also ones that aren't there yet. A change to one holds the commit |
| `tests` | The tests. A new file is fine. A change to one that was there holds the commit |
| `readable` | Folders that a job may read besides the system's programs and Python, such as installed dependencies |
| `environment` | What a job finds in its environment. `PATH` is the system's own unless it is given here |
| `ledger_account` | The account that runs the ledger, for an `http` address on this machine. Any other address needs `https` |

A pattern without a slash is a file name in any folder. One that starts with a slash counts from
the top. `*` also matches slashes, and upper and lower case are the same.

## Start, check, revoke

Run these as the new account:

```sh
factory commit-validator check --settings settings.json  # Show that it is separate, and stop.
factory commit-validator run --settings settings.json    # Check that, then keep validating.
```

Let the system's service manager start `run` for this account. Every verdict is a line on standard
output and in `events.jsonl` under `~/.local/state/factory/commit-validator`.

`check` exits 77 and gives the reason if any of these fails or can't be looked at. `run` checks them
again before each new verdict and each receipt.

- The account is not a builder's, not root, and no keeper runs on it or on an unlisted account.
- Only it can read the token. The settings, Factory, Python, `git`, the sandbox, the folders in
  `readable` and on `PATH`, and every folder on the way to them belong to root or this account, and
  no builder can write there.
- The ledger knows the token by `name`, no builder has that name, and the ledger refuses the token
  under any other name.
- On an `http` address, only `ledger_account` holds the ledger's port. This is looked at again
  whenever the token is sent.
- A program started like a job can't read the token, change the Validator's files, or connect to
  the ledger or this machine.

To see it from the other side, run `cat TOKEN_FILE` and `sudo -n cat TOKEN_FILE` as the building
account. Both must be denied. `check` can't see the rules of `sudo` itself.

To revoke it, remove its name from the ledger's callers file and restart the ledger. Receipts
that it gave stay on record. Then stop the service, and delete the token file and the account.

## What it decides

| Verdict | Reason | What happens |
| --- | --- | --- |
| `validated` | Every job passed | The keeper finishes the task at its next look |
| `failed` | `job-not-passed` | Each job says `failed`, `timed-out`, `no-tests-ran` or `no-report` |
| `held` | `test-configuration-changed`, `existing-tests-changed` | The commit changes how it is tested |
| `held` | `tests-missing` | A test that passed before the change is gone, skipped or renamed |
| `held` | `base-not-checked` | The commit it started from gave no readable report to compare with |
| `held` | `already-in-base`, `no-shared-history`, `unclear-base` | It can't be told what it changed. It must start from one commit that `base` itself stood at |
| `held` | `checkout-refused`, `too-large`, `never-finished` | It can't be written out safely, or it brought the program down three times |
| `held` | `unknown-builder` | The draft's name is not in `builders` |

The ledger takes only validations that passed, so `failed` and `held` are not in it. The task stays
held there. Somebody else who never held it can still validate it under their own name.

A verdict is kept and never decided twice. A new commit, ticket revision, answer or setting is
judged anew. To judge the same commit again, delete the folder that the event names under `kept`.
If the ledger refuses or doesn't answer, the event says `not-recorded`, and the same verdict is sent
again at the next look.

## The sandbox

A job runs on this account, so it is the kernel that keeps the token from it: Seatbelt on macOS,
`bubblewrap` on Linux. It sees the system's programs, Python, the `readable` folders and its own
checkout. It has no network, so its dependencies must be in a `readable` folder. On macOS a job
can't open ports either, and a process that it detaches stays, still inside the sandbox. Without
a working sandbox nothing runs. Each job gets a new checkout.

## What a receipt from it doesn't prove

- **That the code is honest.** The tests run in one process with the code they test. Code written to
  forge a test result can do so. The sandbox keeps it from the token, not from its own report.
- **That the change is the right one.** It passes the checks. Nobody read it.
- **That nothing else loosened the checks**, if `protected` and `tests` don't name what matters. A
  new file can also stand in for an older one that the tests load.
- **That it fits the newest `base`.** It is judged against the commit it started from. If changes
  land on `base` by rebase, each of their commits is one it stood at, also one in the middle.
