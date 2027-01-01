package setup

import (
	"strings"
	"testing"
)

// Pi runs lanes only, on a local model it is told by name, whatever vendor the model's name suggests.
func TestPiIsALaneAgentOnANamedLocalModel(t *testing.T) {
	seats := DefaultSeats()
	seats.Coder = ParseSeat("pi:local/gpt-oss-20b")
	seats.Tester = ParseSeat("pi:local/some-model")
	if err := seats.Validate(); err != nil {
		t.Fatal(err)
	}
	seats.Tester = ParseSeat("pi")
	if err := seats.Validate(); err == nil || !strings.Contains(err.Error(), "needs a model") {
		t.Fatalf("a pi lane with no model: %v", err)
	}
	seats.Tester = ParseSeat("pi:some-model")
	if err := seats.Validate(); err == nil || !strings.Contains(err.Error(), "pi:<provider>/<model>") {
		t.Fatalf("a pi model without its provider: %v", err)
	}
	seats.Tester = ParseSeat("pi:local/some-model")
	seats.Validator = ParseSeat("pi:local/some-model")
	if err := seats.Validate(); err == nil {
		t.Fatal("pi was accepted as the Validator, which the Factory cannot launch")
	}
	if !contractAgents["pi"] {
		t.Fatal("setup does not check pi against agent_contract.sh")
	}
}
