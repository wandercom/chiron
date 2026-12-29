package setup

import (
	"context"
	"os"
	"path/filepath"
	"reflect"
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

// Every agent, set up fresh, gets kindex and signet and none of the retired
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
			if len(servers) != 2 || servers["kindex"] == nil || servers["signet"] == nil {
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
			if len(servers) != 3 || servers["constrain"] != nil || servers["transmogrifier"] != nil {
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
			_, config, _ := codexPaths(env.Opts)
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
