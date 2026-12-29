package setup

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// mcpServersOf reads the MCP servers an agent's config file holds.
func mcpServersOf(t *testing.T, env *Env, id AgentID) (string, map[string]any) {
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
				return f, servers
			}
		}
	}
	t.Fatalf("%s: no config file holds MCP servers", id)
	return "", nil
}

// Every agent, set up fresh, gets kindex and signet and none of the retired
// servers. One an earlier release registered goes on the next run, and one the
// user defined under the same name stays.
func TestRetiredServersAreNeitherRegisteredNorLeftBehind(t *testing.T) {
	for _, a := range Agents() {
		t.Run(string(a.ID), func(t *testing.T) {
			o := allComponents()
			o.Agents = []AgentID{a.ID}
			env := testEnv(t, o)
			step := &agentConfigureStep{agent: a}
			must(t, step.Apply(context.Background(), env))
			file, servers := mcpServersOf(t, env, a.ID)
			if len(servers) != 2 || servers["kindex"] == nil || servers["signet"] == nil {
				t.Fatalf("a fresh setup registers %v", servers)
			}
			fresh := mustRead(t, file)

			mine := "/opt/mine/pact-mcp"
			if filepath.Ext(file) == ".toml" {
				must(t, os.WriteFile(file, []byte(fresh+
					"\n[mcp_servers.constrain]\ncommand = \""+env.Opts.DevshellBin("constrain-mcp")+"\"\n"+
					"\n[mcp_servers.constrain.env]\nA = \"b\"\n"+
					"\n# mine\n[mcp_servers.pact]\ncommand = \""+mine+"\"\n"+
					"\n[mcp_servers.transmogrifier]\ncommand = \""+env.Opts.DevshellBin("transmog-mcp")+"\"\n"), 0o600))
			} else {
				command := func(path string) any {
					if a.ID == AgentOpenCode {
						return []any{path}
					}
					return path
				}
				must(t, env.mergeJSON(file, func(m map[string]any) {
					key := "mcpServers"
					if a.ID == AgentOpenCode {
						key = "mcp"
					}
					s := subMap(m, key)
					s["constrain"] = map[string]any{"command": command(env.Opts.DevshellBin("constrain-mcp"))}
					s["pact"] = map[string]any{"command": command(mine)}
					s["transmogrifier"] = map[string]any{"command": command(env.Opts.DevshellBin("transmog-mcp"))}
				}))
			}
			if st, _, _ := step.Check(context.Background(), env); st == StatusDone {
				t.Fatal("an agent still holding a retired server reads as done")
			}
			must(t, step.Apply(context.Background(), env))
			_, servers = mcpServersOf(t, env, a.ID)
			if len(servers) != 3 || servers["constrain"] != nil || servers["transmogrifier"] != nil || servers["pact"] == nil {
				t.Fatalf("after a re-run: %v", servers)
			}
			after := mustRead(t, file)
			if !strings.Contains(after, mine) {
				t.Fatalf("the user's own server was changed:\n%s", after)
			}
			if filepath.Ext(file) == ".toml" && !strings.Contains(after, "# mine\n[mcp_servers.pact]") {
				t.Fatalf("the comment on the user's table was lost:\n%s", after)
			}
			if st, detail, _ := step.Check(context.Background(), env); st != StatusDone {
				t.Fatalf("not done after the re-run: %v %q", st, detail)
			}
			must(t, step.Apply(context.Background(), env))
			if mustRead(t, file) != after {
				t.Fatal("a further run changed the file")
			}
		})
	}
}
