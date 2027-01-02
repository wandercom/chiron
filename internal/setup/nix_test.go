package setup

import (
	"context"
	"os"
	"os/exec"
	"strings"
	"testing"
)

func TestCloneStepTreatsThePinAsAMinimum(t *testing.T) {
	// The host's git config never reaches this fixture: a host commit.gpgsign would make
	// every fixture commit call the host's gpg (a passphrase prompt). Same isolation as
	// run_checkout_test.go.
	t.Setenv("GIT_CONFIG_GLOBAL", os.DevNull)
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	dir := t.TempDir()
	git := func(args ...string) string {
		t.Helper()
		out, err := exec.Command("git", append([]string{"-C", dir, "-c", "user.email=t@t", "-c", "user.name=t"}, args...)...).Output()
		if err != nil {
			t.Fatalf("git %v: %v", args, err)
		}
		return strings.TrimSpace(string(out))
	}
	git("init", "-q")
	git("remote", "add", "origin", "https://github.com/example/repo")
	git("commit", "-q", "--allow-empty", "-m", "pin")
	pin := git("rev-parse", "HEAD")
	git("commit", "-q", "--allow-empty", "-m", "newer")

	step := &cloneStep{id: "x.clone", repo: "https://github.com/example/repo", ref: pin, dest: dir}
	env := NewEnv(Options{Home: t.TempDir()})
	if status, detail, _ := step.Check(context.Background(), env); status != StatusDone {
		t.Fatalf("checkout past the pin: status %v (%s), want done", status, detail)
	}

	offline := t.TempDir() + "/missing"
	git("remote", "set-url", "origin", offline)
	step.repo, step.ref = offline, pin[:12]
	if status, detail, _ := step.Check(context.Background(), env); status != StatusDone {
		t.Errorf("offline abbreviated pin: status %v (%s), want done", status, detail)
	}
	git("remote", "set-url", "origin", "https://github.com/example/repo")
	git("checkout", "-q", "--detach", pin)
	git("commit", "-q", "--allow-empty", "-m", "elsewhere")
	other := &cloneStep{id: "x.clone", repo: "https://github.com/example/repo", ref: git("rev-parse", "HEAD"), dest: dir}
	git("checkout", "-q", "--detach", pin)
	if status, _, _ := other.Check(context.Background(), env); status != StatusMissing {
		t.Fatalf("checkout behind the pin: status %v, want missing", status)
	}

	step.repo = other.repo
	step.ref = pin
	if err := os.WriteFile(dir+"/.git/info/exclude", []byte("/.venv/\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(dir+"/.venv", 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dir+"/.venv/generated", nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if status, detail, _ := step.Check(context.Background(), env); status != StatusDone {
		t.Errorf("installed checkout: status %v (%s), want done", status, detail)
	}
}

func TestCloneStepNamedRefs(t *testing.T) {
	t.Setenv("GIT_CONFIG_GLOBAL", os.DevNull)
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	git := func(dir string, args ...string) string {
		t.Helper()
		out, err := exec.Command("git", append([]string{"-C", dir, "-c", "user.email=t@example.invalid", "-c", "user.name=test"}, args...)...).CombinedOutput()
		if err != nil {
			t.Fatalf("git %v: %v: %s", args, err, out)
		}
		return strings.TrimSpace(string(out))
	}
	repo := t.TempDir()
	git(repo, "init", "-q", "-b", "main")
	if err := os.WriteFile(repo+"/empty", nil, 0o600); err != nil {
		t.Fatal(err)
	}
	git(repo, "add", "empty")
	// Both names uniquely identify the empty blob as well as a named ref.
	blob := git(repo, "hash-object", "empty")
	hexTag, hexBranch := blob[:7], blob[:8]
	git(repo, "commit", "-q", "--allow-empty", "-m", "release")
	git(repo, "tag", hexTag)
	tag := git(repo, "rev-parse", "HEAD")
	git(repo, "tag", "-a", "v1", "-m", "release")
	git(repo, "commit", "-q", "--allow-empty", "-m", "topic")
	branch := git(repo, "rev-parse", "HEAD")
	git(repo, "branch", "topic")
	git(repo, "branch", "deadbee")
	git(repo, "branch", hexBranch)
	git(repo, "tag", "20261229")
	git(repo, "rm", "-q", "empty")
	git(repo, "commit", "-q", "--allow-empty", "-m", "latest")
	commitTag := git(repo, "rev-parse", "--short=7", "HEAD")
	git(repo, "tag", commitTag, tag)

	ctx := context.Background()
	env := NewEnv(Options{Home: t.TempDir()})
	for _, flag := range []string{"--assume-unchanged", "--skip-worktree"} {
		t.Run(flag, func(t *testing.T) {
			step := &cloneStep{repo: repo, ref: "v1", dest: t.TempDir() + "/checkout"}
			git(repo, "clone", "-q", "-b", "topic", repo, step.dest)
			git(step.dest, "update-index", flag, "empty")
			path := step.dest + "/empty"
			if err := os.WriteFile(path, []byte("draft"), 0o600); err != nil {
				t.Fatal(err)
			}
			if got, _, err := step.Check(ctx, env); err != nil || got != StatusBlocked {
				t.Errorf("Check = %v, %v, want blocked", got, err)
			}
			if err := step.Apply(ctx, env); err == nil || git(step.dest, "rev-parse", "HEAD") != branch {
				t.Fatal("expected hidden edit to block checkout")
			}
			if data, err := os.ReadFile(path); err != nil || string(data) != "draft" {
				t.Fatalf("draft after Apply = %q, %v", data, err)
			}
		})
	}
	t.Run("ignored draft", func(t *testing.T) {
		step := &cloneStep{repo: repo, ref: "v1", dest: t.TempDir() + "/checkout"}
		git(repo, "clone", "-q", repo, step.dest)
		before := git(step.dest, "rev-parse", "HEAD")
		if err := os.WriteFile(step.dest+"/.git/info/exclude", []byte("/empty\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		path := step.dest + "/empty"
		if err := os.WriteFile(path, []byte("draft"), 0o600); err != nil {
			t.Fatal(err)
		}
		if got, _, err := step.Check(ctx, env); err != nil || got != StatusBlocked {
			t.Errorf("Check = %v, %v, want blocked", got, err)
		}
		if err := step.Apply(ctx, env); err == nil || git(step.dest, "rev-parse", "HEAD") != before {
			t.Fatal("expected ignored draft to block checkout")
		}
		if data, err := os.ReadFile(path); err != nil || string(data) != "draft" {
			t.Fatalf("draft after Apply = %q, %v", data, err)
		}
	})
	for ref, want := range map[string]string{
		"v1": tag, "topic": branch, "deadbee": branch, "20261229": branch,
		hexTag: tag, hexBranch: branch, commitTag: tag,
	} {
		t.Run(ref, func(t *testing.T) {
			step := &cloneStep{repo: repo, ref: ref, dest: t.TempDir() + "/checkout"}
			check := func(want Status) {
				t.Helper()
				if got, detail, err := step.Check(ctx, env); err != nil || got != want {
					t.Fatalf("Check = %v (%s), %v, want %v", got, detail, err, want)
				}
			}
			apply := func() {
				t.Helper()
				if err := step.Apply(ctx, env); err != nil {
					t.Fatal(err)
				}
				if got := git(step.dest, "rev-parse", "HEAD"); got != want {
					t.Fatalf("HEAD = %s, want %s", got, want)
				}
				check(StatusDone)
			}
			apply()
			git(step.dest, "checkout", "-q", "main")
			if ref == "topic" {
				git(step.dest, "branch", "topic")
			}
			check(StatusMissing)
			apply()
			if ref == "topic" {
				// Advance origin without updating the checkout's tracking ref.
				git(repo, "branch", "-f", "topic", "main")
				want = git(repo, "rev-parse", "topic")
				check(StatusMissing)
				apply()
			}
			git(step.dest, "checkout", "-q", "main")
			before := git(step.dest, "rev-parse", "HEAD")
			if err := os.WriteFile(step.dest+"/notes", []byte("draft"), 0o600); err != nil {
				t.Fatal(err)
			}
			check(StatusBlocked)
			if err := step.Apply(ctx, env); err == nil || git(step.dest, "rev-parse", "HEAD") != before {
				t.Fatal("expected dirty checkout to remain blocked and unmoved")
			}
			git(step.dest, "config", "status.showUntrackedFiles", "no")
			check(StatusBlocked)
			if err := step.Apply(ctx, env); err == nil || git(step.dest, "rev-parse", "HEAD") != before {
				t.Fatal("expected hidden untracked work to block checkout")
			}
			if ref == "topic" {
				// Create the commit after cloning so even a local clone lacks it.
				step.dest = t.TempDir() + "/single"
				git(repo, "clone", "-q", "--single-branch", "-b", "main", repo, step.dest)
				git(repo, "checkout", "-q", "topic")
				git(repo, "commit", "-q", "--allow-empty", "-m", "topic only")
				want = git(repo, "rev-parse", "HEAD")
				git(repo, "checkout", "-q", "main")
				check(StatusMissing)
				apply()
			}
		})
	}
}
