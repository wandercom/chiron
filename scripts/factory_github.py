#!/usr/bin/env python3
"""Let programs on this Mac read GitHub with a GitHub App's own hourly limit.

Reads go through the app. Everything else (pushing, opening, reviewing, merging)
keeps using the sign-in `gh` already has, so names and branch rules don't change.

  page ORG NAME print the address of GitHub's form for a new app NAME on ORG, filled in
  setup APP_ID ORG
                move the key you just downloaded somewhere private, and check it
  status        what is set up, which sign-in reads use, and both limits (REST and GraphQL)
  test REPO     read the same things both ways and compare (REPO is owner/name)
  use app|user  switch where reads go. `user` is how it worked before the app
  gh ARGS...    run gh. A read uses the app, anything else the usual sign-in.
                A read the app can't answer goes to the usual sign-in too.
  shim          write a small `gh` that a program can put first in its own PATH

The app's private key is written straight to a file only this account can read.
It is never printed, logged or passed on a command line.
"""

import base64
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

API = "https://api.github.com"
WEB = "https://github.com"
HOME = Path.home() / ".config" / "factory-github"
# The organisation and the app's name are this machine's configuration (app.json beside the
# key), never this file's.
# Reading only. GitHub adds "metadata" to every app.
PERMISSIONS = {
    "metadata": "read",
    "pull_requests": "read",
    "checks": "read",
    "statuses": "read",
    "actions": "read",
}
READ_COMMANDS = {
    ("pr", "view"),
    ("pr", "list"),
    ("pr", "checks"),
    ("pr", "diff"),
    ("run", "view"),
    ("run", "list"),
}
# With any other filter (an author, a label), `gh pr list` runs a search.
LIST_FLAGS = re.compile(
    r"(-R|--repo|-H|--head|-B|--base|-L|--limit|-s|--state|--json|-q|--jq|-t|--template)(=.*)?"
)
# Only what the app is allowed to see in full. Anything else keeps the usual
# sign-in, so nobody gets a shorter list than before. Searches aren't here: GitHub
# counts those apart from the hourly limit. Nor are reviews and deployments waiting
# for approval, because GitHub adds the asker's own to those.
READ_PATHS = re.compile(
    r"repos/[^/]+/[^/?]+/("
    r"pulls|pulls/\d+(/(commits|files|comments|requested_reviewers|merge))?|"
    r"issues/\d+/(comments|labels|events)|"
    r"commits/[^/?]+/(check-runs|check-suites|status|statuses|pulls)|"
    r"check-(runs|suites)/\d+(/(annotations|check-runs))?|"
    r"actions/runs(/\d+(/jobs|/attempts/\d+(/jobs)?)?)?|actions/jobs/\d+|"
    r"actions/workflows(/[^/?]+(/runs)?)?|"
    r"rules/branches/[^?]+)(\?.*)?"
)
SHIM = "#!/bin/sh\n# factory-github"
SECRET = re.compile(r"gh[a-z]_[A-Za-z0-9_.\-]+|github_pat_\w+|eyJ[\w\-]+\.[\w\-.]+")


class Problem(Exception):
    """Something to tell the person in one plain sentence."""


# ---------------------------------------------------------------- files


def private_dir():
    HOME.mkdir(parents=True, exist_ok=True)
    os.chmod(HOME, 0o700)


def write_private(name, text):
    """Replace a file in one step. It is private from its first byte."""
    private_dir()
    fd, temp = tempfile.mkstemp(dir=HOME, prefix=".new-")  # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, HOME / name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def read_json(name):
    try:
        value = json.loads((HOME / name).read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def note(text):
    """One line in the log, with anything that looks like a key taken out."""
    with contextlib.suppress(OSError):
        private_dir()
        line = SECRET.sub("[removed]", " ".join(str(text).split()))[:300]
        if (HOME / "log").exists() and (HOME / "log").stat().st_size > 1_000_000:
            os.replace(HOME / "log", HOME / "log.old")
        fd = os.open(HOME / "log", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as out:
            out.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + line + "\n")


@contextlib.contextmanager
def locked():
    private_dir()
    fd = os.open(HOME / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def mode():
    try:
        return "app" if (HOME / "mode").read_bytes().strip() == b"app" else "user"
    except OSError:
        return "user"


def use_user():
    """Back to how it was. Removing a file works on a full disk too."""
    with contextlib.suppress(FileNotFoundError):
        (HOME / "mode").unlink()


# ---------------------------------------------------------------- GitHub


def call(method, path, bearer=None):
    """Ask GitHub. curl reads the address and the key from its standard input,
    so neither shows in the list of running programs."""
    lines = [
        f'url = "{API}{path}"',
        f'request = "{method}"',
        'header = "Accept: application/vnd.github+json"',
        'header = "X-GitHub-Api-Version: 2022-11-28"',
        'user-agent = "factory-github"',
    ]
    if bearer:
        lines.append(f'header = "Authorization: Bearer {bearer}"')
    done = subprocess.run(
        [
            "curl",
            "--disable",
            "--silent",
            "--show-error",
            "--proto",
            "=https",
            "--max-time",
            "20",
            "--write-out",
            "\n%{http_code}",
            "--config",
            "-",
        ],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        errors="replace",
    )
    if done.returncode:
        raise Problem("GitHub couldn't be reached: " + SECRET.sub("[removed]", done.stderr.strip()))
    body, _, code = done.stdout.rpartition("\n")
    try:
        data = json.loads(body) if body.strip() else {}
    except ValueError:
        data = {}
    if not code.startswith("2"):
        said = data.get("message", "") if isinstance(data, dict) else ""
        raise Problem(f"GitHub answered {code}: {said}")
    return data


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def app_pass(app_id=None, key="key.pem"):
    """The app's own short pass, signed with its key. Good for nine minutes."""
    app_id = app_id or read_json("app.json").get("id")
    if not app_id:
        raise Problem("The app isn't set up on this Mac yet.")
    now = int(time.time())
    head = b64(b'{"alg":"RS256","typ":"JWT"}')
    body = b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode())
    signed = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(HOME / key)],
        input=(head + "." + body).encode(),
        capture_output=True,
    )
    if signed.returncode or not signed.stdout:
        raise Problem("The app's key on this Mac can't be used.")
    return f"{head}.{body}.{b64(signed.stdout)}"


def new_token(install, app_id=None, key="key.pem"):
    made = call("POST", f"/app/installations/{install}/access_tokens", app_pass(app_id, key))
    wrong = sorted(k for k, v in made.get("permissions", {}).items() if v != "read")
    if wrong:
        raise Problem(
            "The app may do more than read ({}), so it isn't used.".format(", ".join(wrong))
        )
    if not made.get("token"):
        raise Problem("GitHub gave no token.")
    return made["token"]


def app_token():
    """A one-hour read-only token, kept until five minutes before it ends."""

    def kept():
        saved = read_json("token.json")
        if saved.get("token") and saved.get("until", 0) > time.time() + 300:
            return saved["token"]
        return None

    token = kept()
    if token:
        return token
    with locked():
        token = kept()  # another program may have fetched one meanwhile
        if token:
            return token
        if read_json("failed.json").get("at", 0) > time.time() - 60:
            raise Problem("the last try failed under a minute ago")
        install = read_json("app.json").get("installation")
        if not install:
            raise Problem("The app isn't set up on this Mac yet.")
        # Room for the answer comes first: on a full disk, ask for nothing.
        write_private("token.json", json.dumps({"room": "x" * 400}))
        try:
            token = new_token(install)
        except Problem:
            write_private("failed.json", json.dumps({"at": time.time()}))
            raise
        write_private("token.json", json.dumps({"token": token, "until": time.time() + 3600}))
        return token


# ---------------------------------------------------------------- running gh


def real_gh():
    """The gh that was here before, never the small one `shim` writes."""
    given = os.environ.get("FACTORY_GH", "")
    folders = os.environ.get("PATH", "").split(os.pathsep) + ["/opt/homebrew/bin", "/usr/local/bin"]
    for found in [given] + [shutil.which("gh", path=f) for f in folders if f]:
        if found and os.access(found, os.X_OK):
            with open(found, "rb") as start:
                if not start.read(len(SHIM)) == SHIM.encode():
                    return found
    raise Problem("gh isn't installed here.")


def is_read(args):
    """True only for a call that is plainly a read the app can answer."""
    if any("@me" in a or "viewer" in a.lower() for a in args):
        return False  # the app is nobody, so it has no "me"
    if args[:2] == ["pr", "list"] and any(
        a.startswith("-") and not LIST_FLAGS.fullmatch(a) for a in args
    ):
        return False
    if tuple(args[:2]) in READ_COMMANDS:
        return not any(
            re.match(r"(--web|--watch|--search|-w|-S)", a)
            or re.search(r"\b(reviews|latestReviews)\b", a)
            for a in args
        )
    if not args or args[0] != "api":
        return False
    method, fields, target, graph, i = None, False, None, "", 1
    with_value = {"-q", "--jq", "-t", "--template", "-p", "--preview", "--cache"}
    while i < len(args):
        a = args[i]
        name, eq, value = a.partition("=")
        if a in ("--paginate", "--slurp", "-i", "--include", "--silent"):
            pass
        elif a in with_value:
            i += 1
        elif eq and name in with_value:
            pass
        elif a in ("-X", "--method"):
            i += 1
            method = args[i].upper() if i < len(args) else "?"
        elif eq and name == "--method":
            method = value.upper()
        elif re.fullmatch(r"-X[A-Za-z]+", a):
            method = a[2:].upper()
        elif a in ("-f", "-F", "--field", "--raw-field"):
            fields = True
            i += 1
            graph += (args[i] if i < len(args) else "") + "\n"
        elif eq and name in ("--field", "--raw-field"):
            fields = True
            graph += value + "\n"
        elif a.startswith("-"):
            return False  # a flag this doesn't know (a header, a host, an input)
        elif target is None:
            target = a
        else:
            return False
        i += 1
    if not target or "=@" in graph:  # a value read from a file or standard input
        return False
    path = target.lstrip("/")
    if path == "graphql":
        query, found = graph, re.search(r"(?:^|\n)query=\s*(.*)", graph, re.S)
        return bool(
            "#" not in graph
            and method in (None, "POST")
            and found
            and re.match(r"query\b|\{", found.group(1))
            and re.search(r"\brepository\s*\(", query)
            and not re.search(
                r"\b(mutation|subscription|search|organization|user|node|repositoryOwner|"
                r"issues?|reviews?|latestReviews|latestOpinionatedReviews|reviewThreads|timelineItems)\b",
                query,
            )
        )
    return bool((method == "GET" or (method is None and not fields)) and READ_PATHS.fullmatch(path))


def ask_as_app(gh, args, token):
    """Run gh with the app's token. If this program is stopped, so is that gh."""
    env = dict(os.environ, GH_TOKEN=token)
    child = subprocess.Popen(
        [gh] + args,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    def stop(number, _):
        child.send_signal(number)
        os._exit(128 + number)

    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    for number, was in before.items():
        if was != signal.SIG_IGN:  # a program started with nohup stays so
            signal.signal(number, stop)
    out, said = child.communicate()
    for number, was in before.items():
        signal.signal(number, was)
    return child.returncode, out, said


def forget(token):
    """Drop a token GitHub no longer takes, unless a newer one is already saved."""
    with contextlib.suppress(OSError), locked():
        if read_json("token.json").get("token") == token:
            (HOME / "token.json").unlink()


# ------------------------------------------------------- check results in pull request lists

# `gh pr view` and `gh pr list` fetch statusCheckRollup through the pull request's commits,
# which an app that may read checks but not contents is refused. The pull request carries the
# same rollup itself. For those two commands the app's gh reads everything else, this reads
# the rollup from the pull request, and the two are put together in
# gh's own shape. Anything it can't do the same way goes to the usual sign-in, as before.
ROLLUP_QUERY = """query($o:String!,$r:String!%s){repository(owner:$o,name:$r){%s}}"""
ROLLUP_ONE = """p%d:pullRequest(number:%d){statusCheckRollup{contexts(first:100%s){
pageInfo{hasNextPage endCursor}
nodes{__typename ... on CheckRun{name status conclusion startedAt completedAt detailsUrl
checkSuite{workflowRun{workflow{name}}}}
... on StatusContext{context state targetUrl createdAt}}}}}"""
ZERO_TIME = "0001-01-01T00:00:00Z"
ROLLUP_BATCH = 25


def rollup_request(args):
    """The `--json` place and fields of a rollup read this can answer, or None.

    That is `gh pr view N` or `gh pr list` with statusCheckRollup among the fields and nothing
    that shapes the output (--jq, --template, --web)."""
    if tuple(args[:2]) not in (("pr", "view"), ("pr", "list")):
        return None
    at, fields, numbers = None, None, []
    i = 2
    while i < len(args):
        a = args[i]
        if a == "--json" and i + 1 < len(args):
            at, fields = i + 1, args[i + 1].split(",")
            i += 2
            continue
        if a.startswith("--json="):
            at, fields = i, a[len("--json=") :].split(",")
        elif re.match(r"(-q|--jq|-t|--template|-w|--web)(=|$)", a):
            return None
        elif args[1] == "view" and not a.startswith("-") and args[i - 1] not in ("-R", "--repo"):
            numbers.append(a)
        i += 1
    if fields is None or "statusCheckRollup" not in fields:
        return None
    if args[1] == "view" and not (len(numbers) == 1 and re.fullmatch(r"[1-9][0-9]*", numbers[0])):
        return None  # a branch name or an address: gh works that out, so gh keeps it
    return at, fields


def shaped(node):
    """One context in the shape `gh --json statusCheckRollup` prints."""
    if node.get("__typename") == "CheckRun":
        run = ((node.get("checkSuite") or {}).get("workflowRun") or {}).get("workflow") or {}
        return {
            "__typename": "CheckRun",
            "name": node.get("name") or "",
            "workflowName": run.get("name") or "",
            "status": node.get("status") or "",
            "conclusion": node.get("conclusion") or "",
            "startedAt": node.get("startedAt") or ZERO_TIME,
            "completedAt": node.get("completedAt") or ZERO_TIME,
            "detailsUrl": node.get("detailsUrl") or "",
        }
    return {
        "__typename": node.get("__typename") or "",
        "context": node.get("context") or "",
        "state": node.get("state") or "",
        "targetUrl": node.get("targetUrl") or "",
        "startedAt": node.get("createdAt") or ZERO_TIME,
    }


def rollups(gh, token, owner, name, numbers, every_page):
    """{number: [contexts]} read from the pull requests themselves, as the app."""
    got, after = {n: [] for n in numbers}, {n: None for n in numbers}
    waiting = list(numbers)
    while waiting:
        batch, waiting = waiting[:ROLLUP_BATCH], waiting[ROLLUP_BATCH:]
        parts = [
            ROLLUP_ONE % (k, n, f',after:"{after[n]}"' if after[n] else "")
            for k, n in enumerate(batch)
        ]
        code, out, said = ask_as_app(
            gh,
            [
                "api",
                "graphql",
                "-f",
                "query=" + ROLLUP_QUERY % ("", " ".join(parts)),
                "-f",
                "o=" + owner,
                "-f",
                "r=" + name,
            ],
            token,
        )
        if code:
            raise Problem(
                said.decode(errors="replace").strip().splitlines()[-1]
                if said.strip()
                else f"exit {code}"
            )
        data = json.loads(out)
        if data.get("errors"):
            raise Problem(
                "GraphQL: " + "; ".join(e.get("message", "") for e in data["errors"])[:200]
            )
        repo = data["data"]["repository"]
        for k, n in enumerate(batch):
            rollup = (repo.get(f"p{k}") or {}).get("statusCheckRollup")
            if not rollup:
                continue
            got[n] += [shaped(x) for x in rollup["contexts"]["nodes"]]
            page = rollup["contexts"]["pageInfo"]
            if every_page and page.get("hasNextPage"):
                after[n] = page["endCursor"]
                waiting.append(n)
    return got


def gh_json(value):
    """What gh's --json prints when nobody reads it at a terminal.

    Compact, keys in order, no HTML escapes."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    # Go's encoder writes these two line separators as escapes even when it leaves HTML alone.
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029") + "\n"


def run_with_rollup(gh, args, token, found):
    """Answer a rollup read as the app. Returns (code, out, said) or raises Problem to fall back."""
    at, fields = found
    wanted = [f for f in fields if f != "statusCheckRollup"]
    asked = list(dict.fromkeys(wanted + ["number", "url"]))
    first = list(args)
    first[at] = ("--json=" if first[at].startswith("--json=") else "") + ",".join(asked)
    code, out, said = ask_as_app(gh, first, token)
    if code:
        raise Problem(
            said.decode(errors="replace").strip().splitlines()[-1]
            if said.strip()
            else f"exit {code}"
        )
    answer = json.loads(out)
    rows = answer if isinstance(answer, list) else [answer]
    places = {}
    for row in rows:
        m = re.fullmatch(r"https://github\.com/([^/]+)/([^/]+)/pull/(\d+)", row.get("url", ""))
        if not m:
            raise Problem("a pull request address this doesn't know")
        places.setdefault((m.group(1), m.group(2)), []).append(int(m.group(3)))
    checks = {}
    for (owner, name), numbers in places.items():
        for n, contexts in rollups(gh, token, owner, name, numbers, args[1] == "view").items():
            checks[(owner, name, n)] = contexts
    for row in rows:
        m = re.fullmatch(r"https://github\.com/([^/]+)/([^/]+)/pull/(\d+)", row["url"])
        row["statusCheckRollup"] = (
            checks.get((m.group(1), m.group(2), int(m.group(3)))) or []
        )  # gh prints [] too
        for extra in ("number", "url"):
            if extra not in fields:
                row.pop(extra, None)
    return 0, gh_json(answer).encode(), said


def run_gh(args):
    gh = real_gh()
    env = os.environ
    if (
        mode() != "app"
        or not is_read(args)
        or env.get("GH_TOKEN")
        or env.get("GITHUB_TOKEN")
        or env.get("GH_HOST", "github.com") != "github.com"
        or sys.stdout is None
        or sys.stderr is None
        or sys.stdout.isatty()
    ):
        os.execv(gh, [gh] + args)
    try:
        token = app_token()
    except (Problem, OSError, ValueError) as why:
        reason = f"no token: {why}"
    else:
        found = rollup_request(args)
        if found:
            try:
                code, out, said = run_with_rollup(gh, args, token, found)
            except (Problem, ValueError, KeyError, TypeError) as why:
                code, out, said = 1, b"", (f"rollup: {why}").encode()
        else:
            code, out, said = ask_as_app(gh, args, token)
        # `gh pr checks` ends with 1 or 8 for "failed" and "pending", which are answers.
        if code == 0 or (args[:2] == ["pr", "checks"] and code in (1, 8) and out.strip()):
            sys.stderr.buffer.write(said)
            try:
                sys.stdout.buffer.write(out)
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                os._exit(141)  # what gh itself gives when nobody reads on
            return code
        said = said.decode(errors="replace").strip()
        if re.search(r"HTTP 401|Bad credentials", said):
            forget(token)
        reason = said.splitlines()[-1] if said else f"exit {code}"
    note("gh {} fell back to the usual sign-in: {}".format(" ".join(args[:2]), reason))
    os.execv(gh, [gh] + args)


# ---------------------------------------------------------------- setup


def new_app_page(org, name):
    """GitHub's own form for a new app, with every setting already filled in."""
    wanted = {
        "name": name,
        "url": f"{WEB}/{org}",
        "public": "false",
        "webhook_active": "false",
        "description": (
            "Lets our factories read pull requests and checks. It can't change anything."
        ),
    }
    wanted.update(PERMISSIONS)
    return f"{WEB}/organizations/{org}/settings/apps/new?{urllib.parse.urlencode(wanted)}"


def newest_key(folder):
    """The key file GitHub just downloaded. Its text is never shown."""
    found = [
        p for p in Path(folder).glob("*.private-key*.pem") if p.is_file() and not p.is_symlink()
    ]
    if not found:
        raise Problem(
            f"There's no key ending in .private-key.pem in {folder}. On the app's page, "
            "press Generate a private key, then run this again."
        )
    return max(found, key=lambda p: p.stat().st_mtime)


def setup(app_id, org, folder=None):
    """Move the downloaded key somewhere private and check that it works."""
    if not re.fullmatch(r"[1-9][0-9]{0,18}", app_id):
        raise Problem("The App ID is the number at the top of the app's page.")
    given = newest_key(folder or Path.home() / "Downloads")
    text = given.read_text(errors="replace")
    if "PRIVATE KEY-----" not in text:
        raise Problem(f"{given.name} isn't a private key. Nothing was changed.")
    write_private("key.new", text)
    try:  # what works here now stays until the new app and key have passed every check
        slug = call("GET", "/app", app_pass(app_id, "key.new")).get("slug", "")
        install = find_install(app_id, "key.new", org)
        new_token(install, app_id, "key.new")
    except (Problem, OSError):
        (HOME / "key.new").unlink()
        raise
    use_user()  # nothing reads through the app until the tests pass again
    forget_all()
    os.replace(HOME / "key.new", HOME / "key.pem")
    write_private(
        "app.json",
        json.dumps({"id": int(app_id), "slug": slug, "installation": install, "org": org}),
    )
    given.unlink()
    print("The key works. It's saved for this account only, and the download is gone.")
    status()
    print("Reads still use your usual sign-in.")


def forget_all():
    for old in ("token.json", "failed.json"):
        with contextlib.suppress(FileNotFoundError):
            (HOME / old).unlink()


def configured_org():
    org = read_json("app.json").get("org") or os.environ.get("FACTORY_GITHUB_ORG", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", org or ""):
        raise Problem(
            "No organisation is set for the app on this machine. Run setup again with it."
        )
    return org


def find_install(app_id=None, key="key.pem", org=None):
    org = org or configured_org()
    here = [
        one
        for one in call("GET", "/app/installations", app_pass(app_id, key))
        if (one.get("account") or {}).get("login", "").lower() == org.lower()
    ]
    if not here:
        raise Problem(f"The app isn't installed on {org} yet. Install it, then run this again.")
    if here[0].get("repository_selection") != "all" or here[0].get("suspended_at"):
        raise Problem(
            "The app is installed on some repositories only, or is suspended. "
            "Choose All repositories on its install page, then run this again."
        )
    return here[0]["id"]


def refresh_install():
    """Follow the app if it was removed and installed again."""
    app, now = read_json("app.json"), find_install()
    if app.get("installation") != now:
        write_private("app.json", json.dumps(dict(app, installation=now)))
        forget_all()


# ---------------------------------------------------------------- status and test


def limit(env=None, kind="core"):
    asked = subprocess.run(
        [
            real_gh(),
            "api",
            "rate_limit",
            "--jq",
            f".resources.{kind} | [.remaining, .limit] | @tsv",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    found = asked.stdout.split()
    if asked.returncode or len(found) != 2 or not all(x.isdigit() for x in found):
        return None
    return int(found[0]), int(found[1])


def as_app():
    return dict(os.environ, GH_TOKEN=app_token())


def status():
    if read_json("app.json"):
        refresh_install()
    app = read_json("app.json")
    print("App: " + (app["slug"] + ", installed" if app else "not set up"))
    print("Reads use: " + ("the app" if mode() == "app" else "the usual sign-in"))
    for kind, label in (("core", "REST"), ("graphql", "GraphQL")):
        if app:
            print(
                "Left this hour, app, %s: %s of %s"
                % ((label,) + (limit(as_app(), kind) or ("?", "?")))
            )
        print(
            "Left this hour, usual sign-in, %s: %s of %s"
            % ((label,) + (limit(None, kind) or ("?", "?")))
        )


def same_both_ways(repo):
    """The reads the factories make, asked both ways. Returns those that differ."""
    if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo):
        raise Problem("Give the repository as owner/name.")
    gh, env = real_gh(), as_app()

    def ask(args, with_env=None):
        done = subprocess.run(
            [gh] + args, capture_output=True, text=True, env=with_env, stdin=subprocess.DEVNULL
        )
        return done.returncode, done.stdout, done.stderr

    code, out, said = ask(
        [
            "api",
            f"repos/{repo}/pulls?state=all&per_page=1",
            "--jq",
            '.[0] | "\\(.number) \\(.head.sha)"',
        ]
    )
    if code or not out.strip():
        raise Problem(f"The usual sign-in can't read a pull request in {repo}.")
    number, sha = out.split()
    base = f"repos/{repo}/"
    reads = {
        "one pull request": [
            "api",
            base + "pulls/" + number,
            "--jq",
            "[.state,.draft,.merged,.head.sha]",
        ],
        "its files": ["api", base + f"pulls/{number}/files", "--jq", "[.[].filename]"],
        "its comments": ["api", base + f"issues/{number}/comments", "--jq", "[.[].id]"],
        "its labels": ["api", base + f"issues/{number}/labels", "--jq", "[.[].name]"],
        "its checks": [
            "api",
            base + f"commits/{sha}/check-runs",
            "--jq",
            "[.check_runs[]|[.name,.conclusion]]|sort",
        ],
        "its statuses": [
            "api",
            base + f"commits/{sha}/status",
            "--jq",
            "[.state,.total_count]",
        ],
        "its workflow runs": [
            "api",
            base + "actions/runs?head_sha=" + sha,
            "--jq",
            "[.workflow_runs[].id]|sort",
        ],
        "the branch rules": ["api", base + "rules/branches/main", "--jq", "[.[].type]|sort"],
        "gh pr view": [
            "pr",
            "view",
            number,
            "-R",
            repo,
            "--json",
            "number,state,isDraft,headRefOid,reviewDecision,mergedAt,statusCheckRollup",
        ],
        "gh pr list": [
            "pr",
            "list",
            "-R",
            repo,
            "--json",
            "number,isDraft,headRefOid,statusCheckRollup",
        ],
    }
    differ = []
    for name, args in reads.items():
        if not is_read(args):
            differ.append(name + " (would not be sent through the app)")
            continue
        usual = ask(args)
        found = rollup_request(args)
        if found:  # as `gh` through this tool would answer it
            try:
                code, out, said = run_with_rollup(gh, args, env["GH_TOKEN"], found)
                app = (code, out.decode(), said.decode(errors="replace"))
            except (Problem, ValueError, KeyError, TypeError) as why:
                app = (1, "", f"rollup: {why}")
        else:
            app = ask(args, env)
        ok = usual[:2] == app[:2]
        print(f"{name:<20} {'same' if ok else 'DIFFERENT'}")
        if not ok:
            differ.append(name)
            print(f"    usual: exit {usual[0]} {usual[2].strip()[:160]}")
            print(f"    app:   exit {app[0]} {app[2].strip()[:160]}")
    # The app must not be able to write. An empty label list changes nothing if it could.
    code, _, said = ask(
        ["api", "-X", "POST", base + f"issues/{number}/labels", "--input", os.devnull], env
    )
    refused = code != 0 and "403" in said
    print(f"{'a write':<20} {'refused, as it should be' if refused else 'NOT REFUSED'}")
    if not refused:
        differ.append("a write was not refused")
    return differ


def shim():
    """A small gh. If this tool or its Python goes missing, it is just gh."""
    folder = HOME / "bin"
    private_dir()
    folder.mkdir(exist_ok=True)
    python, tool, gh = (
        shlex.quote(str(p)) for p in (sys.executable, Path(__file__).resolve(), real_gh())
    )
    small = folder / "gh"
    temp = folder / "gh.new"
    temp.write_text(
        f'{SHIM}\nif [ -z "$FACTORY_GH" ] && [ -x {python} ] && [ -r {tool} ]; then\n'
        f'  FACTORY_GH={gh} exec {python} -I {tool} gh "$@"\nfi\nexec {gh} "$@"\n'
    )
    os.chmod(temp, 0o700)
    os.replace(temp, small)
    print("Put this first in the PATH of the program that should use it, not in your shell:")
    print("  " + str(folder))


def main(argv):
    what, rest = (argv[0] if argv else "help"), argv[1:]
    try:
        if what == "gh":
            return run_gh(rest)
        if what == "page" and len(rest) == 2:
            print(new_app_page(*rest))
        elif what == "setup" and len(rest) == 2:
            setup(*rest)
        elif what == "status" and not rest:
            status()
        elif what == "test" and len(rest) == 1:
            differ = same_both_ways(rest[0])
            print("All the same." if not differ else "Don't switch yet: " + "; ".join(differ))
            return 1 if differ else 0
        elif what == "use" and rest in (["app"], ["user"]):
            if rest == ["app"]:
                refresh_install()
                app_token()
                write_private("mode", "app\n")
            else:
                use_user()
            print(
                "Reads now use "
                + ("the app." if rest == ["app"] else "the usual sign-in, as before.")
            )
        elif what == "shim" and not rest:
            shim()
        else:
            print(__doc__)
            return 0 if what in ("help", "-h", "--help") else 2
    except (Problem, OSError) as why:
        sys.stderr.write(SECRET.sub("[removed]", str(why)) + "\n")
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("\nStopped.\n")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
