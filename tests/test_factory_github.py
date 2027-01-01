"""Tests with a made-up key, a pretend GitHub and a pretend gh. No network."""

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "scripts" / "factory_github.py"
CURL = r"""#!/usr/bin/env python3
import json, os, re, sys, time
box = os.environ["BOX"]
with open(box + "/curl-argv", "a") as f: f.write(json.dumps(sys.argv) + "\n")
said = sys.stdin.read()
url = re.search(r'url = "([^"]*)"', said).group(1)
bearer = re.search(r"Bearer ([^\"]*)", said).group(1)
with open(box + "/asked", "a") as f: f.write(json.dumps([url, bearer]) + "\n")
world = json.load(open(box + "/world"))
def out(code, body): print(json.dumps(body) + "\n%d" % code, end=""); sys.exit()
if world.get("down"): sys.exit(6)
if world.get("bad_key"): out(401, {"message": "A JSON web token could not be decoded"})
if world.get("noise"): sys.stdout.buffer.write(b"\xff\xfe\n502"); sys.exit()
if url.endswith("/app"): out(200, {"slug": "made-up"})
if url.endswith("/app/installations"): out(200, world.get("installs", []))
if url.endswith("/access_tokens"):
    granted = world.get("permissions", {"metadata": "read"})
    out(201, {"token": "ghs_APPTOKEN", "permissions": granted})
out(404, {"message": "no"})
"""
GH = r"""#!/usr/bin/env python3
import json, os, sys
box = os.environ["BOX"]
token = os.environ.get("GH_TOKEN", "")
with open(box + "/gh-calls", "a") as f: f.write(json.dumps([sys.argv[1:], token]) + "\n")
world = json.load(open(box + "/world"))
if "rate_limit" in sys.argv: print("4000\t5000"); sys.exit()
if token == "ghs_APPTOKEN" and world.get("app_says"):
    sys.stderr.write(world["app_says"] + "\n")
    print("half an answer")
    sys.exit(world.get("app_exit", 1))
print("answer by " + ("app" if token == "ghs_APPTOKEN" else "user"))
sys.exit(world.get("exit", 0))
"""

INSTALL = {"id": 77, "account": {"login": "Example-Org"}, "repository_selection": "all"}


class Case(unittest.TestCase):
    def setUp(self):
        self.box = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.box, True)
        (self.box / "bin").mkdir()
        (self.box / "home" / "Downloads").mkdir(parents=True)
        for name, text in (("curl", CURL), ("gh", GH)):
            p = self.box / "bin" / name
            p.write_text(text)
            p.chmod(0o755)
        self.world(
            installs=[
                {"id": 77, "account": {"login": "Example-Org"}, "repository_selection": "all"}
            ]
        )
        self.env = {
            "PATH": "{}:{}".format(self.box / "bin", os.environ["PATH"]),
            "HOME": str(self.box / "home"),
            "BOX": str(self.box),
        }
        self.store = self.box / "home" / ".config" / "factory-github"
        made = str(self.box / "home/Downloads/made-up.2026-12-30.private-key.pem")
        # LibreSSL, on every Mac, has no -traditional and writes this older format by itself.
        if subprocess.run(
            ["openssl", "genrsa", "-traditional", "-out", made, "2048"], capture_output=True
        ).returncode:
            subprocess.run(
                ["openssl", "genrsa", "-out", made, "2048"], check=True, capture_output=True
            )
        self.key = next((self.box / "home/Downloads").iterdir()).read_text()

    def world(self, **facts):
        (self.box / "world").write_text(json.dumps(facts))

    def run_tool(self, *args, **env):
        return subprocess.run(
            [sys.executable, "-I", str(TOOL), *args],
            capture_output=True,
            text=True,
            env=dict(self.env, **env),
            stdin=subprocess.DEVNULL,
        )

    def ready(self):
        done = self.run_tool("setup", "123", "example-org")
        self.assertEqual(done.returncode, 0, done.stderr)
        done = self.run_tool("use", "app")
        self.assertEqual(done.returncode, 0, done.stderr)
        for name in ("gh-calls", "asked"):
            (self.box / name).unlink(missing_ok=True)

    def calls(self, name="gh-calls"):
        p = self.box / name
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class Setup(Case):
    def test_key_is_private_moved_and_never_shown(self):
        done = self.run_tool("setup", "123", "example-org")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.store / "key.pem").read_text(), self.key)
        self.assertEqual(list((self.box / "home/Downloads").iterdir()), [])
        for p in self.store.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p.name)
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
        shown = done.stdout + done.stderr + (self.box / "curl-argv").read_text()
        inside = self.key.splitlines()[1:-1]
        self.assertFalse([x for x in inside if x in shown])
        self.assertNotIn("ghs_", shown)
        self.assertNotIn("eyJ", shown)
        self.assertIn("usual sign-in", done.stdout)

    def test_pass_is_signed_by_the_key(self):
        self.run_tool("setup", "123", "example-org")
        head, body, sig = self.calls("asked")[0][1].split(".")

        def pad(s):
            return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

        claims = json.loads(pad(body))
        self.assertEqual(claims["iss"], "123")
        self.assertLessEqual(claims["exp"] - claims["iat"], 600)
        (self.box / "sig").write_bytes(pad(sig))
        (self.box / "msg").write_text(head + "." + body)
        subprocess.run(
            [
                "openssl",
                "rsa",
                "-in",
                str(self.store / "key.pem"),
                "-pubout",
                "-out",
                str(self.box / "pub"),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-verify",
                str(self.box / "pub"),
                "-signature",
                str(self.box / "sig"),
                str(self.box / "msg"),
            ],
            check=True,
            capture_output=True,
        )

    def test_wrong_number_keeps_the_download(self):
        self.world(bad_key=True)
        done = self.run_tool("setup", "999", "example-org")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(list((self.box / "home/Downloads").iterdir())), 1)
        self.assertNotIn("PRIVATE KEY", done.stdout + done.stderr)

    def test_not_installed_changes_nothing_then_works(self):
        self.world(installs=[])
        done = self.run_tool("setup", "123", "example-org")
        self.assertEqual(done.returncode, 1)
        self.assertIn("isn't installed", done.stderr)
        self.assertFalse((self.store / "key.pem").exists())
        self.world(installs=[INSTALL])
        self.assertEqual(self.run_tool("setup", "123", "example-org").returncode, 0)
        self.assertEqual(json.loads((self.store / "app.json").read_text())["installation"], 77)
        self.assertFalse((self.store / "mode").exists())

    def test_installed_again_gets_a_new_number_and_token(self):
        self.ready()
        self.world(installs=[dict(INSTALL, id=88)])
        self.assertEqual(self.run_tool("status").returncode, 0)
        self.assertEqual(json.loads((self.store / "app.json").read_text())["installation"], 88)
        self.assertTrue(any("/88/access_tokens" in x[0] for x in self.calls("asked")))

    def test_an_app_that_can_write_is_refused(self):
        self.world(
            installs=[
                {"id": 77, "account": {"login": "example-org"}, "repository_selection": "all"}
            ],
            permissions={"contents": "write"},
        )
        done = self.run_tool("setup", "123", "example-org")
        self.assertEqual(done.returncode, 1)
        self.assertIn("more than read", done.stderr)
        self.assertEqual(self.run_tool("use", "app").returncode, 1)
        self.assertFalse((self.store / "token.json").exists())

    def test_some_repositories_only_is_refused(self):
        self.world(
            installs=[
                {"id": 77, "account": {"login": "example-org"}, "repository_selection": "selected"}
            ]
        )
        done = self.run_tool("setup", "123", "example-org")
        self.assertEqual(done.returncode, 1)
        self.assertIn("All repositories", done.stderr)

    def test_a_bad_second_key_keeps_the_first_working(self):
        self.ready()
        new = self.box / "home/Downloads/other.2026-12-31.private-key.pem"
        other = subprocess.run(
            ["openssl", "genrsa", "2048"], check=True, capture_output=True, text=True
        ).stdout
        new.write_text(other)
        for trouble in (
            {"bad_key": True},
            {"down": True},
            {"installs": []},
            {"installs": [dict(INSTALL, repository_selection="selected")]},
            {"installs": [INSTALL], "permissions": {"contents": "write"}},
        ):
            self.world(**trouble)
            self.assertEqual(self.run_tool("setup", "555", "example-org").returncode, 1, trouble)
            self.assertEqual((self.store / "key.pem").read_text(), self.key)
            self.assertEqual(json.loads((self.store / "app.json").read_text())["id"], 123)
            self.assertEqual((self.store / "mode").read_text(), "app\n")
            self.assertTrue(new.exists())
            self.assertFalse((self.store / "key.new").exists())
        self.world(installs=[INSTALL])
        self.assertEqual(self.run_tool("setup", "555", "example-org").returncode, 0)
        self.assertEqual((self.store / "key.pem").read_text(), other)
        self.assertEqual(
            self.run_tool("gh", *Reads.READ).stdout, "answer by user\n"
        )  # off until switched on
        self.run_tool("use", "app")
        self.world()
        self.assertEqual(self.run_tool("gh", *Reads.READ).stdout, "answer by app\n")

    def test_no_download(self):
        next((self.box / "home/Downloads").iterdir()).unlink()
        self.assertIn("Generate a private key", self.run_tool("setup", "123", "example-org").stderr)


class Reads(Case):
    READ = ["api", "repos/a/b/pulls/1/files", "--jq", ".[]"]

    def test_read_uses_the_app_and_write_does_not(self):
        self.ready()
        self.assertEqual(self.run_tool("gh", *self.READ).stdout, "answer by app\n")
        for write in (
            ["pr", "merge", "1"],
            ["pr", "create"],
            ["api", "-X", "PUT", "repos/a/b/pulls/1/merge"],
            ["api", "repos/a/b/issues/1/labels", "-f", "x=y"],
            ["api", "repos/a/b/pulls", "--input", "x"],
            ["api", "graphql", "-f", "query=mutation { x }"],
            ["repo", "delete", "a/b"],
            ["api", "user"],
            ["api", "repos/a/b/contents/x"],
            ["auth", "token"],
            ["api", "repos/a/b"],
            ["search", "prs", "x"],
            ["api", "search/issues?q=org:a"],
            ["api", "orgs/a/repos"],
            ["api", "repos/a/b/issues?state=open"],
            ["pr", "view", "1", "--json", "viewerDidAuthor"],
            ["api", "graphql", "-f", "query={ repository(owner:1,name:2){ viewerPermission } }"],
            [
                "api",
                "graphql",
                "-F",
                "n=@-",
                "-f",
                "query=query($n:Int){ repository(owner:1) { id } }",
            ],
            ["pr", "checks", "1", "--watch"],
            ["pr", "list", "--search", "x"],
            ["pr", "list", "--author", "x"],
            ["pr", "list", "-lbug"],
            ["pr", "view", "1", "--json", "state,reviews"],
            ["pr", "list", "--json=latestReviews"],
            [
                "api",
                "graphql",
                "-f",
                "query={ repository(owner:1,name:2){ pullRequest(number:1){ "
                "reviewThreads { id } } } }",
            ],
            [
                "api",
                "graphql",
                "-f",
                'query={ repository(owner:"#",name:2){ id } search(query:"x"){ id } }',
            ],
            ["pr", "list", "--draft"],
            ["api", "repos/a/b/pulls/1/reviews"],
            ["api", "repos/a/b/issues/1/timeline"],
            ["api", "repos/a/b/actions/runs/5/pending_deployments"],
            [
                "api",
                "graphql",
                "-f",
                "query={ repository(owner:1,name:2){ id } repositoryOwner(login:3){ id } }",
            ],
        ):
            self.assertEqual(self.run_tool("gh", *write).stdout, "answer by user\n", write)

    def test_switched_off_never_asks_for_a_token(self):
        self.ready()
        self.run_tool("use", "user")
        self.assertEqual(self.run_tool("gh", *self.READ).stdout, "answer by user\n")
        self.assertEqual(self.calls("asked"), [])

    def test_a_refusal_goes_back_to_the_usual_sign_in_once(self):
        for said in (
            "gh: Resource not accessible by integration (HTTP 403)",
            "gh: Not Found (HTTP 404)",
            "gh: Validation Failed (HTTP 422)",
            "gh: API rate limit exceeded (HTTP 403)",
            "GraphQL: Could not resolve to a Repository",
        ):
            with self.subTest(said):
                self.setUp()
                self.ready()
                self.world(app_says=said)
                done = self.run_tool("gh", *self.READ)
                self.assertEqual((done.returncode, done.stdout), (0, "answer by user\n"))
                self.assertEqual(len(self.calls()), 2)

    def test_an_answer_with_a_failing_exit_code_stands(self):
        self.ready()
        self.world(exit=8)
        done = self.run_tool("gh", "pr", "checks", "1")
        self.assertEqual((done.returncode, done.stdout), (8, "answer by app\n"))

    def test_other_reads_the_factories_make_use_the_app(self):
        self.ready()
        for read in (
            ["pr", "view", "1", "-R", "a/b", "--json", "state"],
            ["api", "repos/{owner}/{repo}/pulls?state=open"],
            ["api", "/repos/a/b/commits/abc/check-runs", "-X", "GET", "-f", "per_page=100"],
            ["api", "repos/a/b/rules/branches/main"],
            ["pr", "list", "-R", "a/b", "--state=open", "-L", "9", "--json", "number"],
            ["api", "repos/a/b/actions/runs/5/jobs"],
            ["api", "repos/a/b/actions/runs?head_sha=x"],
            ["api", "graphql", "-f", "query=query { repository(owner:1,name:2) { id } }"],
        ):
            self.assertEqual(self.run_tool("gh", *read).stdout, "answer by app\n", read)

    def test_a_caller_with_its_own_token_or_host_keeps_it(self):
        self.ready()
        self.assertEqual(self.run_tool("gh", *self.READ, GH_TOKEN="own").stdout, "answer by user\n")
        self.assertEqual(
            self.run_tool("gh", *self.READ, GITHUB_TOKEN="own").stdout, "answer by user\n"
        )
        self.assertEqual(
            self.run_tool("gh", *self.READ, GH_HOST="ghe.example.com").stdout, "answer by user\n"
        )

    def test_github_down_goes_back_and_does_not_hammer(self):
        self.ready()
        (self.store / "token.json").unlink()
        self.world(down=True)
        for _ in range(3):
            self.assertEqual(self.run_tool("gh", *self.READ).stdout, "answer by user\n")
        self.assertEqual(len(self.calls("asked")), 1)

    def test_ended_token_is_renewed_and_shared(self):
        self.ready()
        (self.store / "token.json").write_text(
            json.dumps({"token": "ghs_OLD", "until": time.time() + 10})
        )
        procs = [
            subprocess.Popen(
                [sys.executable, "-I", str(TOOL), "gh", *self.READ],
                env=self.env,
                stdout=subprocess.PIPE,
            )
            for _ in range(8)
        ]
        self.assertEqual({p.communicate()[0] for p in procs}, {b"answer by app\n"})
        self.assertEqual(len(self.calls("asked")), 1)

    def test_log_holds_no_token(self):
        self.ready()
        self.world(app_says="Bad credentials ghs_APPTOKEN eyJabc.def.ghi (HTTP 401)")
        self.run_tool("gh", *self.READ)
        log = (self.store / "log").read_text()
        self.assertIn("fell back", log)
        self.assertNotIn("ghs_", log)
        self.assertNotIn("eyJ", log)

    def test_shim_does_not_call_itself(self):
        self.ready()
        self.run_tool("shim")
        done = subprocess.run(
            ["gh", *self.READ],
            capture_output=True,
            text=True,
            timeout=20,
            env=dict(self.env, PATH="{}:{}".format(self.store / "bin", self.env["PATH"])),
        )
        self.assertEqual(done.stdout, "answer by app\n", done.stderr)

    def shim_run(self, folder, *args):
        return subprocess.run(
            [str(folder / "gh"), *args],
            capture_output=True,
            text=True,
            timeout=20,
            env=dict(self.env, PATH="{}:{}".format(folder, self.env["PATH"])),
        )

    def test_shim_copied_linked_or_without_its_tool_is_still_gh(self):
        self.ready()
        self.run_tool("shim")
        for how in ("copy", "link", "gone"):
            with self.subTest(how):
                folder = self.box / how
                folder.mkdir()
                text = (self.store / "bin/gh").read_text()
                if how == "link":
                    (folder / "gh").symlink_to(self.store / "bin/gh")
                else:
                    (folder / "gh").write_text(
                        text.replace(str(TOOL), "/nowhere") if how == "gone" else text
                    )
                    (folder / "gh").chmod(0o755)
                self.assertEqual(
                    self.shim_run(folder, "pr", "merge", "1").stdout, "answer by user\n"
                )

    def test_pr_401_does_not_throw_the_token_away(self):
        self.ready()
        self.world(app_says="gh: Not Found repos/a/b/pulls/401 (HTTP 404)")
        self.run_tool("gh", "api", "repos/a/b/pulls/401")
        self.assertTrue((self.store / "token.json").exists())

    def test_nobody_reading_on_gives_no_traceback(self):
        self.ready()
        done = subprocess.run(
            [
                "bash",
                "-c",
                '"$0" -I "$1" gh api repos/a/b/pulls | true; echo ${PIPESTATUS[0]}',
                sys.executable,
                str(TOOL),
            ],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertNotIn("Traceback", done.stderr)

    def test_a_token_github_refuses_is_dropped(self):
        self.ready()
        self.world(app_says="gh: Bad credentials (HTTP 401)")
        self.assertEqual(self.run_tool("gh", *self.READ).stdout, "answer by user\n")
        self.assertFalse((self.store / "token.json").exists())

    def test_closed_output_still_runs_a_write(self):
        self.ready()
        for how in ("user", "app"):
            self.run_tool("use", how)
            (self.box / "gh-calls").unlink(missing_ok=True)
            subprocess.run(
                ["sh", "-c", '"$0" -I "$1" gh pr merge 1 >&-', sys.executable, str(TOOL)],
                env=self.env,
                capture_output=True,
            )
            self.assertEqual(self.calls(), [[["pr", "merge", "1"], ""]])

    def test_garbled_answers_and_files_go_back_to_the_usual_sign_in(self):
        self.ready()
        (self.store / "token.json").unlink()
        self.world(noise=True)
        self.assertEqual(self.run_tool("gh", *self.READ).stdout, "answer by user\n")
        (self.store / "mode").write_bytes(b"\xff\xfe")
        self.assertEqual(self.run_tool("gh", "pr", "merge", "1").stdout, "answer by user\n")

    def test_the_comparison_says_no_to_a_difference_or_an_accepted_write(self):
        self.ready()
        gh = self.box / "bin/gh"
        for same, refuse, code in ((1, 1, 0), (0, 1, 1), (1, 0, 1)):
            gh.write_text(
                r"""#!/usr/bin/env python3
import json, os, sys
args, app = sys.argv[1:], bool(os.environ.get("GH_TOKEN"))
said = " ".join(args)
if "state=all" in said: print("1 abc"); sys.exit()
if "POST" in args:
    if REFUSE: sys.stderr.write("HTTP 403\n"); sys.exit(1)
    sys.exit(0)
if args[:2] in (["pr", "view"], ["pr", "list"]):
    fields = args[args.index("--json") + 1].split(",")
    row = {"number": 1, "url": "https://github.com/a/b/pull/1", "state": "OPEN", "isDraft": False,
           "headRefOid": "a" * 40, "reviewDecision": "", "mergedAt": None, "statusCheckRollup": []}
    if app and not SAME: row["headRefOid"] = "b" * 40
    row = {f: row[f] for f in fields}
    out = row if args[1] == "view" else [row]
    print(json.dumps(out, sort_keys=True, separators=(",", ":")))
    sys.exit()
if args[:2] == ["api", "graphql"]:
    head = "a" * 40 if (not app or SAME) else "b" * 40
    answer = {"p0": {"headRefOid": head, "statusCheckRollup": None}}
    print(json.dumps({"data": {"repository": answer}})); sys.exit()
print("usual" if (not app or SAME) else "app")
""".replace("REFUSE", str(refuse)).replace("SAME", str(same))
            )
            done = self.run_tool("test", "a/b")
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)

    def test_use_user_removes_the_switch(self):
        self.ready()
        self.assertEqual(self.run_tool("use", "user").returncode, 0)
        self.assertFalse((self.store / "mode").exists())

    def test_stopping_it_stops_gh_and_nohup_holds(self):
        self.ready()
        slow = self.box / "bin/gh"
        slow.write_text('#!/bin/sh\necho $$ > "$BOX/pid"\nsleep 2\necho done | tee "$BOX/done"\n')
        for number, hold in ((15, ""), (1, "trap '' HUP; ")):
            (self.box / "pid").unlink(missing_ok=True)
            run = subprocess.Popen(
                [
                    "sh",
                    "-c",
                    hold + 'exec "$0" -I "$1" gh api repos/a/b/pulls',
                    sys.executable,
                    str(TOOL),
                ],
                env=self.env,
                stdout=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 20
            while not (self.box / "pid").exists() or not (self.box / "pid").read_text():
                if time.monotonic() > deadline or run.poll() is not None:
                    run.kill()
                    self.fail("gh never started under the tool")
                time.sleep(0.05)
            run.send_signal(number)
            out = run.communicate()[0]
            if hold:
                self.assertEqual(out, "done\n")
            else:
                self.assertNotEqual(run.returncode, 0)
                time.sleep(2.5)
                self.assertFalse((self.box / "done").exists())


ROLLUP_GH = r"""#!/usr/bin/env python3
import base64, json, os, re, sys
box = os.environ["BOX"]
args = sys.argv[1:]
token = os.environ.get("GH_TOKEN", "")
with open(box + "/gh-calls", "a") as f: f.write(json.dumps([args, token]) + "\n")
world = json.load(open(box + "/world"))
if "rate_limit" in args: print("4000\t5000"); sys.exit()
prs = world["prs"]  # number -> list of contexts as GitHub's GraphQL gives them
def head(n, moved=0):
    return "%040x" % (int(n) * 1000 + moved)
def rollup_id(oid):  # what GitHub gives: a node id whose body names the commit
    body = b"\x93\x00\xce\x01\x02\x03\x04\xda\x00\x28" + oid.encode()
    return "SCR_" + base64.urlsafe_b64encode(body).decode().rstrip("=")
def pr_row(n, fields):
    row = {"number": int(n), "url": "https://github.com/example-org/tool/pull/" + n,
           "isDraft": False,
           "headRefOid": head(n), "title": "made-up <&> change"}
    return {f: row[f] for f in fields}
if args[:2] in (["pr", "view"], ["pr", "list"]):
    fields = next(a.split("=", 1)[1] if a.startswith("--json=") else args[i + 1]
                  for i, a in enumerate(args) if a.startswith("--json")).split(",")
    if token == "ghs_APPTOKEN" and "statusCheckRollup" in fields:
        sys.stderr.write("GraphQL: Resource not accessible by integration "
                         "(repository.pullRequest.statusCheckRollup.nodes.0)\n")
        sys.exit(1)
    if token == "ghs_APPTOKEN" and world.get("app_list_fails"):
        sys.stderr.write("gh: Server Error (HTTP 502)\n"); sys.exit(1)
    if "statusCheckRollup" in fields:
        sys.stdout.write(world["usual"][args[1]]); sys.exit()
    numbers = [args[2]] if args[1] == "view" else sorted(prs, key=int)
    rows = [pr_row(n, fields) for n in numbers]
    sys.stderr.write("hint: a note gh writes\n")
    print(json.dumps(rows[0] if args[1] == "view" else rows, sort_keys=True, separators=(",", ":")))
    sys.exit()
if args[:2] == ["api", "graphql"]:
    if world.get("graphql_error"):
        print(json.dumps({"errors": [{"message": "Resource not accessible by integration"}]}))
        sys.exit(0)
    query = next(a[6:] for a in args if a.startswith("query="))
    done = box + "/graphql-calls"
    seen = len(open(done).read().splitlines()) if os.path.exists(done) else 0
    moved = 1 if seen < world.get("head_moves", 0) else 0
    odd = world.get("odd")
    data = {}
    asked = (r'(p\d+):pullRequest\(number:(\d+)\)\{headRefOid statusCheckRollup\{id\s*'
             r'contexts\(first:100(?:,after:"(\d+)")?\)')
    for alias, n, after in re.findall(asked, query):
        every = prs[n]
        start = int(after or 0)
        page = every[start:start + 100]
        info = {"hasNextPage": start + 100 < len(every),
                "endCursor": "0" if odd == "stuck_cursor" else str(start + 100)}
        contexts = {"nodes": "nope" if odd == "nodes" else page, "pageInfo": info}
        oid = head(n, 1) if odd == "other_commit" else head(n, moved)
        rid = "SCR_opaque" if odd == "opaque_id" else rollup_id(oid)
        rollup = {"id": rid, "contexts": contexts} if every else None
        if odd == "null_rollup":
            rollup = None
        data[alias] = {"headRefOid": head(n, moved), "statusCheckRollup": rollup}
        if odd == "no_alias":
            data.pop(alias)
        if odd == "no_rollup":
            data[alias].pop("statusCheckRollup")
    with open(box + "/graphql-calls", "a") as f: f.write(json.dumps(sorted(data)) + "\n")
    print(json.dumps({"data": {"repository": data}})); sys.exit()
print("answer by " + ("app" if token == "ghs_APPTOKEN" else "user"))
"""

RUN = {
    "__typename": "CheckRun",
    "name": "verify <x> & y",
    "status": "COMPLETED",
    "conclusion": "SUCCESS",
    "startedAt": "2027-01-01T10:00:00Z",
    "completedAt": "2027-01-01T10:05:00Z",
    "detailsUrl": "https://example.invalid/run/1",
    "checkSuite": {"workflowRun": {"workflow": {"name": "gate"}}},
}
QUEUED = {
    "__typename": "CheckRun",
    "name": "later\u2028line",
    "status": "QUEUED",
    "conclusion": None,
    "startedAt": None,
    "completedAt": None,
    "detailsUrl": None,
    "checkSuite": None,
}
STATUS = {
    "__typename": "StatusContext",
    "context": "ci/made-up",
    "state": "PENDING",
    "targetUrl": None,
    "createdAt": "2027-01-01T09:00:00Z",
}
SHAPED_RUN = {
    "__typename": "CheckRun",
    "completedAt": "2027-01-01T10:05:00Z",
    "conclusion": "SUCCESS",
    "detailsUrl": "https://example.invalid/run/1",
    "name": "verify <x> & y",
    "startedAt": "2027-01-01T10:00:00Z",
    "status": "COMPLETED",
    "workflowName": "gate",
}
SHAPED_QUEUED = {
    "__typename": "CheckRun",
    "completedAt": "0001-01-01T00:00:00Z",
    "conclusion": "",
    "detailsUrl": "",
    "name": "later\u2028line",
    "startedAt": "0001-01-01T00:00:00Z",
    "status": "QUEUED",
    "workflowName": "",
}
SHAPED_STATUS = {
    "__typename": "StatusContext",
    "context": "ci/made-up",
    "startedAt": "2027-01-01T09:00:00Z",
    "state": "PENDING",
    "targetUrl": "",
}


def as_gh(value):
    """What gh prints for --json: compact, keys sorted, no HTML escapes, line separators escaped."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.replace("\u2028", "\\u2028") + "\n"


class Rollup(Case):
    """gh pr view/list with statusCheckRollup: the rollup comes from the pull request itself."""

    def setUp(self):
        super().setUp()
        (self.box / "bin" / "gh").write_text(ROLLUP_GH)

    def rollup_world(self, prs, **more):
        view = {"number": 5, "statusCheckRollup": [SHAPED_RUN, SHAPED_QUEUED, SHAPED_STATUS]}
        self.world(
            installs=[INSTALL], prs=prs, usual={"view": as_gh(view), "list": "usual list\n"}, **more
        )

    def ready(self):
        self.rollup_world({"5": [RUN, QUEUED, STATUS]})
        super().ready()

    def test_view_reads_the_rollup_as_the_app_and_prints_what_gh_prints(self):
        self.ready()
        done = self.run_tool(
            "gh", "pr", "view", "5", "-R", "example-org/tool", "--json", "number,statusCheckRollup"
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            done.stdout,
            as_gh({"number": 5, "statusCheckRollup": [SHAPED_RUN, SHAPED_QUEUED, SHAPED_STATUS]}),
        )
        self.assertIn("<x> & y", done.stdout)  # no HTML escapes
        self.assertIn("\\u2028", done.stdout)
        self.assertIn("hint: a note gh writes", done.stderr)
        self.assertEqual(
            {t for _, t in self.calls()}, {"ghs_APPTOKEN"}
        )  # nothing on the usual sign-in
        first = self.calls()[0][0]
        self.assertNotIn("statusCheckRollup", first[first.index("--json") + 1])
        self.assertFalse((self.store / "log").exists())

    def test_fields_it_added_are_taken_out_and_asked_ones_kept(self):
        self.ready()
        for fields, keys in (
            ("statusCheckRollup", ["statusCheckRollup"]),
            ("url,statusCheckRollup,title", ["statusCheckRollup", "title", "url"]),
        ):
            done = self.run_tool("gh", "pr", "view", "5", "--json=" + fields)
            self.assertEqual(sorted(json.loads(done.stdout)), keys, done.stderr)

    def test_list_reads_every_pull_request_in_batches_and_keeps_gh_order(self):
        prs = {str(n): ([RUN] if n % 2 else []) for n in range(1, 31)}
        self.rollup_world(prs)
        Case.ready(self)
        done = self.run_tool(
            "gh",
            "pr",
            "list",
            "-R",
            "example-org/tool",
            "--json",
            "number,isDraft,statusCheckRollup",
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        rows = json.loads(done.stdout)
        self.assertEqual([r["number"] for r in rows], list(range(1, 31)))
        self.assertEqual(rows[0]["statusCheckRollup"], [SHAPED_RUN])
        self.assertEqual(
            rows[1]["statusCheckRollup"], []
        )  # gh prints [] when a change has no checks (seen live)
        self.assertEqual(
            len((self.box / "graphql-calls").read_text().splitlines()), 2
        )  # 25 and then 5
        self.assertEqual({t for _, t in self.calls()}, {"ghs_APPTOKEN"})

    def test_view_reads_every_page_and_list_only_the_first(self):
        many = [dict(RUN, name=f"check {i}") for i in range(230)]
        self.rollup_world({"5": many, "6": many})
        Case.ready(self)
        view = json.loads(
            self.run_tool("gh", "pr", "view", "5", "--json", "statusCheckRollup").stdout
        )
        self.assertEqual(len(view["statusCheckRollup"]), 230)
        listed = json.loads(
            self.run_tool("gh", "pr", "list", "--json", "number,statusCheckRollup").stdout
        )
        self.assertEqual([len(r["statusCheckRollup"]) for r in listed], [100, 100])

    def test_shapes_it_does_not_answer_go_straight_to_gh(self):
        for args in (
            ["pr", "view", "5", "--json", "statusCheckRollup", "--jq", ".number"],
            ["pr", "view", "5", "--json", "statusCheckRollup", "-q.number"],
            ["pr", "view", "5", "--json", "statusCheckRollup", "-t", "{{.number}}"],
            ["pr", "view", "5", "--json", "statusCheckRollup", "-t{{.number}}"],
            ["pr", "view", "5", "--json", "number", "--json", "statusCheckRollup"],
            ["pr", "view", "5", "--json", "statusCheckRollup", "--comments"],
            ["pr", "view", "some-branch", "--json", "statusCheckRollup"],
            ["pr", "list", "--json", "statusCheckRollup", "--jq", ".[].number"],
        ):
            with self.subTest(args=args):
                self.setUp()
                self.ready()
                done = self.run_tool("gh", *args)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.calls(), [[args, ""]])  # gh alone, as the usual sign-in
                self.assertFalse((self.box / "asked").exists())  # no token was even asked for
                line = (self.store / "log").read_text().splitlines()[-1]
                self.assertRegex(
                    line,
                    r"^\S+ gh pr (view|list) went to the usual sign-in: a shape the app path",
                )

    def test_anything_incomplete_or_unexpected_goes_to_the_usual_sign_in(self):
        many = [dict(RUN, name=f"check {i}") for i in range(230)]
        for args, prs, world in (
            (
                ["pr", "view", "5", "--json", "number,statusCheckRollup"],
                None,
                {"graphql_error": True},
            ),
            (["pr", "list", "--json", "number,statusCheckRollup"], None, {"app_list_fails": True}),
            (["pr", "view", "5", "--json", "statusCheckRollup"], None, {"odd": "no_alias"}),
            (["pr", "view", "5", "--json", "statusCheckRollup"], None, {"odd": "no_rollup"}),
            (["pr", "view", "5", "--json", "statusCheckRollup"], None, {"odd": "nodes"}),
            (
                ["pr", "view", "5", "--json", "statusCheckRollup"],
                {"5": many},
                {"odd": "stuck_cursor"},
            ),
            (
                ["pr", "view", "5", "--json", "statusCheckRollup"],
                {"5": [dict(RUN, __typename="Odd")]},
                {},
            ),
            (["pr", "view", "5", "--json", "statusCheckRollup"], None, {"odd": "other_commit"}),
            (["pr", "view", "5", "--json", "statusCheckRollup"], None, {"odd": "opaque_id"}),
            (["pr", "view", "5", "--json", "statusCheckRollup"], None, {"head_moves": 99}),
            (["pr", "list", "--json", "number,statusCheckRollup"], None, {"head_moves": 99}),
        ):
            with self.subTest(args=args, world=world):
                self.setUp()
                self.ready()
                self.rollup_world(prs or {"5": [RUN]}, **world)
                done = self.run_tool("gh", *args)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.calls()[-1][1], "")  # ended on the usual sign-in
                self.assertNotIn("[]", done.stdout)  # never an empty answer in its place
                line = (self.store / "log").read_text().splitlines()[-1]
                self.assertRegex(line, r"^\S+ gh pr (view|list) fell back to the usual sign-in: ")

    def test_a_head_that_moves_once_is_read_again_as_a_whole(self):
        self.rollup_world({"5": [RUN]}, head_moves=1)
        Case.ready(self)
        done = self.run_tool("gh", "pr", "view", "5", "--json", "number,statusCheckRollup")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["statusCheckRollup"], [SHAPED_RUN])
        self.assertEqual({t for _, t in self.calls()}, {"ghs_APPTOKEN"})
        views = [a for a, _ in self.calls() if a[:2] == ["pr", "view"]]
        self.assertEqual(len(views), 2)  # the pull request was read again, not only the checks
        self.assertFalse((self.store / "log").exists())

    def test_no_checks_at_all_is_an_empty_list(self):
        self.rollup_world({"5": [RUN]}, odd="null_rollup")
        Case.ready(self)
        done = self.run_tool("gh", "pr", "view", "5", "--json", "statusCheckRollup")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, '{"statusCheckRollup":[]}\n')

    def test_graphql_is_asked_of_github_com_by_name(self):
        self.ready()
        self.run_tool("gh", "pr", "view", "5", "--json", "statusCheckRollup")
        asked = [a for a, _ in self.calls() if a[:2] == ["api", "graphql"]]
        self.assertTrue(asked)
        for a in asked:
            self.assertEqual(a[2:4], ["--hostname", "github.com"])

    def test_status_shows_rest_and_graphql_apart(self):
        self.ready()
        (self.box / "bin" / "gh").write_text(
            '#!/bin/sh\ncase "$*" in *graphql*) echo "4900\t5000";; *) echo "4000\t5000";; esac\n'
        )
        out = self.run_tool("status").stdout
        for line in (
            "app, REST: 4000 of 5000",
            "app, GraphQL: 4900 of 5000",
            "usual sign-in, REST: 4000 of 5000",
            "usual sign-in, GraphQL: 4900 of 5000",
        ):
            self.assertIn(line, out)

    def test_no_organisation_configured_is_said_plainly(self):
        self.ready()
        app = json.loads((self.store / "app.json").read_text())
        app.pop("org")
        (self.store / "app.json").write_text(json.dumps(app))
        done = self.run_tool("status")
        self.assertEqual(done.returncode, 1)
        self.assertIn("No organisation is set", done.stderr)
        done = self.run_tool("status", FACTORY_GITHUB_ORG="example-org")
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
