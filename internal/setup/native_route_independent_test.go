package setup

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestIndependentNativeFactorySetupPlan checks plan construction only, never a
// setup runner or provider. Grok runs on Cursor; the Grok CLI has no adapter.
func TestIndependentNativeFactorySetupPlan(t *testing.T) {
	home := t.TempDir()
	o := DefaultOptions()
	o.Home = home
	o.CodeDir = filepath.Join(home, "Code")
	o.Components = []Component{ComponentFactory}
	if o.Seats.Tester.Agent != "cursor-agent" || o.Seats.Tester.Model != "grok-4.7-high" {
		t.Fatalf("native intended default lost: %+v", o.Seats.Tester)
	}
	if p, err := BuildPlan(o); p == nil || err != nil {
		t.Fatalf("the shipped default must plan without a flag: plan=%v err=%v", p, err)
	}
	o.Seats.Tester.Agent = "grok"
	if p, err := BuildPlan(o); p != nil || err == nil || !strings.Contains(err.Error(), "--tester") || !strings.Contains(err.Error(), "cursor-agent") {
		t.Fatalf("the Grok CLI must be refused and name the supported route: plan=%v err=%v", p, err)
	}
	o.Seats.Tester = Seat{Agent: "codex", Model: "gpt-fixture"}
	o.Seats.Orchestrator = Seat{Agent: "agy", Model: "gemini-fixture"}
	if p, err := BuildPlan(o); p == nil || err != nil || p.Options.Seats.Tester != o.Seats.Tester {
		t.Fatalf("exact supported explicit synthetic plan failed: %v %v", p, err)
	}
	for _, seat := range []Seat{{Agent: "cursor-agent", Model: "gemini-fixture"}, {Agent: "agy", Model: "claude-fixture"}, {Agent: "agy", Model: "grok-fixture"}, {Agent: "claude", Model: "openai/gpt-fixture"}} {
		c := o
		c.Seats.Tester = seat
		if p, err := BuildPlan(c); p != nil || err == nil || !strings.Contains(err.Error(), seat.Model) {
			t.Fatalf("cross-family plan admitted: %+v %v %v", seat, p, err)
		}
	}
	o.Seats = DefaultSeats()
	o.Components = []Component{ComponentAgents}
	o.Agents = []AgentID{AgentCodex}
	if p, err := BuildPlan(o); p == nil || err != nil {
		t.Fatalf("unrelated plan blocked: %v", err)
	}
	if entries, err := os.ReadDir(home); err != nil || len(entries) != 0 {
		t.Fatalf("plan changed isolated home: %v %v", entries, err)
	}
}
