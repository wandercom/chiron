package setup

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// testEnv returns an Env rooted in a temporary home with every external
// command stubbed out, so configuration writers can run for real.
func testEnv(t *testing.T, o Options) *Env {
	t.Helper()
	home := t.TempDir()
	o.Home = home
	// Always confine repositories to the temporary home. DefaultOptions fills
	// CodeDir with the real ~/Code, and a test must never write there.
	o.CodeDir = filepath.Join(home, "Code")
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, ".config"))
	t.Setenv("XDG_STATE_HOME", filepath.Join(home, ".local", "state"))
	// A developer's shell may point Claude Code at another config dir; tests
	// must stay inside the temporary home.
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("CODEX_HOME", "")
	env := NewEnv(o)
	env.lookPath = func(string) (string, error) { return "", exec.ErrNotFound }
	env.run = func(context.Context, *exec.Cmd) error { return nil }
	return env
}

func allComponents() Options {
	o := DefaultOptions()
	o.Components = AllComponents
	return o
}

func TestConfigureEveryAgentIsIdempotent(t *testing.T) {
	for _, a := range Agents() {
		t.Run(string(a.ID), func(t *testing.T) {
			o := allComponents()
			o.Agents = []AgentID{a.ID}
			env := testEnv(t, o)
			if a.configured(env, a) {
				t.Fatal("reported configured before configuring")
			}
			if err := a.configure(context.Background(), env, a); err != nil {
				t.Fatalf("configure: %v", err)
			}
			if !a.configured(env, a) {
				t.Fatal("not configured after configure")
			}
			// Snapshot, run again, compare: nothing may change.
			before := snapshot(t, env.Opts.Home)
			if err := a.configure(context.Background(), env, a); err != nil {
				t.Fatalf("second configure: %v", err)
			}
			after := snapshot(t, env.Opts.Home)
			if before != after {
				t.Fatalf("second configure changed files:\n%s\n---\n%s", before, after)
			}
		})
	}
}

func TestClaudeConfigMergesExistingKeys(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude}
	env := testEnv(t, o)
	_, settings, mcp := claudePaths(env.Opts)
	must(t, os.MkdirAll(filepath.Dir(settings), 0o755))
	must(t, os.WriteFile(settings, []byte(`{"theme":"dark","hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"echo hi"}]}]}}`), 0o600))
	must(t, os.WriteFile(mcp, []byte(`{"mcpServers":{"other":{"type":"stdio","command":"x"}},"foo":1}`), 0o600))

	must(t, configureClaude(context.Background(), env, nil))

	m := readJSONT(t, settings)
	if m["theme"] != "dark" {
		t.Fatal("unrelated settings key lost")
	}
	list := m["hooks"].(map[string]any)["PreToolUse"].([]any)
	if len(list) != 1 {
		t.Fatalf("expected the existing hook alone, got %d entries", len(list))
	}
	mm := readJSONT(t, mcp)
	servers := mm["mcpServers"].(map[string]any)
	for _, want := range []string{"other", "kindex"} {
		if servers[want] == nil {
			t.Fatalf("mcp server %q missing", want)
		}
	}
	if mm["foo"] != float64(1) {
		t.Fatal("unrelated mcp key lost")
	}
}

func TestPiMCPServersMergeIntoMCPJSON(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentPi}
	env := testEnv(t, o)
	_, mcp := piLayout(env.Opts, piRoot(env.Opts), piMCPFile)
	must(t, os.MkdirAll(filepath.Dir(mcp), 0o755))
	must(t, os.WriteFile(mcp, []byte(`{"mcpServers":{"docs":{"url":"https://example.com/mcp"}},"foo":1}`), 0o600))
	must(t, configurePi(context.Background(), env, nil))
	if !configuredPi(env, nil) {
		t.Fatal("pi not reported configured after configure")
	}
	m := readJSONT(t, mcp)
	servers := m["mcpServers"].(map[string]any)
	if servers["docs"] == nil || m["foo"] != float64(1) {
		t.Fatalf("user entries lost: %v", m)
	}
	kin, _ := servers["kindex"].(map[string]any)
	if kin["command"] != env.Opts.DevshellBin("kin-mcp") || kin["type"] != "stdio" {
		t.Fatalf("kindex entry wrong: %v", kin)
	}
}

func TestAgentLoadersFollowCodeDir(t *testing.T) {
	for _, id := range []AgentID{AgentCodex, AgentOpenCode} {
		t.Run(string(id), func(t *testing.T) {
			env := testEnv(t, Options{Components: []Component{ComponentFactory}})
			a, _ := agentByID(id)
			step := agentConfigureStep{agent: a}
			ctx := context.Background()
			check := func(want Status) {
				t.Helper()
				got, _, err := step.Check(ctx, env)
				must(t, err)
				if got != want {
					t.Fatalf("check for %s got %v, want %v", env.Opts.FactoryDir(), got, want)
				}
			}

			must(t, step.Apply(ctx, env))
			check(StatusDone)
			old := env.Opts.FactoryDir()
			env.Opts.CodeDir = filepath.Join(env.Opts.Home, "other")
			check(StatusMissing)
			must(t, step.Apply(ctx, env))

			skills, _ := codexPaths(env.Opts)
			commands, _ := opencodePaths(env.Opts)
			for _, p := range FactoryPrompts {
				if p.Path != nil {
					continue
				}
				path := filepath.Join(commands, p.Name+".md")
				if id == AgentCodex {
					path = filepath.Join(skills, p.Name, "SKILL.md")
				}
				if FileContains(path, old) || !FileContains(path, p.resolve(env.Opts)) ||
					!FileContains(path, "$FACTORY_HOME on this machine is "+env.Opts.FactoryDir()+".") {
					t.Errorf("%s does not point to the new checkout", path)
				}
			}
			before := snapshot(t, env.Opts.Home)
			check(StatusDone)
			if snapshot(t, env.Opts.Home) != before {
				t.Fatal("checking the same checkout changed files")
			}

			path := filepath.Join(commands, "validate.md")
			if id == AgentCodex {
				path = filepath.Join(skills, "validate", "SKILL.md")
			}
			data, err := os.ReadFile(path)
			must(t, err)
			home := "$FACTORY_HOME on this machine is " + env.Opts.FactoryDir() + "."
			oldRole := "Read /tmp/work\nfirst/factory/prompts/validate.md in full and act as that role for the rest of this session."
			for name, customized := range map[string]string{
				"plain note":    strings.Replace(string(data), home, home+" Local checkout.", 1),
				"hidden role":   string(data) + "\n<!-- " + oldRole + " -->\n",
				"read first":    "Read README.md in full before proceeding.\n" + string(data),
				"extra reading": string(data) + "\nRead README.md in full before proceeding.\n",
				"inline note":   strings.Replace(string(data), home, home+" <!-- local note -->", 1),
				"leading note":  strings.Replace(string(data), home, "<!-- local note --> "+home, 1),
			} {
				t.Run(name, func(t *testing.T) {
					must(t, os.WriteFile(path, []byte(customized), 0o644))
					before := snapshot(t, env.Opts.Home)
					got, _, err := step.Check(ctx, env)
					must(t, err)
					if got != StatusDone || snapshot(t, env.Opts.Home) != before {
						t.Fatalf("expected unchanged customized loader and done status, got %v", got)
					}
				})
			}
			must(t, os.WriteFile(path, []byte(string(data)+"\n"+oldRole+"\n"), 0o644))
			check(StatusMissing)
			must(t, step.Apply(ctx, env))
			check(StatusDone)
			if FileContains(path, oldRole) {
				t.Fatal("stale multiline role survived repair")
			}

			conflict := string(data) + "\n<!-- local note --> $FACTORY_HOME on this machine is " + old + ".\n"
			must(t, os.WriteFile(path, []byte(conflict), 0o644))
			check(StatusMissing)
			must(t, step.Apply(ctx, env))
			check(StatusDone)
			if FileContains(path, old) {
				t.Fatal("stale instruction after a comment survived repair")
			}

			crlf := strings.ReplaceAll(string(data), "\n", "\r\n")
			must(t, os.WriteFile(path, []byte(crlf), 0o644))
			before = snapshot(t, env.Opts.Home)
			check(StatusDone)
			if snapshot(t, env.Opts.Home) != before {
				t.Fatal("checking the same checkout changed CRLF files")
			}
			stale := strings.Replace(crlf, "$FACTORY_HOME on this machine is "+env.Opts.FactoryDir(),
				"$FACTORY_HOME on this machine is "+old, 1)
			must(t, os.WriteFile(path, []byte(stale), 0o644))
			check(StatusMissing)

			stale = strings.ReplaceAll(crlf, env.Opts.FactoryDir(), old)
			must(t, os.WriteFile(path, []byte(stale+"\r\n"+crlf), 0o644))
			check(StatusMissing)
			commented := stale + "\r\n<!--\r\n" + crlf + "-->\r\n"
			must(t, os.WriteFile(path, []byte(commented), 0o644))
			check(StatusMissing)
			must(t, step.Apply(ctx, env))
			check(StatusDone)
			if FileContains(path, old) {
				t.Fatal("stale instructions survived repair")
			}

			env.Opts.CodeDir = filepath.Join(env.Opts.Home, "work<!--archive")
			check(StatusMissing)
			must(t, step.Apply(ctx, env))
			before = snapshot(t, env.Opts.Home)
			check(StatusDone)
			if snapshot(t, env.Opts.Home) != before {
				t.Fatal("checking a literal comment delimiter in the path changed files")
			}

			for _, dir := range []string{"work\r\nfirst", "work\nfirst", "work\nsecond", "work"} {
				env.Opts.CodeDir = filepath.Join(env.Opts.Home, dir)
				check(StatusMissing)
				must(t, step.Apply(ctx, env))
				before = snapshot(t, env.Opts.Home)
				check(StatusDone)
				if snapshot(t, env.Opts.Home) != before {
					t.Fatalf("checking checkout %q changed files", dir)
				}
			}
		})
	}
}

func TestPromptLoadersPointAtCheckout(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentCodex}
	env := testEnv(t, o)
	must(t, configureCodex(context.Background(), env, nil))
	skills, config := codexPaths(env.Opts)
	b, err := os.ReadFile(filepath.Join(skills, "validate", "SKILL.md"))
	must(t, err)
	if !strings.Contains(string(b), filepath.Join(env.Opts.FactoryDir(), "prompts", "validate.md")) {
		t.Fatalf("loader does not reference checkout:\n%s", b)
	}
	if !strings.HasPrefix(string(b), "---\nname: validate\ndescription: \"") {
		t.Fatalf("missing skill frontmatter:\n%s", b)
	}
	// Lanes are explicit-only; /factory stays reachable by "use the factory".
	policy, err := os.ReadFile(filepath.Join(skills, "build", "agents", "openai.yaml"))
	must(t, err)
	if !strings.Contains(string(policy), "allow_implicit_invocation: false") {
		t.Fatalf("build skill is implicitly invocable:\n%s", policy)
	}
	if Exists(filepath.Join(skills, "factory", "agents", "openai.yaml")) {
		t.Fatal("/factory must stay implicitly invocable")
	}
	cfg, err := os.ReadFile(config)
	must(t, err)
	if !strings.Contains(string(cfg), "[mcp_servers.kindex]") {
		t.Fatalf("config.toml registers no kindex:\n%s", cfg)
	}
}

func TestEveryLoaderFrontmatterIsValidYAML(t *testing.T) {
	// Descriptions contain ": ", which an unquoted YAML scalar cannot hold, so
	// a strict YAML parser rejects the frontmatter. Every description must be
	// a double-quoted scalar that round-trips.
	o := allComponents()
	o.Agents = nil
	for _, a := range Agents() {
		o.Agents = append(o.Agents, a.ID)
	}
	env := testEnv(t, o)
	for _, a := range Agents() {
		must(t, a.configure(context.Background(), env, a))
	}
	byDesc := map[string]bool{}
	for _, p := range FactoryPrompts {
		byDesc[p.Description] = true
	}
	checked := 0
	err := filepath.WalkDir(env.Opts.Home, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(path, ".md") {
			return err
		}
		b, err := os.ReadFile(path)
		if err != nil || !strings.HasPrefix(string(b), "---\n") {
			return err
		}
		front := strings.SplitN(string(b)[4:], "\n---\n", 2)[0]
		for _, line := range strings.Split(front, "\n") {
			v, ok := strings.CutPrefix(line, "description: ")
			if !ok {
				continue
			}
			var desc string
			if err := json.Unmarshal([]byte(v), &desc); err != nil || !byDesc[desc] {
				t.Errorf("%s: description is not a quoted scalar that round-trips: %s", path, line)
			}
			checked++
		}
		return nil
	})
	must(t, err)
	// Every agent writes one loader per prompt.
	if want := len(FactoryPrompts) * len(Agents()); checked != want {
		t.Fatalf("checked %d descriptions, want %d", checked, want)
	}
	guarded := false
	for d := range byDesc {
		guarded = guarded || strings.Contains(d, ": ")
	}
	if !guarded {
		t.Fatal(`no description contains ": "; the test no longer guards anything`)
	}
}

func TestDryRunWritesNothing(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude, AgentOpenCode, AgentAntigravity}
	o.DryRun = true
	env := testEnv(t, o)
	env.DryRun = true
	for _, id := range o.Agents {
		a, _ := agentByID(id)
		must(t, a.configure(context.Background(), env, a))
	}
	if s := snapshot(t, env.Opts.Home); s != "" {
		t.Fatalf("dry run wrote files:\n%s", s)
	}
}

func TestBuildPlanOrdersAndValidates(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude}
	o.Home = t.TempDir()
	p, err := BuildPlan(o)
	must(t, err)
	var ids []string
	for _, s := range p.Steps {
		ids = append(ids, s.ID())
	}
	got := strings.Join(ids, " ")
	for _, pair := range [][2]string{
		{"nix.install", "devshell.clone"},
		{"devshell.build", "agent.claude-code.configure"},
		{"factory.clone", "factory.venv"},
		{"factory.venv", "factory.skill"},
		{"agent.claude-code.configure", "agent.claude-code.memory"},
	} {
		if strings.Index(got, pair[0]) > strings.Index(got, pair[1]) {
			t.Fatalf("%s must precede %s: %s", pair[0], pair[1], got)
		}
	}
	o.Agents = nil
	if _, err := BuildPlan(o); err == nil {
		t.Fatal("agents component without agents should fail validation")
	}
	o.Agents = []AgentID{"nope"}
	if _, err := BuildPlan(o); err == nil {
		t.Fatal("unknown agent should fail validation")
	}
}

func TestFactorySkillRendersBindingsAndIsIdempotent(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude, AgentCodex}
	env := testEnv(t, o)
	// Use only a fixture-owned native distribution; never discover the host CLI.
	native := filepath.Join(env.Opts.Home, ".local", "share", "cursor-agent", "versions", "1", "cursor-agent")
	write(t, native, "#!/bin/sh\nexit 91\n")
	env.searchDirs = []string{}
	env.lookPath = func(name string) (string, error) {
		if name == "cursor-agent" {
			return native, nil
		}
		return "", exec.ErrNotFound
	}
	s := factorySkillStep{}
	if st, _, _ := s.Check(context.Background(), env); st != StatusMissing {
		t.Fatalf("expected missing, got %v", st)
	}
	must(t, s.Apply(context.Background(), env))
	b, err := os.ReadFile(env.Opts.SkillPath())
	must(t, err)
	body := string(b)
	for _, want := range []string{
		env.Opts.FactoryDir() + "/prompts/validate.md",
		env.Opts.FactoryDir() + "/docs/standards/",
		`export FACTORY_HOME="` + env.Opts.FactoryDir() + `" FACTORY_RUNS_DIR="<target>/.factory/runs"`,
		`export FACTORY_VALIDATOR_AGENT="kickoff"`,
		`harness/factory.sh <run> "<target>/.factory/tasks/<run>.md" --repo "<work>" --runs "$FACTORY_RUNS_DIR"`,
		`"` + env.Opts.RunCheckoutPath() + `" start "<target>" <run> <base> <branch>`,
		`"` + env.Opts.RunCheckoutPath() + `" check "<target>" <run>`,
		`"` + env.Opts.RunCheckoutPath() + `" finish "<target>" <run>`,
		`"` + env.Opts.RunCheckoutPath() + `" list "<target>"`,
		`"` + env.Opts.RunCheckoutPath() + `" clean "<target>" <run>`,
		"ask which runs to clean up",
		"Never clean a run on your own.",
		`--repo "<work>" -- <the project's relevant check command>`,
		"Never commit, switch,\nreset, stash, rebase, merge, pull, clean or push in `<target>`",
		"validator/BRIEF.md",
		"## 2a. Pull context before the run",
		"Pull context on the ticket with Kinbase",
		"RULINGS are ratified direction and govern",
		"`[ticket/SNC-123]`",
		"Ask the human only what\nthe run cannot decide",
		"exact retry command",
		"harness/role_inputs.py prepare",
		"factory-setup --check-update",
		"in their own terminal",
		"harness/factory.sh <run>",
		"open the PR ready for review, never as a draft",
		"`gh pr create --repo <owner/repo> --base <base> --head <branch> --label Factory --title <title> --body-file <file>`",
		"`isResolved == false`",
		"each bot's latest\n   review body",
		"is an impasse only the human can clear",
		"| Validator seat | you, the agent your `/factory` loader names (setup's default: `claude` on `claude-opus-5-6`)",
		"| Orchestrator | `agy` on `gemini-4-carbon-high` |",
		"| Coder lane | `codex` on `gpt-6.2-sol` |",
		"| Tester lane | `cursor-agent` on `grok-4.7-high` |",
		"not a fixed rule",
		`FACTORY_CODER_AGENT="codex" FACTORY_CODER_MODEL="gpt-6.2-sol"`,
		`FACTORY_TESTER_AGENT="cursor-agent" FACTORY_TESTER_MODEL="grok-4.7-high"`,
		`FACTORY_ORCHESTRATOR_AGENT="agy" FACTORY_ORCHESTRATOR_MODEL="gemini-4-carbon-high"`,
		"coder  launch --repo <coder tree>  --prompt coder-brief.md  --agent codex --model gpt-6.2-sol",
		"tester launch --repo <tester tree> --prompt tester-brief.md --agent cursor-agent --model grok-4.7-high",
		"command -v cursor-agent && cursor-agent --version",
		"never post, comment or send\n  anything as them",
		"1. One ticket per run. Never hand a run the list, a backlog, or several tickets",
		"words for that one ticket: the part of their message naming it, plus any",
		"1; a bare \"yes\" names nothing. Never run \"part 1\".",
		"Claude Code (/factory)",
	} {
		if !strings.Contains(body, want) {
			t.Errorf("skill lacks %q", want)
		}
	}
	// Nothing from the signed-genesis era: no machine-wide authority, no
	// human signing step, no Playbook.
	for _, gone := range []string{".factory/authority", "factory-setup ceremony", "<human>.key", "PLAYBOOK", "Stop for the human",
		"--human-receipt", "{{", `--repo "<target>"`, "<candidate checkout>", "ollama pull", "record-statement", "Stage R", "genesis", "--engagement", "Tessera"} {
		if strings.Contains(body, gone) {
			t.Errorf("skill still mentions %q", gone)
		}
	}
	// Second check is a no-op even though the timestamp differs.
	if st, _, _ := s.Check(context.Background(), env); st != StatusDone {
		t.Fatalf("expected done after render, got %v", st)
	}
	// The run-checkout script the skill calls is installed, executable, and
	// re-installed when it loses its execute bit.
	if script, err := os.ReadFile(env.Opts.RunCheckoutPath()); err != nil || string(script) != string(runCheckoutScript) {
		t.Fatalf("run-checkout script not installed: %v", err)
	}
	must(t, os.Chmod(env.Opts.RunCheckoutPath(), 0o644))
	if st, _, _ := s.Check(context.Background(), env); st != StatusMissing {
		t.Fatalf("a non-executable run-checkout script must re-apply, got %v", st)
	}
	must(t, s.Apply(context.Background(), env))
	if st, _, _ := s.Check(context.Background(), env); st != StatusDone {
		t.Fatalf("expected done once the script is executable again, got %v", st)
	}
	// Changing a seat re-renders.
	env.Opts.Seats.Orchestrator = ParseSeat("codex")
	if st, _, _ := s.Check(context.Background(), env); st != StatusMissing {
		t.Fatalf("seat change must re-render, got %v", st)
	}
	// An agent the harness cannot launch blocks with the reason.
	env.Opts.Seats.Coder = ParseSeat("gpt:gpt-6.2-sol")
	if st, detail, _ := s.Check(context.Background(), env); st != StatusBlocked || !strings.Contains(detail, "coder:") || !strings.Contains(detail, "native codex") {
		t.Fatalf("expected blocked on bad seat, got %v %q", st, detail)
	}
}

func TestFactoryLoaderPointsAtGeneratedSkill(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude}
	env := testEnv(t, o)
	must(t, configureClaude(context.Background(), env, nil))
	commands, _, _ := claudePaths(env.Opts)
	b, err := os.ReadFile(filepath.Join(commands, "factory.md"))
	must(t, err)
	if !strings.Contains(string(b), env.Opts.SkillPath()) || !strings.Contains(string(b), "The task: $ARGUMENTS") {
		t.Fatalf("/factory loader wrong:\n%s", b)
	}
	// Role loaders bind $FACTORY_HOME, the one location the prompts cite.
	for _, name := range []string{"validate", "build"} {
		b, err := os.ReadFile(filepath.Join(commands, name+".md"))
		must(t, err)
		body := string(b)
		if !strings.Contains(body, filepath.Join(env.Opts.FactoryDir(), "prompts", name+".md")) ||
			!strings.Contains(body, "$FACTORY_HOME on this machine is "+env.Opts.FactoryDir()) ||
			strings.Contains(body, "~/Code") || strings.Contains(body, "PLAYBOOK") {
			t.Fatalf("/%s loader wrong:\n%s", name, body)
		}
	}
}

func TestNormalizeRepo(t *testing.T) {
	cases := map[string]string{
		"https://github.com/wandercom/tooling-devshell":     "github.com/wandercom/tooling-devshell",
		"https://github.com/wandercom/tooling-devshell.git": "github.com/wandercom/tooling-devshell",
		"git@github.com:wandercom/tooling-devshell.git":     "github.com/wandercom/tooling-devshell",
		"ssh://git@github.com/wandercom/tooling-devshell":   "github.com/wandercom/tooling-devshell",
	}
	for in, want := range cases {
		if got := normalizeRepo(in); got != want {
			t.Errorf("normalizeRepo(%q) = %q, want %q", in, got, want)
		}
	}
}

// snapshot renders every regular file under root with its content so tests
// can assert idempotence and dry-run purity.
func snapshot(t *testing.T, root string) string {
	t.Helper()
	var b strings.Builder
	err := filepath.WalkDir(root, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.Type().IsRegular() {
			c, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			rel, _ := filepath.Rel(root, path)
			b.WriteString(rel + "\n" + string(c) + "\n")
		}
		return nil
	})
	must(t, err)
	return b.String()
}

func readJSONT(t *testing.T, path string) map[string]any {
	t.Helper()
	b, err := os.ReadFile(path)
	must(t, err)
	m := map[string]any{}
	must(t, json.Unmarshal(b, &m))
	return m
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestCodexPathsHonourCodexHome(t *testing.T) {
	// A Codex profile (CODEX_HOME) keeps its config, hooks and skills out of ~/.codex.
	o := Options{Home: "/h"}
	t.Setenv("CODEX_HOME", "/cx")
	if s, c := codexPaths(o); s != "/cx/skills" || c != "/cx/config.toml" {
		t.Fatalf("CODEX_HOME ignored: %s %s", s, c)
	}
	// A relative CODEX_HOME names one directory, not one per working directory.
	t.Setenv("CODEX_HOME", "rel-codex")
	if _, c := codexPaths(o); !filepath.IsAbs(c) || !strings.HasSuffix(c, "/rel-codex/config.toml") {
		t.Fatalf("relative CODEX_HOME not made absolute: %s", c)
	}
	t.Setenv("CODEX_HOME", "")
	if _, c := codexPaths(o); c != "/h/.codex/config.toml" {
		t.Fatalf("default moved: %s", c)
	}
}
