package setup

import (
	"context"
	"errors"
	"os/exec"
	"strings"
	"testing"
)

func TestDevshellNixDryRun(t *testing.T) {
	opts := Options{Home: t.TempDir(), DryRun: true, Components: []Component{ComponentNix, ComponentDevshell}}
	env := NewEnv(opts)
	env.searchDirs = []string{}
	fakeTools(t, env, nil)
	plan := &Plan{Options: opts, Steps: []Step{nixInstallStep{}, devshellBootstrapStep{}, devshellBuildStep{}}}
	runner := Runner{Env: env}
	out, err := runner.Run(t.Context(), plan)
	if err != nil || len(out) != len(plan.Steps) {
		t.Fatalf("dry run returned %d outcomes, error %v", len(out), err)
	}
	for _, oc := range out {
		if oc.Status != StatusMissing || oc.Applied || !strings.HasPrefix(oc.Detail, "would apply") {
			t.Errorf("%s: expected would apply, got %+v", oc.Step.ID(), oc)
		}
	}
}

func TestDevshellNixBlocked(t *testing.T) {
	for _, tc := range []struct {
		name       string
		dryRun     bool
		includeNix bool
	}{
		{"devshell alone", true, false},
		{"real run", false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			opts := Options{Home: t.TempDir(), DryRun: tc.dryRun, Components: []Component{ComponentDevshell}}
			if tc.includeNix {
				opts.Components = append(opts.Components, ComponentNix)
			}
			env := NewEnv(opts)
			env.searchDirs = []string{}
			fakeTools(t, env, nil)
			for _, step := range []Step{devshellBootstrapStep{}, devshellBuildStep{}} {
				if status, detail, err := step.Check(t.Context(), env); err != nil || status != StatusBlocked {
					t.Errorf("%s: expected blocked, got %v (%s), error %v", step.ID(), status, detail, err)
				}
			}
		})
	}
}

func TestDevshellNixVersionFailure(t *testing.T) {
	env := NewEnv(Options{Home: t.TempDir(), DryRun: true, Components: []Component{ComponentNix, ComponentDevshell}})
	env.searchDirs = []string{}
	fakeTools(t, env, map[string]string{"nix": ""})
	env.run = func(context.Context, *exec.Cmd) error {
		return errors.New("nix --version failed")
	}
	status, detail, err := (devshellBootstrapStep{}).Check(t.Context(), env)
	if err != nil || status != StatusBlocked {
		t.Fatalf("expected blocked, got %v (%s), error %v", status, detail, err)
	}
}

func TestDevshellNixUpstream(t *testing.T) {
	env := NewEnv(Options{Home: t.TempDir(), DryRun: true, Components: []Component{ComponentNix, ComponentDevshell}})
	env.searchDirs = []string{}
	fakeTools(t, env, map[string]string{"nix": "nix (Nix) 2.24.0"})
	status, detail, err := (devshellBootstrapStep{}).Check(t.Context(), env)
	if err != nil || status != StatusBlocked {
		t.Fatalf("expected blocked, got %v (%s), error %v", status, detail, err)
	}
}
