package setup

import (
	"strings"
	"testing"
)

func TestIndependentRegenerationPreservesImplicitAndExplicitCoder(t *testing.T) {
	for _, chosen := range []bool{false, true} {
		name := "implicit"
		if chosen {
			name = "explicit"
		}
		t.Run(name, func(t *testing.T) {
			o := allComponents()
			o.Seats = Seats{
				Validator:    Seat{Agent: "claude", Model: "claude-fixture"},
				Orchestrator: Seat{Agent: "agy", Model: "gemini-fixture"},
				Coder:        Seat{Agent: "codex", Model: "gpt-fixture"},
				Tester:       Seat{Agent: "cursor-agent", Model: "composer-fixture"},
			}
			o.CoderChosen = chosen
			raw, err := renderFactorySkill(testEnv(t, o))
			must(t, err)
			skill := string(raw)
			line := skillLine(t, skill, "Regenerate this file with ")
			for _, expected := range []string{"--validator 'claude:claude-fixture'", "--orchestrator 'agy:gemini-fixture'", "--tester 'cursor-agent:composer-fixture'"} {
				if !strings.Contains(line, expected) {
					t.Errorf("lost exact required seat %q: %q", expected, line)
				}
			}
			if chosen {
				if !strings.Contains(line, "--coder 'codex:gpt-fixture'") {
					t.Errorf("lost explicit coder: %q", line)
				}
				if strings.Contains(skill, "export this instead, unless the human named the Coder.") {
					t.Error("explicit choice regained implicit swap")
				}
			} else {
				if strings.Contains(line, "--coder ") {
					t.Errorf("implicit choice became explicit: %q", line)
				}
				if !strings.Contains(skill, "export this instead, unless the human named the Coder.") ||
					!strings.Contains(skill, `export FACTORY_CODER_AGENT="claude" FACTORY_CODER_MODEL="claude-fixture"`) {
					t.Error("lost implicit coder-family swap guidance")
				}
			}
		})
	}
}
