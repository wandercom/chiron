package setup

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestIndependentFactorySkillBeforeAgentConfiguration(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude, AgentAntigravity}
	env := testEnv(t, o)
	p, err := BuildPlan(env.Opts)
	must(t, err)
	indices := map[string]int{}
	for i, step := range p.Steps {
		indices[step.ID()] = i
	}
	skill, ok := indices["factory.skill"]
	if !ok {
		t.Fatal("missing skill")
	}
	for _, id := range []string{"factory.tools", "agent.cursor-agent.install", "agent.claude-code.install", "agent.antigravity.install"} {
		if i, ok := indices[id]; !ok || i >= skill {
			t.Errorf("%s must precede skill: %v", id, indices)
		}
	}
	for _, id := range []string{"agent.claude-code.configure", "agent.claude-code.memory", "agent.antigravity.configure", "agent.antigravity.memory", "kinbase.connect"} {
		if i, ok := indices[id]; !ok || i <= skill {
			t.Errorf("%s must follow skill: %v", id, indices)
		}
	}
}

func TestIndependentFactorySymlinkPermissionCustody(t *testing.T) {
	for _, kind := range []string{"home", "factory-dir"} {
		t.Run(kind, func(t *testing.T) {
			o := allComponents()
			o.Components = []Component{ComponentFactory, ComponentAgents}
			o.Agents = []AgentID{AgentClaude, AgentAntigravity}
			env := testEnv(t, o)
			actualHome := env.Opts.Home
			if kind == "home" {
				alias := filepath.Join(t.TempDir(), "home-link")
				must(t, os.Symlink(actualHome, alias))
				env.Opts.Home = alias
				env.Opts.CodeDir = filepath.Join(alias, "Code")
				t.Setenv("HOME", alias)
			} else {
				actualFactory := t.TempDir()
				must(t, os.Symlink(actualFactory, filepath.Join(actualHome, ".factory")))
			}
			// All files and synthetic permission settings are fixture-owned; no real
			// provider, installer, or user permission grant is invoked.
			helper := filepath.Join(env.Opts.FactoryDir(), "harness", "fixture.sh")
			writeTree(t, filepath.Dir(helper), map[string]string{"fixture.sh": "#!/bin/sh\nexit 91\n"})
			must(t, os.Chmod(helper, 0755))
			skillDir := filepath.Dir(env.Opts.SkillPath())
			if _, err := os.Stat(skillDir); !os.IsNotExist(err) {
				t.Fatalf("fresh skill directory unexpectedly exists: %v", err)
			}
			_, claude, _ := claudePaths(env.Opts)
			agy := antigravitySettingsPath(env.Opts)
			existing := []byte(`{"permissions":{"allow":["fixture-owned-rule"]},"unrelated":"keep"}`)
			for _, path := range []string{claude, agy} {
				must(t, os.MkdirAll(filepath.Dir(path), 0755))
				must(t, os.WriteFile(path, existing, 0600))
			}
			fakeMachine{"bash": nil}.install(t, env)
			dedicated := env.Opts.LocalBin("cursor-agent")
			env.searchDirs = []string{filepath.Dir(dedicated)}
			installs := 0
			env.run = func(_ context.Context, c *exec.Cmd) error {
				if filepath.Base(c.Path) != "bash" || !strings.Contains(c.Args[len(c.Args)-1], "https://cursor.com/install") {
					t.Fatalf("unexpected fixture command: %v", c.Args)
				}
				installs++
				native := filepath.Join(env.Opts.Home, ".local", "share", "cursor-agent", "versions", "fixture", "cursor-agent")
				writeTree(t, filepath.Dir(native), map[string]string{"cursor-agent": "#!/bin/sh\nexit 92\n"})
				must(t, os.Chmod(native, 0755))
				must(t, os.MkdirAll(filepath.Dir(dedicated), 0755))
				must(t, os.Symlink(native, dedicated))
				return nil
			}
			plan, err := BuildPlan(env.Opts)
			must(t, err)
			selected := &Plan{Options: plan.Options}
			// Exact relative plan order for real skill/configure/memory and synthetic
			// Cursor installer only; unrelated installers are deliberately not run.
			for _, step := range plan.Steps {
				id := step.ID()
				if id == "factory.skill" || id == "agent.cursor-agent.install" || strings.HasSuffix(id, ".configure") || strings.HasSuffix(id, ".memory") {
					selected.Steps = append(selected.Steps, step)
				}
			}
			runner := Runner{Env: env}
			_, err = runner.Run(context.Background(), selected)
			must(t, err)
			if installs != 1 {
				t.Errorf("expected one simulated Cursor installation, got %d", installs)
			}
			canonicalSkill, err := filepath.EvalSymlinks(skillDir)
			must(t, err)
			canonicalFactory, err := filepath.EvalSymlinks(env.Opts.FactoryDir())
			must(t, err)
			canonicalHelper := filepath.Join(canonicalFactory, "harness", "fixture.sh")
			expected := map[string][]string{
				claude: {"fixture-owned-rule", "Bash(" + canonicalHelper + ":*)", "Read(/" + canonicalFactory + "/**)", "Read(/" + canonicalSkill + "/**)"},
				agy:    {"fixture-owned-rule", "command(" + canonicalHelper + ")", "read_file(" + canonicalFactory + ")", "read_file(" + canonicalSkill + ")"},
			}
			before := map[string]string{}
			for path, want := range expected {
				raw, err := os.ReadFile(path)
				must(t, err)
				before[path] = string(raw)
				var doc struct {
					Permissions struct{ Allow []string }
					Unrelated   string
				}
				must(t, json.Unmarshal(raw, &doc))
				got := doc.Permissions.Allow
				slices.Sort(got)
				slices.Sort(want)
				if !slices.Equal(got, want) || doc.Unrelated != "keep" {
					t.Errorf("first installed permission set differs (including aliases/duplicates) %s: got %v want %v", path, got, want)
				}
			}
			skill, err := os.ReadFile(env.Opts.SkillPath())
			must(t, err)
			if !strings.Contains(string(skill), "command -v cursor-agent && cursor-agent --version # present") || strings.Contains(string(skill), "MISSING dedicated cursor-agent") {
				t.Error("fresh skill retains stale missing native state")
			}
			out, err := runner.Run(context.Background(), selected)
			must(t, err)
			for _, result := range out {
				if result.Applied {
					t.Errorf("second run re-applied %s", result.Step.ID())
				}
			}
			for path, first := range before {
				raw, err := os.ReadFile(path)
				must(t, err)
				if string(raw) != first {
					t.Errorf("second run changed permissions %s", path)
				}
			}
			after, err := os.ReadFile(env.Opts.SkillPath())
			must(t, err)
			if string(after) != string(skill) || installs != 1 {
				t.Error("second run changed generated skill or repeated installer")
			}
		})
	}
}
