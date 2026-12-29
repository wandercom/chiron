package setup

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
)

// mcpServersOf reads the MCP servers an agent's config file holds.
func mcpServersOf(t *testing.T, env *Env, id AgentID) (file, key string, servers map[string]any) {
	t.Helper()
	for _, f := range ConfigFiles(env.Opts, id) {
		if !Exists(f) {
			continue
		}
		var m map[string]any
		switch filepath.Ext(f) {
		case ".toml":
			m = decodeTOML(t, f)
		case ".json":
			m = readJSONT(t, f)
		}
		for _, key := range []string{"mcpServers", "mcp", "mcp_servers"} {
			if servers, ok := m[key].(map[string]any); ok {
				return f, key, servers
			}
		}
	}
	t.Fatalf("%s: no config file holds MCP servers", id)
	return "", "", nil
}

// Every agent, set up fresh, gets kindex and none of the retired
// servers. One an earlier release registered goes on the next run. One the
// user changed or wrote stays as it is, even when it runs the same command.
func TestRetiredServersAreNeitherRegisteredNorLeftBehind(t *testing.T) {
	for _, a := range Agents() {
		t.Run(string(a.ID), func(t *testing.T) {
			o := allComponents()
			o.Agents = []AgentID{a.ID}
			env := testEnv(t, o)
			step := &agentConfigureStep{agent: a}
			must(t, step.Apply(context.Background(), env))
			file, key, servers := mcpServersOf(t, env, a.ID)
			if len(servers) != 1 || servers["kindex"] == nil {
				t.Fatalf("a fresh setup registers %v", servers)
			}

			constrain, pact := env.Opts.DevshellBin("constrain-mcp"), env.Opts.DevshellBin("pact-mcp")
			transmog := env.Opts.DevshellBin("transmog-mcp")
			write := func(old, mine map[string]string) {
				if key == "mcp_servers" {
					body := mustRead(t, file)
					for name, command := range old {
						body += "\n[mcp_servers." + name + "]\ncommand = \"" + command + "\"\n"
					}
					for name, command := range mine {
						body += "\n# mine\n[mcp_servers." + name + "]\ncommand = \"" + command + "\"\nargs = [\"--mine\"]\n"
					}
					must(t, os.WriteFile(file, []byte(body), 0o600))
					return
				}
				must(t, env.mergeJSON(file, func(m map[string]any) {
					entry := func(command string) map[string]any {
						switch a.ID {
						case AgentOpenCode:
							return map[string]any{"type": "local", "command": []any{command}, "enabled": true}
						case AgentAntigravity:
							return map[string]any{"command": command}
						}
						return map[string]any{"type": "stdio", "command": command}
					}
					s := subMap(m, key)
					for name, command := range old {
						s[name] = entry(command)
					}
					for name, command := range mine {
						e := entry(command)
						if list, ok := e["command"].([]any); ok {
							e["command"] = append(list, "--mine")
						} else {
							e["args"] = []any{"--mine"}
						}
						s[name] = e
					}
				}))
			}
			write(map[string]string{"constrain": constrain, "transmogrifier": transmog}, map[string]string{"pact": pact})
			_, _, servers = mcpServersOf(t, env, a.ID)
			mine := servers["pact"]

			if st, _, _ := step.Check(context.Background(), env); st == StatusDone {
				t.Fatal("an agent still holding a retired server reads as done")
			}
			must(t, step.Apply(context.Background(), env))
			_, _, servers = mcpServersOf(t, env, a.ID)
			if len(servers) != 2 || servers["constrain"] != nil || servers["transmogrifier"] != nil {
				t.Fatalf("after a re-run: %v", servers)
			}
			if !reflect.DeepEqual(servers["pact"], mine) {
				t.Fatalf("the user's own server changed from %v to %v", mine, servers["pact"])
			}
			if st, detail, _ := step.Check(context.Background(), env); st != StatusDone {
				t.Fatalf("not done after the re-run: %v %q", st, detail)
			}
			after := mustRead(t, file)
			must(t, step.Apply(context.Background(), env))
			if mustRead(t, file) != after {
				t.Fatal("a further run changed the file")
			}
		})
	}
}

// Removing a Codex table takes that table alone: a server with settings in a
// subtable stays whole, and so does a table under a header the line-based view
// does not recognise, such as one with a comment after it.
func TestRetiredCodexTablesLeaveTheRestOfTheFile(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentCodex}
	env := testEnv(t, o)
	bin := env.Opts.DevshellBin
	server := func(name, binary string) string {
		return "[mcp_servers." + name + "]\ncommand = \"" + bin(binary) + "\"\n"
	}
	for name, c := range map[string]struct {
		src  string
		gone string
		keep []string
	}{
		"comment before the next table": {
			src:  server("constrain", "constrain-mcp") + "\n# about mine\n[mine]\nk = 1\n",
			gone: "mcp_servers.constrain",
			keep: []string{"# about mine\n[mine]\nk = 1\n"},
		},
		"env subtable": {
			src:  server("pact", "pact-mcp") + "\n[mcp_servers.pact.env]\nA = \"b\"\n",
			keep: []string{server("pact", "pact-mcp"), "[mcp_servers.pact.env]\nA = \"b\"\n"},
		},
		"env subtable under a commented header": {
			src:  "[mine]\nk = 1\n[mcp_servers.pact.env] # keep\nA = \"b\"\n" + server("pact", "pact-mcp"),
			keep: []string{server("pact", "pact-mcp"), "[mcp_servers.pact.env] # keep\nA = \"b\"\n"},
		},
		"next header has a comment": {
			src:  server("transmogrifier", "transmog-mcp") + "[mine] # keep\nk = 1\n",
			keep: []string{"[mine] # keep\nk = 1\n"},
		},
	} {
		t.Run(name, func(t *testing.T) {
			_, config := codexPaths(env.Opts)
			must(t, os.MkdirAll(filepath.Dir(config), 0o700))
			must(t, os.WriteFile(config, []byte(c.src), 0o600))
			must(t, configureCodex(context.Background(), env, nil))
			got := mustRead(t, config)
			decodeTOML(t, config)
			if c.gone != "" && strings.Contains(got, c.gone) {
				t.Errorf("%s is still there:\n%s", c.gone, got)
			}
			for _, keep := range c.keep {
				if !strings.Contains(got, keep) {
					t.Errorf("lost %q:\n%s", keep, got)
				}
			}
			if !configuredCodex(env, nil) {
				t.Error("not configured after a run, so setup would repeat forever")
			}
		})
	}
}

// signet-eval was the tool-call guard. A fresh setup leaves no trace of it. On
// a machine an earlier release gave it to, it goes on working: its hooks, its
// server and its rules stay to the byte, or the agent would run unguarded.
func TestSignetEvalIsNeitherInstalledNorTakenAway(t *testing.T) {
	for _, a := range Agents() {
		t.Run(string(a.ID), func(t *testing.T) {
			o := allComponents()
			o.Agents = []AgentID{a.ID}
			env := testEnv(t, o)
			step := &agentConfigureStep{agent: a}
			must(t, step.Apply(context.Background(), env))
			if s := snapshot(t, env.Opts.Home); strings.Contains(s, "signet") {
				t.Fatalf("a fresh setup names signet:\n%s", s)
			}

			home := env.Opts.Home
			guard := env.Opts.DevshellBin("signet-eval")
			hook := `{"hooks":{"PreToolUse":[{"matcher":"","hooks":[{"type":"command","command":"` + guard + `"}]}]}}`
			kept := map[string]string{
				filepath.Join(home, ".signet", "rules.yaml"):                               "# wander-rules-v1\n",
				filepath.Join(home, ".codex", "hooks.json"):                                hook,
				filepath.Join(home, ".gemini", "config", "hooks.json"):                     hook,
				filepath.Join(home, ".config", "opencode", "plugins", "factory-policy.js"): "// " + guard + "\n",
				filepath.Join(home, ".pi", "agent", "extensions", "factory-policy.ts"):     "// " + guard + "\n",
				filepath.Join(primeRoot(env.Opts), "extensions", "factory-policy.ts"):      "// " + guard + "\n",
			}
			for file, body := range kept {
				must(t, os.MkdirAll(filepath.Dir(file), 0o755))
				must(t, os.WriteFile(file, []byte(body), 0o600))
			}
			_, settings, _ := claudePaths(env.Opts)
			must(t, env.mergeJSON(settings, func(m map[string]any) {
				m["hooks"] = map[string]any{"PreToolUse": []any{guard}}
			}))
			file, key, _ := mcpServersOf(t, env, a.ID)
			if key == "mcp_servers" {
				must(t, os.WriteFile(file, []byte(mustRead(t, file)+"\n[mcp_servers.signet]\ncommand = \""+guard+"\"\nargs = [\"serve\"]\n\n[features]\nhooks = true\n"), 0o600))
			} else {
				must(t, env.mergeJSON(file, func(m map[string]any) {
					subMap(m, key)["signet"] = map[string]any{"command": guard, "args": []any{"serve"}}
				}))
			}
			kept[settings], kept[file] = mustRead(t, settings), mustRead(t, file)

			if st, detail, _ := step.Check(context.Background(), env); st != StatusDone {
				t.Fatalf("an agent that still has the old guard reads as %v %q", st, detail)
			}
			must(t, step.Apply(context.Background(), env))
			for file, body := range kept {
				if mustRead(t, file) != body {
					t.Errorf("setup changed %s", file)
				}
			}
		})
	}
}

// A script that still asks for the guard is told that it gets none.
func TestThePolicyComponentIsRefused(t *testing.T) {
	o := allComponents()
	o.Agents = []AgentID{AgentClaude}
	o.Home = t.TempDir()
	o.Components = append(o.Components, "policy")
	if _, err := BuildPlan(o); err == nil || !strings.Contains(err.Error(), "signet-eval") {
		t.Fatalf("got %v", err)
	}
}

// The old guard's hooks run it out of the devshell link. A devshell without it
// must not take the link's place while one of them is wired: a hook whose
// program is gone lets every call through.
func TestARebuildNeverTakesTheOldGuardFromUnderItsHooks(t *testing.T) {
	for name, c := range map[string]struct {
		wired string // the file that runs the guard, relative to home
		built bool   // whether the new devshell has the guard
		moved bool
	}{
		"Claude Code, gone":     {".claude/settings.json", false, false},
		"Codex, gone":           {".codex/hooks.json", false, false},
		"Antigravity, gone":     {".gemini/config/hooks.json", false, false},
		"OpenCode, gone":        {".config/opencode/plugins/our-policy.js", false, false},
		"pi, gone":              {".pi/agent/extensions/our-policy.ts", false, false},
		"prime-agent, gone":     {".prime/agent/extensions/our-policy.ts", false, false},
		"Claude Code, there":    {".claude/settings.json", true, true},
		"nobody runs it, gone":  {"", false, true},
		"nobody runs it, there": {"", true, true},
	} {
		t.Run(name, func(t *testing.T) {
			env := testEnv(t, allComponents())
			t.Setenv("PRIME_AGENT_CODING_AGENT_DIR", "")
			// Nothing on the machine that runs this test is found or run.
			env.searchDirs = []string{}
			env.lookPath = func(n string) (string, error) {
				if n == "nix" {
					return "/bin/nix", nil
				}
				return "", exec.ErrNotFound
			}
			environment := func(guard bool) string {
				dir, err := filepath.EvalSymlinks(t.TempDir()) // a Mac's is behind a link
				must(t, err)
				must(t, os.MkdirAll(filepath.Join(dir, "bin"), 0o755))
				if guard {
					must(t, os.WriteFile(filepath.Join(dir, "bin", "signet-eval"), []byte("#!/bin/sh\n"), 0o755))
				}
				return dir
			}
			before, after := environment(true), environment(c.built)
			want := before
			if c.moved {
				want = after
			}
			link := env.Opts.DevshellLink()
			must(t, os.MkdirAll(filepath.Dir(link), 0o755))
			must(t, os.Symlink(before, link))
			env.run = func(_ context.Context, cmd *exec.Cmd) error {
				at := slices.Index(cmd.Args, "--out-link")
				if at < 0 || !strings.HasPrefix(cmd.Args[at+1], link) {
					return fmt.Errorf("unexpected command %v", cmd.Args)
				}
				out, built := cmd.Args[at+1], after
				if cmd.Args[2] != ".#default" {
					built = cmd.Args[2]
				} else {
					// The checkout may change between two builds of it.
					after = environment(false)
				}
				_ = os.Remove(out)
				return os.Symlink(built, out)
			}
			if c.wired != "" {
				file := filepath.Join(env.Opts.Home, c.wired)
				must(t, os.MkdirAll(filepath.Dir(file), 0o755))
				must(t, os.WriteFile(file, []byte(`"`+env.Opts.DevshellBin("signet-eval")+` --adapter x"`), 0o600))
			}

			err := devshellBuildStep{}.Apply(context.Background(), env)
			if (err == nil) != c.moved {
				t.Fatalf("got %v", err)
			}
			if err != nil && !strings.Contains(err.Error(), c.wired) {
				t.Errorf("the message doesn't name the file: %v", err)
			}
			if got, _ := os.Readlink(link); got != want {
				t.Errorf("the link points at %s, want %s", got, want)
			}
			if _, err := os.Lstat(link + "-next"); !os.IsNotExist(err) {
				t.Errorf("the trial link was left behind: %v", err)
			}
		})
	}
}
