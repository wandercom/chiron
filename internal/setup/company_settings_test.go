package setup

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func fixtureCompanySettings() CompanySettings {
	return CompanySettings{
		SchemaVersion: 1,
		Kinbase: &KinbaseSettings{
			URL:            "https://kinbase.example.test",
			OIDCClientID:   "fixture-client.example.test",
			RootPublicKey:  strings.Repeat("a1", 32),
			DopplerProject: "fixture-project",
			DopplerConfig:  "fixture-config",
			FactsTokenName: "FIXTURE_FACTS_TOKEN",
			OIDCSecretName: "FIXTURE_CLIENT_SECRET",
		},
		Policy: &AgentPolicySettings{
			OpenCodeFilename: "example-policy.js",
			PiFilename:       "example-policy.ts",
		},
	}
}

func TestCompanySettingsExplicitLoadAndValidation(t *testing.T) {
	valid := fixtureCompanySettings()
	raw, err := json.Marshal(valid)
	must(t, err)
	p := filepath.Join(t.TempDir(), "settings.json")
	must(t, os.WriteFile(p, raw, 0o600))
	got, err := LoadCompanySettings(p)
	must(t, err)
	if *got.Kinbase != *valid.Kinbase || *got.Policy != *valid.Policy {
		t.Fatal("settings did not round-trip")
	}
	for name, change := range map[string]func(*CompanySettings){
		"version":          func(s *CompanySettings) { s.SchemaVersion = 2 },
		"URL credentials":  func(s *CompanySettings) { s.Kinbase.URL = "https://user:fixture@kinbase.example.test" },
		"URL query":        func(s *CompanySettings) { s.Kinbase.URL = "https://kinbase.example.test/?fixture=1" },
		"cleartext URL":    func(s *CompanySettings) { s.Kinbase.URL = "http://kinbase.example.test" },
		"public key":       func(s *CompanySettings) { s.Kinbase.RootPublicKey = "short" },
		"secret name":      func(s *CompanySettings) { s.Kinbase.FactsTokenName = "mixed case fixture" },
		"same key names":   func(s *CompanySettings) { s.Kinbase.FactsTokenName = s.Kinbase.OIDCSecretName },
		"Doppler project":  func(s *CompanySettings) { s.Kinbase.DopplerProject = "" },
		"policy traversal": func(s *CompanySettings) { s.Policy.OpenCodeFilename = "../other.js" },
		"policy extension": func(s *CompanySettings) { s.Policy.PiFilename = "example.js" },
	} {
		t.Run(name, func(t *testing.T) {
			bad := fixtureCompanySettings()
			change(&bad)
			out, err := json.Marshal(bad)
			must(t, err)
			must(t, os.WriteFile(p, out, 0o600))
			if _, err := LoadCompanySettings(p); err == nil {
				t.Fatal("accepted invalid settings")
			}
		})
	}
	for _, out := range [][]byte{[]byte(`{"schema_version":1,"credential_value":"fixture"}`), append(raw, raw...)} {
		must(t, os.WriteFile(p, out, 0o600))
		if _, err := LoadCompanySettings(p); err == nil {
			t.Fatal("accepted unknown field or second object")
		}
	}
}

func TestMissingKinbaseSettingsDoesNotReadSecretsOrContactProvider(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	w.env.Opts.CompanySettings = CompanySettings{}
	step := &kinbaseConnectStep{}
	st, detail, err := step.Check(context.Background(), w.env)
	must(t, err)
	if st != StatusSkipped || !strings.Contains(detail, "--company-config") {
		t.Fatal("missing settings must be explicit")
	}
	if step.Apply(context.Background(), w.env) == nil {
		t.Fatal("apply accepted missing settings")
	}
	if len(w.ran) != 0 || Exists(filepath.Join(kinbaseDir(w.env.Opts), "facts.token")) {
		t.Fatal("provider call or credential write without settings")
	}
}

func TestSelectedCompanySettingsReachSyntheticDoppler(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	step := &kinbaseConnectStep{}
	must(t, step.Apply(context.Background(), w.env))
	k := w.env.Opts.CompanySettings.Kinbase
	for _, name := range []string{k.FactsTokenName, k.OIDCSecretName} {
		want := []string{"secrets", "get", name, "--plain", "--project", k.DopplerProject, "--config", k.DopplerConfig}
		if !slices.ContainsFunc(w.ran, func(args []string) bool {
			return len(args) > 0 && filepath.Base(args[0]) == "doppler" && slices.Equal(args[1:], want)
		}) {
			t.Fatal("configured secret reference not selected")
		}
	}
}

func TestCompanyPolicyFilenamesSelectOnlyIntendedDestinations(t *testing.T) {
	for _, id := range []AgentID{AgentOpenCode, AgentPi, AgentPrime} {
		o := allComponents()
		o.Agents = []AgentID{id}
		o.CompanySettings = fixtureCompanySettings()
		env := testEnv(t, o)
		a, _ := agentByID(id)
		var target string
		if id == AgentOpenCode {
			_, _, target = opencodePaths(env.Opts)
		} else {
			root := piRoot(env.Opts)
			file := piMCPFile
			if id == AgentPrime {
				root, file = primeRoot(env.Opts), primeMCPFile
			}
			_, _, target = piLayout(env.Opts, root, file)
		}
		if !slices.Contains(ConfigFiles(env.Opts, id), target) || !strings.HasPrefix(filepath.Base(target), "example-policy.") {
			t.Fatal("selected path is not in reported config files")
		}
		must(t, a.configure(context.Background(), env, a))
		if !Exists(target) || !a.configured(env, a) {
			t.Fatal("configured filename not written or recognized")
		}
	}
}

func TestPolicyFilenameChangeDoesNotDuplicateOrOverwriteHook(t *testing.T) {
	dir := t.TempDir()
	existing := filepath.Join(dir, "existing-policy.js")
	must(t, os.WriteFile(existing, []byte(fmtPolicyFixture()), 0o644))
	if err := guardPolicyDestination(filepath.Join(dir, "new-policy.js")); err == nil {
		t.Fatal("accepted duplicate managed hook")
	}
	must(t, guardPolicyDestination(existing))
	custom := filepath.Join(dir, "custom.js")
	must(t, os.WriteFile(custom, []byte("// independently managed fixture\n"), 0o644))
	if err := guardPolicyDestination(custom); err == nil {
		t.Fatal("accepted replacement of unmanaged custom file")
	}
}

func fmtPolicyFixture() string {
	return "// Installed by factory-setup. Routes every tool call through signet-eval.\n"
}
