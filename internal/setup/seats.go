package setup

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

// Seat is the agent, and optionally the model, that holds one Factory role.
// An empty Model runs the agent's own configured default.
type Seat struct {
	Agent string
	Model string
}

// ParseSeat reads AGENT[:MODEL]. An agent never contains ':', so a model such
// as glm-5.3:cloud may.
func ParseSeat(text string) Seat {
	agent, model, _ := strings.Cut(strings.TrimSpace(text), ":")
	return Seat{Agent: agent, Model: model}
}

func (s Seat) String() string {
	if s.Model == "" {
		return s.Agent
	}
	return s.Agent + ":" + s.Model
}

// Seats binds every Factory role to the agent and model that runs it.
type Seats struct {
	Validator    Seat
	Orchestrator Seat
	Coder        Seat
	Tester       Seat
}

// DefaultSeats is the standard set factory-setup ships: Claude validates,
// Antigravity orchestrates, Codex codes and Grok tests through Cursor's agent.
func DefaultSeats() Seats {
	return Seats{
		Validator:    Seat{Agent: "claude", Model: "claude-opus-5-6"},
		Orchestrator: Seat{Agent: "agy", Model: "gemini-4-carbon-high"},
		Coder:        Seat{Agent: "codex", Model: "gpt-6.2-sol"},
		Tester:       Seat{Agent: "cursor-agent", Model: "grok-4.7-high"},
	}
}

// The agents each seat accepts: the Validator is the agent /factory runs in; the
// Orchestrator is one the pinned Factory's harness/run_record.py resident_command
// can launch; Coder and Tester as harness/tmux_lane.sh lists them.
var (
	validatorAgents    = []string{"codex", "ollama", "claude", "claude-ollama", "agy", "muse", "cursor-agent", "prime-agent"}
	orchestratorAgents = []string{"agy", "codex", "claude", "muse", "cursor-agent", "prime-agent"}
	laneAgents         = []string{"codex", "codex-interactive", "codex-ollama", "cursor-agent", "claude", "claude-ollama", "agy", "muse", "pi", "prime-agent"}
	// Agents on a local model have no default to fall back on.
	agentsNeedingModel = []string{"ollama", "claude-ollama", "codex-ollama", "pi"}
)

// piModel is the form harness/agents.py pi_model takes: Pi matches a bare name loosely.
var piModel = regexp.MustCompile(`^[A-Za-z0-9._-]+/[A-Za-z0-9._:/-]+$`)

// Validate rejects a seat the Factory harness cannot launch.
func (s Seats) Validate() error {
	for _, c := range []struct {
		role  string
		seat  Seat
		allow []string
	}{
		{"validator", s.Validator, validatorAgents},
		{"orchestrator", s.Orchestrator, orchestratorAgents},
		{"coder", s.Coder, laneAgents},
		{"tester", s.Tester, laneAgents},
	} {
		if err := nativeModelRoute(c.seat); err != nil {
			return fmt.Errorf("%s: %w; choose --%s <native-agent>:<exact-model>", c.role, err, c.role)
		}
		if !slices.Contains(c.allow, c.seat.Agent) {
			return fmt.Errorf("%s agent must be one of %s, got %q", c.role, strings.Join(c.allow, "|"), c.seat.Agent)
		}
		if c.seat.Model == "" && slices.Contains(agentsNeedingModel, c.seat.Agent) {
			return fmt.Errorf("%s on %s needs a model (%s:<model>)", c.role, c.seat.Agent, c.seat.Agent)
		}
		if c.seat.Agent == "pi" && !piModel.MatchString(c.seat.Model) {
			return fmt.Errorf("%s on pi needs its model as pi:<provider>/<model>, both as Pi's models.json names them, got %q", c.role, c.seat.Model)
		}
	}
	return nil
}

// nativeModelRoute rejects known cross-family configurations; availability is
// the selected native CLI's own decision, not an installer model list.
func nativeModelRoute(s Seat) error {
	if s.Agent == "grok" {
		return fmt.Errorf("the Grok CLI has no Factory adapter; run Grok model %q on cursor-agent; no model or harness was substituted", s.Model)
	}
	if slices.Contains(agentsNeedingModel, s.Agent) || s.Model == "" {
		return nil
	}
	name := strings.ToLower(s.Model)
	if slash := strings.LastIndex(name, "/"); slash >= 0 {
		name = name[slash+1:]
	}
	for _, family := range []struct {
		prefixes []string
		agents   []string
	}{
		{[]string{"claude", "opus", "sonnet", "haiku", "fable"}, []string{"claude"}},
		{[]string{"gpt", "codex", "sol", "o1", "o3", "o4"}, []string{"codex", "codex-interactive"}},
		{[]string{"gemini", "argon"}, []string{"agy"}},
		{[]string{"grok", "composer"}, []string{"cursor-agent"}},
		{[]string{"muse", "llama"}, []string{"muse"}},
	} {
		known := slices.ContainsFunc(family.prefixes, func(prefix string) bool {
			return name == prefix || strings.HasPrefix(name, prefix+"-")
		})
		if known && !slices.Contains(family.agents, s.Agent) {
			return fmt.Errorf("model %q cannot run on %q; use its native %s; no model or harness was substituted", s.Model, s.Agent, strings.Join(family.agents, " or "))
		}
	}
	return nil
}

// runs reports whether any seat runs agent.
func (s Seats) runs(agent string) bool {
	return slices.ContainsFunc([]Seat{s.Validator, s.Orchestrator, s.Coder, s.Tester}, func(x Seat) bool { return x.Agent == agent })
}

// SeatAgents are the agents the seats run that factory-setup installs and
// configures, in menu order. The Cursor CLI is not one: cursorInstallStep
// installs it.
func SeatAgents(s Seats) []AgentID {
	var out []AgentID
	for _, a := range agents {
		if slices.ContainsFunc([]Seat{s.Validator, s.Orchestrator, s.Coder, s.Tester}, func(x Seat) bool { return seatBinary(x.Agent) == a.Binary }) {
			out = append(out, a.ID)
		}
	}
	return out
}

// seatBinary is the executable a seat's agent runs as.
func seatBinary(agent string) string {
	switch agent {
	case "ollama", "codex-interactive", "codex-ollama": // ollama is Codex on a local model
		return "codex"
	case "claude-ollama":
		return "claude"
	case "cursor-agent":
		return "cursor-agent"
	}
	return agent
}

// seatInstall is how to install a seat's executable when it is missing.
func seatInstall(binary string) string {
	switch binary {
	case "claude", "codex", "agy", "prime-agent":
		for _, a := range agents {
			if a.Binary == binary {
				return a.Install
			}
		}
	case "cursor-agent":
		return "curl https://cursor.com/install -fsS | bash"
	case "ollama":
		return "https://ollama.com"
	}
	return "see harness/agents.py in the Factory checkout"
}

// seatToolName is how a person knows a seat's executable.
var seatToolName = map[string]string{
	"claude":       "Claude Code",
	"codex":        "the Codex CLI",
	"agy":          "the Antigravity CLI (agy)",
	"cursor-agent": "the Cursor CLI (cursor-agent)",
	"prime-agent":  "prime-agent",
	"pi":           "Pi",
	"ollama":       "Ollama",
}

// MissingSeatTools is a next step for each seat's executable that is not
// installed, once per executable, and for a `cursor-agent` on PATH that is not Cursor's. Bare `agent` is
// ambiguous and must not stand in for Cursor.
func MissingSeatTools(env *Env) []NextStep {
	s := env.Opts.Seats
	seen := map[string]bool{}
	var out []NextStep
	for _, c := range []struct {
		role string
		seat Seat
	}{{"validator", s.Validator}, {"orchestrator", s.Orchestrator}, {"coder", s.Coder}, {"tester", s.Tester}} {
		bin := seatBinary(c.seat.Agent)
		if seen[bin] {
			continue
		}
		seen[bin] = true
		name := seatToolName[bin]
		if name == "" {
			name = bin
		}
		// An agent this run installs says itself what it still needs.
		if a := slices.IndexFunc(agents, func(a *Agent) bool { return a.Binary == bin }); a >= 0 && env.Opts.Has(ComponentAgents) && slices.Contains(env.Opts.Agents, agents[a].ID) {
			continue
		}
		path, ok := env.Have(bin)
		if bin == "cursor-agent" && (!ok || !isCursorAgent(path)) {
			if conflict := cursorInstallConflict(env); conflict != "" {
				out = append(out, NextStep{
					Title: "Put the Cursor CLI first on your PATH, for the " + c.role + " seat",
					Text:  conflict + "; Cursor's installer can replace the generic agent alias. Install the dedicated cursor-agent executable without replacing that tool, or explicitly select a different supported native seat.",
				})
				continue
			}
		}
		if ok {
			continue
		}
		step := NextStep{Title: "Install " + name + " for the " + c.role + " seat"}
		if bin == "cursor-agent" {
			step.Text = "The command-line agent, not the Cursor desktop app."
		}
		if install := seatInstall(bin); strings.HasPrefix(install, "http") || strings.HasPrefix(install, "see ") {
			step.Text = strings.TrimSpace(step.Text + " " + strings.ToUpper(install[:1]) + install[1:] + ".")
		} else {
			step.Cmds = []string{install}
			// npm comes with Node.js, which a fresh machine lacks.
			if strings.HasPrefix(install, "npm ") {
				if _, ok := env.Have("npm"); !ok {
					step.Text = "It installs with npm, which comes with Node.js: install Node.js first (https://nodejs.org)."
				}
			}
		}
		out = append(out, step)
	}
	return out
}

// isCursorAgent recognizes the actual versioned Cursor distribution locations.
// A filename or substring alone cannot identify its owner, and an unknown copy
// is not a reason to execute it or overwrite an installed foreign binary.
func isCursorAgent(path string) bool {
	real, err := filepath.EvalSymlinks(path)
	if err != nil {
		return false
	}
	info, err := os.Stat(real)
	if err != nil || !info.Mode().IsRegular() || info.Mode()&0o111 == 0 {
		return false
	}
	parts := strings.Split(filepath.ToSlash(real), "/")
	if len(parts) < 5 {
		return false
	}
	last := parts[len(parts)-5:]
	if last[4] != "cursor-agent" && last[4] != "agent" {
		return false
	}
	// Native installer: share/cursor-agent/versions/<release>/<executable>.
	// Homebrew cask: Caskroom/cursor-cli/<release>/dist-package/<executable>.
	return (last[0] == "share" && last[1] == "cursor-agent" && last[2] == "versions" && last[3] != "") ||
		(last[0] == "Caskroom" && last[1] == "cursor-cli" && last[2] != "" && last[3] == "dist-package")
}

// cursorInstallConflict preserves both the dedicated executable and any
// non-Cursor generic alias the vendor installer could overwrite.
func cursorInstallConflict(env *Env) string {
	for _, name := range []string{"cursor-agent", "agent"} {
		if path, ok := env.Have(name); ok && !isCursorAgent(path) {
			return path + " is another tool named " + name
		}
		// The vendor installer writes ~/.local/bin even when PATH finds another
		// copy first. A hidden local alias or dangling symlink is not permission
		// to replace it.
		local := env.Opts.LocalBin(name)
		if _, err := os.Lstat(local); err == nil {
			real, resolveErr := filepath.EvalSymlinks(local)
			if resolveErr != nil || !isCursorAgent(real) {
				return local + " is another or unresolved tool named " + name
			}
		} else if !os.IsNotExist(err) {
			return "cannot verify installer destination " + local
		}
	}
	return ""
}

// cursorInstallStep installs the dedicated Cursor CLI executable. It is not one of the configured agents: the Factory starts it
// with everything it needs.
type cursorInstallStep struct{}

func (cursorInstallStep) ID() string    { return "agent.cursor-agent.install" }
func (cursorInstallStep) Title() string { return "Install the Cursor CLI (cursor-agent)" }

func (cursorInstallStep) Check(_ context.Context, env *Env) (Status, string, error) {
	if p, ok := env.Have("cursor-agent"); ok && isCursorAgent(p) {
		return StatusDone, p, nil
	}
	if conflict := cursorInstallConflict(env); conflict != "" {
		return StatusSkipped, conflict + "; preserve that executable and install Cursor separately", nil
	}
	return StatusMissing, seatInstall("cursor-agent"), nil
}

func (step cursorInstallStep) Apply(ctx context.Context, env *Env) error {
	status, reason, err := step.Check(ctx, env)
	if err != nil || status == StatusDone {
		return err
	}
	if status != StatusMissing {
		return fmt.Errorf("Cursor installer refused: %s", reason)
	}
	return env.Shell(ctx, env.Opts.Home, seatInstall("cursor-agent"))
}
