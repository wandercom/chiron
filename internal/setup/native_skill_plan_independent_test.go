package setup

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestIndependentFactorySkillFollowsInstallPrerequisites(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude, AgentCodex}
	env := testEnv(t, o)
	p, err := BuildPlan(env.Opts)
	must(t, err)
	indices := map[string]int{}
	for i, step := range p.Steps {
		indices[step.ID()] = i
	}
	skill, ok := indices["factory.skill"]
	if !ok {
		t.Fatal("missing generated skill")
	}
	for _, id := range []string{"factory.clone", "factory.venv", "factory.tools", "agent.claude-code.install", "agent.codex.install", "agent.cursor-agent.install"} {
		if at, ok := indices[id]; !ok || at >= skill {
			t.Errorf("%s must precede generated skill: %v", id, indices)
		}
	}
	if at, ok := indices["kinbase.connect"]; !ok || at <= skill {
		t.Errorf("optional Kinbase connect must follow generated skill: %v", indices)
	}
}

func TestIndependentFactorySkillUsesActualSyntheticInstallOutcome(t *testing.T) {
	for _, collision := range []bool{false, true} {
		t.Run(map[bool]string{false: "installed", true: "foreign-alias"}[collision], func(t *testing.T) {
			o := allComponents()
			o.Components = []Component{ComponentFactory, ComponentAgents}
			o.Agents = []AgentID{AgentClaude}
			env := testEnv(t, o)
			fakeMachine{"bash": nil}.install(t, env)
			dedicated := env.Opts.LocalBin("cursor-agent")
			generic := env.Opts.LocalBin("agent")
			must(t, os.MkdirAll(filepath.Dir(dedicated), 0755))
			env.searchDirs = []string{filepath.Dir(dedicated)}
			sentinel := []byte("#!/bin/sh\nexit 91\n")
			if collision {
				must(t, os.WriteFile(generic, sentinel, 0755))
			}
			calls := 0
			env.run = func(_ context.Context, c *exec.Cmd) error {
				// No external command may execute: only the exact installer invocation
				// is modeled by creating a fixture-owned native distribution.
				if filepath.Base(c.Path) != "bash" || !strings.Contains(c.Args[len(c.Args)-1], "https://cursor.com/install") {
					t.Fatalf("unexpected command: %v", c.Args)
				}
				calls++
				if collision {
					t.Fatal("installer would overwrite foreign alias")
				}
				native := filepath.Join(env.Opts.Home, ".local", "share", "cursor-agent", "versions", "fixture", "cursor-agent")
				writeTree(t, filepath.Dir(native), map[string]string{"cursor-agent": "#!/bin/sh\nexit 92\n"})
				must(t, os.Chmod(native, 0755))
				must(t, os.Symlink(native, dedicated))
				return nil
			}
			plan, err := BuildPlan(env.Opts)
			must(t, err)
			selected := &Plan{Options: plan.Options}
			// Preserve the actual plan ordering, only execute the real two steps
			// whose contract is under test; all other installation steps are inert.
			for _, step := range plan.Steps {
				if step.ID() == "factory.skill" || step.ID() == "agent.cursor-agent.install" {
					selected.Steps = append(selected.Steps, step)
				}
			}
			if len(selected.Steps) != 2 {
				t.Fatalf("missing scope: %v", selected.Steps)
			}
			runner := Runner{Env: env}
			_, err = runner.Run(context.Background(), selected)
			must(t, err)
			data, err := os.ReadFile(env.Opts.SkillPath())
			must(t, err)
			body := string(data)
			const ready = "command -v cursor-agent && cursor-agent --version # present"
			const contract = `"$FACTORY_HOME/harness/agent_contract.sh" cursor-agent cursor-agent`
			if !collision {
				if calls != 1 || !strings.Contains(body, ready) || !strings.Contains(body, contract) ||
					strings.Contains(body, "MISSING dedicated cursor-agent") {
					t.Errorf("successful synthetic install left incorrect first-render state; calls=%d", calls)
				}
			} else {
				got, err := os.ReadFile(generic)
				must(t, err)
				if calls != 0 || string(got) != string(sentinel) || strings.Contains(body, ready) ||
					strings.Contains(body, contract) || !strings.Contains(body, "foreign alias occupied") {
					t.Errorf("foreign alias rendered unsafe state; calls=%d", calls)
				}
			}
			before := string(data)
			out, err := runner.Run(context.Background(), selected)
			must(t, err)
			for _, result := range out {
				if result.Applied {
					t.Errorf("second run re-applied %s", result.Step.ID())
				}
			}
			after, err := os.ReadFile(env.Opts.SkillPath())
			must(t, err)
			if string(after) != before {
				t.Error("second run changed generated skill")
			}
		})
	}
}
