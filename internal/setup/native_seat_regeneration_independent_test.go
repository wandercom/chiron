package setup

import (
	"strings"
	"testing"
)

func TestIndependentSkillRegenerationBindsSelectedSeats(t *testing.T) {
	o := allComponents()
	o.CoderChosen = true
	o.Seats = Seats{
		Validator:    Seat{Agent: "claude", Model: "claude-fixture"},
		Orchestrator: Seat{Agent: "agy", Model: "gemini-fixture"},
		Coder:        Seat{Agent: "codex", Model: "gpt-fixture"},
		Tester:       Seat{Agent: "cursor-agent", Model: "composer-fixture'$(printf unsafe)"},
	}
	must(t, o.Seats.Validate())
	rendered, err := renderFactorySkill(testEnv(t, o))
	must(t, err)
	line := skillLine(t, string(rendered), "Regenerate this file with ")
	want := `factory-setup --components factory --validator 'claude:claude-fixture' --orchestrator 'agy:gemini-fixture' --coder 'codex:gpt-fixture' --tester 'cursor-agent:composer-fixture'"'"'$(printf unsafe)'`
	// The command is never executed. Shell apostrophe escaping must preserve literal $().
	alt := strings.Replace(want, `'"'"'`, `'\''`, 1)
	if !strings.Contains(line, want) && !strings.Contains(line, alt) {
		t.Errorf("regeneration command lacks exact safely quoted role seats: %q", line)
	}
}
