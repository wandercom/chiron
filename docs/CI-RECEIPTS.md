# Validating from GitHub's jobs

`factory receipts` gives the `validated` receipt that the
[keeper](HARNESS.md#keeping-local-runs-active) needs to finish a build, where GitHub runs the
tests. It asks GitHub what its jobs said about the drafted commit, and tells the ledger. It also
records merges. It starts no agent, runs nothing from the commit and changes nothing on GitHub.

The receipt is worth something because the account that builds could not have given it. So the
program runs on an account of its own, with its own name and token in the ledger. It validates
nothing unless it can show that.

## What the owner of the machine sets up

The account that builds is `builds` here, and is `builder-1` in the ledger. The ledger runs on the
account `ledger`. Replace these names, `acme/shop` and `FACTORY_REPOSITORY`. Run the commands as an
administrator.

**1. Look at the account that builds.** It must not be an administrator, because one can read
every file. This has to show no `sudo`, `admin`, `wheel`, `docker` or the like:

```sh
id builds
```

**2. Make an account that builds nothing** and is no administrator either.

```sh
# Linux
sudo useradd --create-home --shell /bin/sh receipts
sudo chmod 700 /home/receipts
# macOS
sudo sysadminctl -addUser receipts -home /Users/receipts -shell /bin/sh
sudo createhomedir -c -u receipts
sudo chmod 700 /Users/receipts
```

**3. Give it a copy of Factory** that only root can change. It needs Python 3.12 or later, `git`
and `gh`, also in places where the building account can't write. That goes for every folder on its
`PATH`. A Homebrew that belongs to the building account won't do.

```sh
sudo git clone FACTORY_REPOSITORY /opt/factory
sudo chmod -R go-w /opt/factory
```

**4. Make its token**, in a file that only it can read. The account's own shell makes the file, and
with `set -C` it refuses to write over one that is there. If it says that the file exists, find out
whose it is before you remove it. The second command prints the hash. Never print the token.

```sh
sudo -u receipts -H sh -c 'set -C; umask 077; python3 -c "import secrets; print(secrets.token_urlsafe(32))" > ~/ledger-token'
sudo -u receipts -H sh -c 'python3 -c "import hashlib, sys; print(hashlib.sha256(sys.stdin.read().strip().encode()).hexdigest())" < ~/ledger-token'
```

Add `{"name": "receipts-1", "token_sha256": "THE HASH"}` to the ledger's callers file and restart
the ledger. No name that ever builds may use this token.

**5. Give it read-only access to GitHub.** Make a fine-grained token for the listed repositories
only, with read access to Actions, Contents, Issues and Pull requests, and nothing else. Paste it
when `gh` asks for it:

```sh
sudo -u receipts -H gh auth login --hostname github.com --git-protocol https
sudo -u receipts -H gh api repos/acme/shop --jq .full_name
```

**6. Write the settings**, for example to `~receipts/receipts.json`, as the new account.

```json
{"url": "http://127.0.0.1:8787", "token_file": "~/ledger-token", "name": "receipts-1",
 "ledger_account": "ledger",
 "builders": {"builder-1": "builds"},
 "repos": {"shop": {
   "github": "acme/shop", "branch": "main",
   "jobs": {".github/workflows/ci.yml": {"unit": ["Run the unit tests"],
                                         "browser": ["Run the browser tests"]}},
   "protected": ["ci/", "gates-*.json"], "tests": ["checks/*.sh"]}}}
```

| Setting | Meaning |
| --- | --- |
| `name` | This program's name in the ledger |
| `builders` | Each name that builds in the ledger, and its account on this machine. A draft by any other name is held |
| `ledger_account` | The account that runs the ledger, for an `http` address on this machine. Any other address needs `https` |
| `jobs` | The jobs that run the tests, by workflow file, each with the steps that run them. `null` leaves the validating to somebody else |
| `branch` | Where the builds go. The builder must not be able to push there itself |
| `protected` | More files that decide how the tests run. Added to the usual ones |
| `tests` | More files that are tests, or folders of them, which end in a slash. Added to the usual ones |
| `event` | `pull_request`, or `push` |

**7. Check it**, while the keeper runs:

```sh
sudo -u receipts -H python3 /opt/factory/harness/ci_receipts.py --synedrion ~receipts/receipts.json --check
```

It prints `{"separate": true}`, or exits 77 and says what is wrong. `--check` can't see the rules of
`sudo` itself, so look at it from the other side too. Use a file without a secret, in the same
folder and with the same owner and mode as the token. Never try it on the token, because where the
separation fails that would show it.

```sh
sudo -u receipts -H sh -c 'set -C; umask 077; echo nothing > ~/token-probe; ls -l ~/ledger-token ~/token-probe'
sudo -u receipts cat ~receipts/token-probe > /dev/null 2>&1; echo "owner: exit $?"
sudo -u builds cat ~receipts/token-probe > /dev/null 2>&1; echo "builder: exit $?"
sudo -u builds sudo -n cat ~receipts/token-probe > /dev/null 2>&1; echo "builder with sudo: exit $?"
sudo -u receipts -H sh -c 'rm ~/token-probe'
```

The two lines of `ls` have to show the same mode, `-rw-------`, and the same owner, `receipts`. The
owner's line has to say `exit 0`, which shows that the file can be read at all. The two lines of the
builder have to say another number. If one says 0, the account that builds could have read the token.
Take its hash out of the ledger's callers file before you do anything else.

**8. Start it.** Let the system's service manager run the same command without `--check` for this
account, and start it again when it ends. `factory receipts` is the same program.

**To revoke it**, remove its name from the ledger's callers file and restart the ledger. From then
on its token is worth nothing. Receipts that it gave stay on record. Then delete its token at
GitHub, stop the service, and remove the account with its home folder.

## When it refuses

It looks at all of this when it starts, and again right before each `validated`. At the start a
refusal ends it with exit code 77. Later the build is held with the same reason.

| Reason | What it found |
| --- | --- |
| `builders-not-named`, `unknown-builder` | `name` or `builders` is missing, or doesn't name who drafted this build |
| `unknown-account` | A named account isn't on this machine, or a keeper runs on one that isn't named |
| `keeper-not-seen` | No keeper runs on the account that `builders` gives, so nothing shows that it is the right one |
| `same-account` | It runs on a builder's account, or a keeper runs or ran on this one |
| `runs-as-root`, `builder-is-administrator` | One of the two could be the other |
| `token-exposed`, `token-unreadable` | The token file isn't its own, isn't private, or has a second name |
| `builder-can-change` | The builder can write to the settings, Factory, Python, `gh`, its settings, or a folder on the way |
| `unknown-token`, `another-name`, `same-name` | The ledger knows the token by no name, by another one, or by a builder's |
| `another-serves-ledger`, `builder-serves-ledger` | Somebody else holds the ledger's port, or the builder runs the ledger. The token isn't sent |
| `cannot-check` | One of these could not be looked at |

A build on another machine can't be validated this way, because its account can't be seen from here.

With `"jobs": null` for every repository it only records merges. Then it needs neither `name` nor
`builders`, and can run anywhere. Give it no second token on the account that builds. The program
would not use it to validate, but whoever holds it could.

## What it holds

It reads the newest run of each workflow file in `jobs`, for the drafted commit and its pull
request. Every named job has to be there with the result `success`. A skipped job never counts, so
don't name one that is normally skipped. A check that some other service puts on the commit is in no
workflow file. It can't be named, and is never looked at. Name the jobs that run the tests, not a
summary that also passes when they are skipped.

A job is green also when it skipped the step that runs the tests. So every job needs the names of
those steps, spelled as the workflow file has them in `name:`. For a step without a name GitHub
shows `Run ` and the first line of its command. Every step of that name has to be there with the
result `success`. The receipt names the job, its steps, the run, the attempt and the job's page, so
anyone can look at the log it rests on.

| Reason | What happened |
| --- | --- |
| `job-not-passed`, `job-not-finished` | A named job failed, was skipped, still runs or isn't there |
| `step-not-passed` | A named job passed, but a step that is named for it was skipped, failed or isn't there |
| `github-unclear` | GitHub's answer lacks something that the receipt needs, such as the steps of a job |
| `changes-its-own-checks` | The build changes, adds or removes a file that decides how it is tested |
| `changes-existing-tests` | It changes, renames or removes a test that was there, or adds a file beside the tests that isn't named like a test |
| `was-for-another-branch`, `another-target-branch` | The pull request goes into another branch, or its branch was once offered to one. Other workflows could have run there |
| `pull-request-head-changed`, `pull-request-closed` | The pull request no longer shows this commit |
| `too-many-files`, `too-much-history` | There is more than GitHub lists at once |

Such a build isn't lost. Somebody else who never held the task looks at it and validates it under
their own name.

These files always decide how a build is tested, in any folder: everything under `.github/`,
`conftest.py`, the settings of pytest, tox, nox, coverage, jest, vitest, playwright, cypress, karma,
mocha and babel, `pyproject.toml`, `setup.cfg`, `package.json`, `Cargo.toml`, `pom.xml`,
`build.gradle`, `Makefile` and its like, folders of mocks, and whatever Python loads by itself or in
place of pytest. `PROTECTED` in `harness/ci_receipts.py` is the list.

A test is a file that is named like one, such as `test_fees.py`, `fees_test.go`, `fees.test.ts` or
`FeesTest.java`, and anything in a folder `test`, `tests`, `__tests__`, `spec`, `e2e`, `testdata`,
`__snapshots__` or `__fixtures__`. A new file that is named like a test is fine. A new helper or data
file there is held, because the older tests may load it. Name it in `tests` if that is safe.

In both settings a name without a slash counts in any folder, `*` also matches slashes, and case
never counts. They only add to what is held, except that a new file which `tests` names is fine.

## What its receipt doesn't prove

- **That the code is honest.** The tests run in one process with the code they test, and with the
  new tests. Code that is written to forge a result can do so.
- **That each test ran.** GitHub shows that a step ran and how it ended, and nothing about the tests
  in it. A step is green when it skipped some of them, and when its command hides a failure, as
  `|| true` does. Don't name a step with `continue-on-error`. To be sure of the tests, let the
  workflow have a step after them that reads the test report and fails if a test that has to run was
  skipped or is missing, and name that step too.
- **That the change is the right one.** GitHub ran the named jobs and they passed. Nobody read it.
- **That nothing else loosened the checks**, if `protected` doesn't name what matters. Look for
  scripts that the jobs run, lists of known failures, and locked versions of the test tools.
- **That the commit alone passes.** On a pull request GitHub usually tests the commit merged with its
  target branch. With `"event": "push"` it tests the commit alone. Then the workflow is the one in
  the commit, so a build that starts from an old commit is judged by its old checks.
