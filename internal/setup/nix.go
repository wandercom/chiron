package setup

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

// osHint returns the platform's way to get the basic build tools.
func osHint(what string) string {
	switch runtime.GOOS {
	case "darwin":
		switch what {
		case "basics":
			return "xcode-select --install"
		case "python":
			return "brew install python@3.13"
		case "make":
			return "xcode-select --install"
		case "kubectl":
			return "brew install kubectl"
		case "gcloud":
			return "brew install --cask google-cloud-sdk"
		case "rust":
			// Homebrew's rustup is keg-only and no longer ships rustup-init:
			// rustup and its cargo proxy land in $(brew --prefix rustup)/bin,
			// and install no Rust until a default toolchain is chosen.
			return "brew install rustup && \"$(brew --prefix rustup)/bin/rustup\" default stable   (or https://rustup.rs)"
		}
	case "linux":
		switch what {
		case "basics":
			return "sudo apt install git curl bash   (or your distro's equivalent)"
		case "python":
			return "sudo apt install python3 python3-venv   (3.12+; or pyenv)"
		case "make":
			return "sudo apt install make"
		case "rust":
			return "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh   (https://rustup.rs)"
		case "kubectl":
			return "gcloud components install kubectl   (or https://kubernetes.io/docs/tasks/tools/)"
		case "gcloud":
			return "https://cloud.google.com/sdk/docs/install"
		}
	}
	return "install " + what
}

// nixInstallStep installs Determinate Nix, the flavour tooling-devshell's
// bootstrap script requires. An upstream Nix already present is reported as
// blocked with removal guidance rather than installed over.
type nixInstallStep struct{}

func (nixInstallStep) ID() string    { return "nix.install" }
func (nixInstallStep) Title() string { return "Install Determinate Nix" }

// NixFlavor classifies an installed nix binary.
type NixFlavor int

const (
	NixAbsent NixFlavor = iota
	NixDeterminate
	NixUpstream
)

func detectNix(ctx context.Context, env *Env) (NixFlavor, string) {
	if _, ok := env.Have("nix"); !ok {
		return NixAbsent, ""
	}
	v, err := env.Output(ctx, "nix", "--version")
	if err != nil {
		return NixAbsent, ""
	}
	if strings.Contains(v, "Determinate") {
		return NixDeterminate, v
	}
	return NixUpstream, v
}

func (nixInstallStep) Check(ctx context.Context, env *Env) (Status, string, error) {
	switch flavor, v := detectNix(ctx, env); flavor {
	case NixDeterminate:
		return StatusDone, v, nil
	case NixUpstream:
		uninstall := "https://nix.dev/manual/nix/latest/installation/uninstall#macos"
		if runtime.GOOS == "linux" {
			uninstall = "https://nix.dev/manual/nix/latest/installation/uninstall#linux"
		}
		hint := "upstream Nix is installed (" + v + "); tooling-devshell requires Determinate Nix. " +
			"Uninstall first (" + uninstall + ") " +
			"or run /nix/nix-installer uninstall if it was installed with nix-installer, then re-run."
		return StatusBlocked, hint, nil
	default:
		return StatusMissing, "", nil
	}
}

func (nixInstallStep) Apply(ctx context.Context, env *Env) error {
	// Determinate's documented installer. --determinate selects Determinate
	// Nix rather than upstream; --no-confirm keeps it scriptable. It still
	// prompts for sudo through the attached terminal.
	//
	// FACTORY_SETUP_NIX_INSTALLER_ARGS names a planner and its flags for
	// unusual hosts, e.g. "linux --init none" inside a container without
	// systemd. It must follow `install` directly; the installer re-executes
	// itself through sudo, so NIX_INSTALLER_* environment variables are lost.
	extra := os.Getenv("FACTORY_SETUP_NIX_INSTALLER_ARGS")
	script := `tmp="${TMPDIR:-/tmp}"
curl --proto '=https' --tlsv1.2 -sSf -L https://install.determinate.systems/nix -o "$tmp/nix-installer.sh"
sh "$tmp/nix-installer.sh" install ` + extra + ` --determinate --no-confirm`
	if err := env.Shell(ctx, env.Opts.Home, script); err != nil {
		return err
	}
	// The daemon profile is not in this process's PATH yet; later steps use
	// Env.Have's fallback locations.
	return nil
}

// nixFlakesStep makes sure the nix-command and flakes features are on for the
// user. Determinate enables them system-wide; this covers upstream-style
// configs and is harmless when redundant.
type nixFlakesStep struct{}

func (nixFlakesStep) ID() string    { return "nix.flakes" }
func (nixFlakesStep) Title() string { return "Enable nix-command and flakes for this user" }

func (s nixFlakesStep) confPath(env *Env) string {
	return filepath.Join(env.Opts.Home, ".config", "nix", "nix.conf")
}

func (s nixFlakesStep) Check(ctx context.Context, env *Env) (Status, string, error) {
	if flavor, _ := detectNix(ctx, env); flavor == NixDeterminate {
		return StatusDone, "Determinate Nix enables flakes system-wide", nil
	}
	if FileContains(s.confPath(env), "flakes") {
		return StatusDone, s.confPath(env), nil
	}
	return StatusMissing, "", nil
}

func (s nixFlakesStep) Apply(_ context.Context, env *Env) error {
	_, err := env.AppendLineOnce(s.confPath(env), "# factory-setup: flakes", "experimental-features = nix-command flakes")
	return err
}

// cloneStep requires a clean checkout of the expected origin. Commit pins
// are minimums, while named refs select an exact commit.
type cloneStep struct {
	id, title, repo, ref, dest string
}

func (c *cloneStep) ID() string    { return c.id }
func (c *cloneStep) Title() string { return c.title + " @ " + shortRef(c.ref) }

var shaRE = regexp.MustCompile(`^[0-9a-f]{7,40}$`)

func shortRef(ref string) string {
	if shaRE.MatchString(ref) && len(ref) > 12 {
		return ref[:12]
	}
	return ref
}

func (c *cloneStep) Check(ctx context.Context, env *Env) (Status, string, error) {
	if !IsDir(filepath.Join(c.dest, ".git")) {
		if Exists(c.dest) {
			return StatusBlocked, c.dest + " exists but is not a git checkout", nil
		}
		return StatusMissing, "", nil
	}
	origin, err := env.Output(ctx, "git", "-C", c.dest, "remote", "get-url", "origin")
	if err != nil {
		return StatusBlocked, "cannot read origin of " + c.dest, nil
	}
	if normalizeRepo(origin) != normalizeRepo(c.repo) {
		return StatusBlocked, fmt.Sprintf("%s tracks %s, expected %s", c.dest, origin, c.repo), nil
	}
	head, err := env.Output(ctx, "git", "-C", c.dest, "rev-parse", "HEAD")
	if err != nil {
		return StatusBlocked, "cannot read HEAD of " + c.dest, nil
	}
	target, ref, err := c.resolveTarget(ctx, env)
	if err != nil {
		return StatusBlocked, err.Error(), nil
	}
	status := StatusDone
	detail := shortRef(head) + " (" + c.ref + ")"
	if ref == "" {
		// A pin is a minimum. Leave descendants where they are.
		if strings.HasPrefix(head, c.ref) {
			detail = shortRef(head)
		} else if _, err := env.Output(ctx, "git", "-C", c.dest, "merge-base", "--is-ancestor", target, "HEAD"); err == nil {
			detail = shortRef(head) + ", includes the pin " + shortRef(c.ref)
		} else {
			status = StatusMissing
			detail = fmt.Sprintf("at %s, pinned %s; will fetch and check out the pin", shortRef(head), shortRef(c.ref))
		}
	} else if head != target {
		status = StatusMissing
		detail = fmt.Sprintf("at %s; will fetch and check out %s", shortRef(head), c.ref)
	}
	if err := c.requireClean(ctx, env, status == StatusMissing); err != nil {
		return StatusBlocked, err.Error(), nil
	}
	return status, detail, nil
}

func (c *cloneStep) requireClean(ctx context.Context, env *Env, moving bool) error {
	args := []string{"-C", c.dest, "status", "--porcelain", "--untracked-files=normal"}
	if moving {
		// Installed checkouts contain ignored build outputs. Only a move
		// needs to guard against overwriting ignored files.
		args = append(args, "--ignored")
		// Status can hide edits under assume-unchanged or skip-worktree.
		// Refuse to move if we cannot verify cleanliness without changing the index.
		files, err := env.Output(ctx, "git", "-C", c.dest, "ls-files", "-v", "-z")
		if err != nil {
			return fmt.Errorf("cannot inspect index of %s: %w", c.dest, err)
		}
		for _, entry := range strings.Split(files, "\x00") {
			if len(entry) > 0 && (entry[0] == 'S' || (entry[0] >= 'a' && entry[0] <= 'z')) {
				return fmt.Errorf("cannot verify %s is clean: index hides working tree changes", c.dest)
			}
		}
	}
	dirty, err := env.Output(ctx, "git", args...)
	if err != nil {
		return fmt.Errorf("cannot check working tree of %s: %w", c.dest, err)
	}
	if dirty != "" {
		return fmt.Errorf("%s has uncommitted changes; commit or stash them before the installer touches it", c.dest)
	}
	return nil
}

// An empty fetch ref denotes a minimum pin. Keep full local pins usable
// offline, but check origin for named refs before treating a prefix as a pin.
func (c *cloneStep) resolveTarget(ctx context.Context, env *Env) (commit, ref string, err error) {
	hex := shaRE.MatchString(c.ref)
	var localPin string
	if hex {
		ids, err := env.Output(ctx, "git", "-C", c.dest, "rev-parse", "--disambiguate="+c.ref)
		if err != nil {
			return "", "", fmt.Errorf("cannot check object ID %q: %w", c.ref, err)
		}
		if matches := strings.Fields(ids); len(matches) == 1 {
			kind, err := env.Output(ctx, "git", "-C", c.dest, "cat-file", "-t", matches[0])
			if err != nil {
				return "", "", fmt.Errorf("cannot inspect object %q: %w", matches[0], err)
			}
			if kind == "commit" {
				localPin = matches[0]
				if len(c.ref) == 40 {
					return localPin, "", nil
				}
			}
		}
	}
	// Check must see upstream changes without fetching into the checkout.
	branch, tag := "refs/heads/"+c.ref, "refs/tags/"+c.ref
	out, err := env.Output(ctx, "git", "-C", c.dest, "ls-remote", "origin", branch, tag, tag+"^{}")
	if err != nil {
		// Offline, only accept a unique local commit without a conflicting
		// tag or branch already known to this checkout.
		if localPin != "" {
			names, listErr := env.Output(ctx, "git", "-C", c.dest, "for-each-ref", "--format=%(refname)", branch, tag, "refs/remotes/origin/"+c.ref)
			if listErr == nil && names == "" {
				return localPin, "", nil
			}
		}
		return "", "", fmt.Errorf("cannot query origin for %q: %w", c.ref, err)
	}
	refs := make(map[string]string)
	for _, line := range strings.Split(out, "\n") {
		if id, name, ok := strings.Cut(line, "\t"); ok {
			refs[name] = id
		}
	}
	// Prefer branches, then peeled annotated tags, then lightweight tags.
	for _, name := range []string{branch, tag + "^{}", tag} {
		if id := refs[name]; id != "" {
			return id, strings.TrimSuffix(name, "^{}"), nil
		}
	}
	if localPin != "" {
		return localPin, "", nil
	}
	if hex {
		// The pinned commit may only become available after fetching.
		return c.ref, "", nil
	}
	return "", "", fmt.Errorf("cannot resolve origin branch or tag %q", c.ref)
}

func (c *cloneStep) Apply(ctx context.Context, env *Env) error {
	existing := IsDir(filepath.Join(c.dest, ".git"))
	if !existing {
		if err := os.MkdirAll(filepath.Dir(c.dest), 0o755); err != nil && !env.DryRun {
			return err
		}
		if err := env.Run(ctx, "", "git", "clone", c.repo, c.dest); err != nil {
			return err
		}
	}

	target := c.ref
	fetch := []string{"fetch", "--quiet", "origin"}
	if !env.DryRun {
		commit, ref, err := c.resolveTarget(ctx, env)
		if err != nil {
			return err
		}
		target = commit
		// A single-branch clone's default fetch may exclude this ref.
		if ref != "" {
			fetch = append(fetch, ref)
		}
	}
	if existing {
		if err := env.Run(ctx, c.dest, "git", fetch...); err != nil {
			return err
		}
	}
	if !env.DryRun {
		if err := c.requireClean(ctx, env, true); err != nil {
			return err
		}
	}
	if err := env.Run(ctx, c.dest, "git", "checkout", "--quiet", "--no-overwrite-ignore", "--detach", target); err != nil {
		return fmt.Errorf("checkout %s: %w (does the revision exist upstream?)", c.ref, err)
	}
	return nil
}

func normalizeRepo(u string) string {
	u = strings.TrimSpace(u)
	u = strings.TrimSuffix(u, ".git")
	u = strings.TrimPrefix(u, "https://")
	u = strings.TrimPrefix(u, "ssh://")
	u = strings.TrimPrefix(u, "git@")
	u = strings.Replace(u, "github.com:", "github.com/", 1)
	return strings.ToLower(u)
}
