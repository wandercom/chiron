package setup

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/BurntSushi/toml"
)

// flat is a next step's words and commands, for asserting on.
func flat(n NextStep) string {
	out := n.Title + "\n" + n.Text + "\n" + strings.Join(n.Cmds, "\n")
	for _, p := range n.Parts {
		out += "\n" + flat(p)
	}
	return out
}

// kinbaseWorld is the machine around the connect step: Doppler as signed in
// and as permitted as the test says, a kinbase whose `auth login` leaves a
// Google session and whose status answers with a fresh snapshot once signed
// in. That snapshot gives kinbase the clock it answers from for
// `--as-of snapshot`; before it, status refuses as kinbase does.
type kinbaseWorld struct {
	t          *testing.T
	env        *Env
	doppler    bool // installed
	signedIn   bool // `doppler me` succeeds
	access     bool // the secrets read
	loginFails bool
	ran        [][]string
	noClock    bool // a kinbase too old to take its clock from the snapshot
	snapshot   bool
	refusal    string // what kinbase answers instead, asked for its clock
	silent     bool   // kinbase stops without answering when asked for its clock
}

func newKinbaseWorld(t *testing.T, w kinbaseWorld) *kinbaseWorld {
	// Linux runners can set XDG roots outside the temporary Options.Home.
	// Each simulated machine needs its own session files.
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(t.TempDir(), "config"))
	t.Setenv("XDG_STATE_HOME", filepath.Join(t.TempDir(), "state"))
	w.t = t
	oWithSettings := kindexOptions()
	oWithSettings.CompanySettings = fixtureCompanySettings()
	oWithSettings.CompanyConfigPath = "/fixture/config.json"
	w.env = testEnv(t, oWithSettings)
	w.env.Interactive = true
	o := w.env.Opts
	bin := t.TempDir()
	tools := []string{"git", "python3.13"}
	if w.doppler {
		tools = append(tools, "doppler")
	}
	for _, name := range tools {
		must(t, os.WriteFile(filepath.Join(bin, name), []byte("#!/bin/sh\n"), 0o755))
	}
	writeTree(t, filepath.Dir(o.LocalBin("kinbase")), map[string]string{"kinbase": "#!/bin/sh\n"})
	must(t, os.Chmod(o.LocalBin("kinbase"), 0o755))
	w.env.searchDirs = []string{}
	w.env.lookPath = func(name string) (string, error) {
		if slices.Contains(tools, name) {
			return filepath.Join(bin, name), nil
		}
		return "", exec.ErrNotFound
	}
	w.env.run = w.run
	return &w
}

func (w *kinbaseWorld) run(_ context.Context, c *exec.Cmd) error {
	w.ran = append(w.ran, c.Args)
	args := c.Args[1:]
	dir := kinbaseDir(w.env.Opts)
	switch filepath.Base(c.Path) {
	case "doppler":
		switch {
		case args[0] == "me" && !w.signedIn, args[0] == "secrets" && !w.access:
			return errors.New("exit status 1")
		case args[0] == "secrets":
			fmt.Fprintf(c.Stdout, "value-of-%s\n", args[2])
		}
	case "kinbase":
		switch {
		case slices.Equal(args, []string{"auth", "login"}):
			if w.loginFails {
				return errors.New("exit status 1")
			}
			must(w.t, os.WriteFile(filepath.Join(dir, "oidc.json"), []byte(`{"session":1}`), 0o600))
		case slices.Contains(args, "snapshot") && w.silent:
			return errors.New("signal: killed")
		case slices.Contains(args, "snapshot") && w.refusal != "":
			fmt.Fprint(c.Stdout, w.refusal)
			return errors.New("exit status 5")
		case slices.Contains(args, "snapshot") && w.noClock:
			fmt.Fprint(c.Stdout, `{"error": {"code": "CONFIG_INVARIANT", "message": "premature end of input", "remediation": "Pass --as-of as RFC 3339 UTC with millisecond precision."}}`)
			return errors.New("exit status 5")
		case slices.Contains(args, "snapshot") && w.snapshot:
			fmt.Fprint(c.Stdout, `{"as_of": "2026-01-02T03:04:05.000Z"}`)
		case !slices.Contains(args, "snapshot") && slices.Contains(args, "--as-of") && nonEmpty(filepath.Join(dir, "oidc.json")):
			w.snapshot = true
			fmt.Fprintf(c.Stdout, `{"as_of": %[1]q, "company": {"refreshed_at": %[1]q}}`, args[len(args)-1])
		case slices.Contains(args, "status"):
			fmt.Fprint(c.Stdout, `{"error": {"code": "CONFIG_INVARIANT"}}`)
			return errors.New("exit status 5")
		}
	case "python3.13":
		if strings.Contains(strings.Join(args, " "), "version_info") {
			fmt.Fprintln(c.Stdout, "3 13")
		}
	}
	return nil
}

func (w *kinbaseWorld) ranLogin() int {
	n := 0
	for _, a := range w.ran {
		if filepath.Base(a[0]) == "kinbase" && slices.Equal(a[1:], []string{"auth", "login"}) {
			n++
		}
	}
	return n
}

func TestConnectingWaitsForWhatOnlyThePersonCanDo(t *testing.T) {
	rerun := "contents/install.sh | bash -s -- --components kindex --company-config '/fixture/config.json'"
	for _, c := range []struct {
		name  string
		world kinbaseWorld
		tty   bool
		want  []string
		not   []string
	}{
		{"no terminal", kinbaseWorld{doppler: true, signedIn: true, access: true}, false, []string{"browser", rerun}, nil},
		{"no Doppler", kinbaseWorld{}, true, []string{"Install the Doppler CLI", "doppler login", "organization's Doppler administrator", rerun}, nil},
		{"Doppler signed out", kinbaseWorld{doppler: true}, true, []string{"doppler login", "organization's Doppler administrator", rerun}, []string{"Install the Doppler CLI"}},
		{"no access", kinbaseWorld{doppler: true, signedIn: true}, true, []string{"organization's Doppler administrator", "fixture-project/fixture-config", rerun}, []string{"doppler login", "Install the Doppler CLI"}},
	} {
		w := newKinbaseWorld(t, c.world)
		w.env.Interactive = c.tty
		s := &kinbaseConnectStep{}
		st, _, _ := s.Check(context.Background(), w.env)
		got := flat(s.NextStep())
		if st != StatusSkipped {
			t.Errorf("%s: expected skipped, got %v", c.name, st)
		}
		for _, want := range c.want {
			if !strings.Contains(got, want) {
				t.Errorf("%s: lacks %q:\n%s", c.name, want, got)
			}
		}
		for _, not := range c.not {
			if strings.Contains(got, not) {
				t.Errorf("%s: should not say %q:\n%s", c.name, not, got)
			}
		}
		if w.ranLogin() != 0 {
			t.Errorf("%s: signed in while checking", c.name)
		}
	}
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	if st, detail, _ := (&kinbaseConnectStep{}).Check(context.Background(), w.env); st != StatusMissing {
		t.Fatalf("with everything in place: %v %q", st, detail)
	}
}

func TestConnectingWritesTheProductionProfileSignsInAndProvesIt(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	o := w.env.Opts
	must(t, (&kinbaseConnectStep{}).Apply(context.Background(), w.env))
	dir := kinbaseDir(o)
	for file, want := range map[string]string{
		"facts.token":        "value-of-" + o.CompanySettings.Kinbase.FactsTokenName,
		"oidc-client.secret": "value-of-" + o.CompanySettings.Kinbase.OIDCSecretName,
		"root-public.key":    o.CompanySettings.Kinbase.RootPublicKey,
	} {
		b, err := os.ReadFile(filepath.Join(dir, file))
		must(t, err)
		if string(b) != want {
			t.Errorf("%s = %q, want %q", file, b, want)
		}
		// kinbase refuses key material readable by group or other.
		if st, _ := os.Stat(filepath.Join(dir, file)); st.Mode().Perm()&0o077 != 0 {
			t.Errorf("%s is mode %v", file, st.Mode().Perm())
		}
	}
	var cfg struct {
		Personal struct {
			DataRoot string `toml:"data_root"`
		} `toml:"personal"`
		Company map[string]any `toml:"company"`
	}
	_, err := toml.DecodeFile(filepath.Join(dir, "config.toml"), &cfg)
	must(t, err)
	if cfg.Personal.DataRoot != personalRoot(o) || cfg.Company["url"] != o.CompanySettings.Kinbase.URL || cfg.Company["oidc_client_id"] != o.CompanySettings.Kinbase.OIDCClientID ||
		cfg.Company["oidc_client_secret_file"] != filepath.Join(dir, "oidc-client.secret") || cfg.Company["snapshot_timeout_seconds"] != int64(120) {
		t.Fatalf("config.toml: %+v", cfg)
	}
	if w.ranLogin() != 1 {
		t.Fatalf("signed in %d times", w.ranLogin())
	}
	if st, detail, _ := (&kinbaseConnectStep{}).Check(context.Background(), w.env); st != StatusDone {
		t.Fatalf("expected connected, got %v %q", st, detail)
	}
}

// Arbitrary operator-selected endpoints must not recycle an existing
// session, even if the old installer supported migrating a staging profile.
func TestAForeignCompanyIsPreservedWithoutProviderCalls(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	dir := kinbaseDir(w.env.Opts)
	old := "schema_version = \"1\"\n\n[personal]\ndata_root = \"/mine\"\n\n[company]\nurl = \"http://127.0.0.1:8500\"\nfacts_token_file = \"/old/facts.token\"\n"
	writeTree(t, dir, map[string]string{"config.toml": old, "oidc.json": "old-session-fixture"})
	step := &kinbaseConnectStep{}
	st, _, err := step.Check(context.Background(), w.env)
	must(t, err)
	if st != StatusSkipped || step.Apply(context.Background(), w.env) == nil {
		t.Fatal("foreign profile was not refused")
	}
	if len(w.ran) != 0 {
		t.Fatalf("provider calls before binding verification: %d", len(w.ran))
	}
	b, err := os.ReadFile(filepath.Join(dir, "config.toml"))
	must(t, err)
	if string(b) != old {
		t.Fatal("foreign profile changed")
	}
	if got, _ := os.ReadFile(filepath.Join(dir, "oidc.json")); string(got) != "old-session-fixture" {
		t.Fatal("session changed")
	}
}

// A Google session from an earlier sign-in (the devshell's wan-kinbase-setup,
// say) that still works is used, not replaced by a new tab.
func TestAnEarlierSignInIsUsed(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	writeTree(t, kinbaseDir(w.env.Opts), map[string]string{"oidc.json": `{"session":0}`, "config.toml": companySection(w.env.Opts), "root-public.key": w.env.Opts.CompanySettings.Kinbase.RootPublicKey})
	must(t, (&kinbaseConnectStep{}).Apply(context.Background(), w.env))
	if w.ranLogin() != 0 {
		t.Fatalf("signed in again over a working session")
	}
}

// Kinbase's private store is Kinbase's: this step learns whether there is a
// clock by asking, and never opens the store to write one. A kinbase that has
// none stops the step rather than being given one.
func TestAMissingClockIsReportedNotWritten(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true, noClock: true})
	err := (&kinbaseConnectStep{}).Apply(context.Background(), w.env)
	if err == nil || !strings.Contains(err.Error(), "has no clock") || !strings.Contains(err.Error(), "install.sh | bash -s -- --components kindex") {
		t.Fatalf("expected the missing clock to be reported, got %v", err)
	}
	if st, _, _ := (&kinbaseConnectStep{}).Check(context.Background(), w.env); st == StatusDone {
		t.Fatal("a kinbase without a clock reads as connected")
	}
	for _, a := range w.ran {
		if strings.Contains(strings.Join(a, " "), "kinbase-personal") || strings.HasPrefix(filepath.Base(a[0]), "python") {
			t.Fatalf("reached past kinbase's commands: %q", a)
		}
	}
}

// A kinbase that never answered is not one without a clock: replacing it would
// not help.
func TestAKinbaseThatDoesNotAnswerIsNotCalledTooOld(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true, silent: true})
	err := (&kinbaseConnectStep{}).Apply(context.Background(), w.env)
	if err == nil || !strings.Contains(err.Error(), "did not answer") || strings.Contains(err.Error(), "older than") {
		t.Fatalf("got %v", err)
	}
}

// Kinbase uses one code for a version too old to ask and for a bad token file.
// Only the first is cured by a newer Kinbase.
func TestAnotherRefusalIsNotCalledAnOldKinbase(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true,
		refusal: `{"error": {"code": "CONFIG_INVARIANT", "message": "facts token file does not hold a bare bearer token", "remediation": "Write the token alone."}}`})
	err := (&kinbaseConnectStep{}).Apply(context.Background(), w.env)
	if err == nil || !strings.Contains(err.Error(), "bare bearer token") || strings.Contains(err.Error(), "older than") {
		t.Fatalf("got %v", err)
	}
}

// Kinbase answers from its cache while the store is out of reach, with as_of
// beside the error. That is neither connected nor a reason to sign in again.
func TestAnUnreachableStoreIsNotCalledConnected(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	must(t, (&kinbaseConnectStep{}).Apply(context.Background(), w.env))
	w.refusal = `{"as_of": "2026-01-02T03:04:05.000Z", "error": {"code": "COMPANY_UNREACHABLE", "message": "no answer"}}`
	st, detail, _ := (&kinbaseConnectStep{}).Check(context.Background(), w.env)
	if st != StatusDone || !strings.Contains(detail, "did not answer") || strings.Contains(detail, "connected") {
		t.Fatalf("got %v %q", st, detail)
	}
}

// Asking Kinbase refreshes its cache, which a dry run must not do.
func TestADryRunDoesNotAskKinbase(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true})
	must(t, (&kinbaseConnectStep{}).Apply(context.Background(), w.env))
	w.env.DryRun, w.ran = true, nil
	if st, detail, _ := (&kinbaseConnectStep{}).Check(context.Background(), w.env); st != StatusDone {
		t.Fatalf("got %v %q", st, detail)
	}
	if len(w.ran) != 0 {
		t.Fatalf("a dry run ran %q", w.ran)
	}
}

// Kindex and Kinbase from an earlier install without Nix give way to a devshell
// at the current pins, for setup and for the agents alike. A default run does
// not update them, and that Kinbase cannot do what connecting needs.
func TestAnOlderKindexInstallGivesWayToTheCurrentDevshell(t *testing.T) {
	o := allComponents()
	o.Home = t.TempDir()
	o.CodeDir = filepath.Join(o.Home, "Code")
	install := func(kindexRev, kinbaseRev string) {
		writeTree(t, filepath.Dir(o.LocalBin("kin")), map[string]string{
			"kin-mcp": "#!/bin/sh\n" + kindexMarker + " (kindex " + shortRef(kindexRev) + ")\n",
			"kinbase": "#!/bin/sh\n" + kinbaseMarker + " (kinbase " + shortRef(kinbaseRev) + ")\n",
		})
	}
	check := func(name, kinbase, kindex string) {
		t.Helper()
		if got := kinbaseBin(o); got != kinbase {
			t.Errorf("%s: setup runs %s, want %s", name, got, kinbase)
		}
		if got := kindexCommand(o); got != kindex {
			t.Errorf("%s: agents run %s, want %s", name, got, kindex)
		}
	}
	old := strings.Repeat("a", 40)
	install(old, old)
	check("beside an older devshell", o.LocalBin("kinbase"), o.LocalBin("kin-mcp"))
	writeTree(t, o.DevshellDir(), map[string]string{"flake.nix": "github:wandercom/kinbase/" + PinnedKinbaseRev})
	check("beside the current devshell", o.DevshellBin("kinbase"), o.DevshellBin("kin-mcp"))
	if cmd := partConnect(o).Cmds[0]; !strings.Contains(cmd, "--components devshell") {
		t.Errorf("reconnecting would install the pair this machine does not use: %s", cmd)
	}
	install(PinnedKindexRev, PinnedKinbaseRev)
	check("at the same pins", o.LocalBin("kinbase"), o.LocalBin("kin-mcp"))
}

func TestASignInThatDidNotCompleteIsNotConnected(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{doppler: true, signedIn: true, access: true, loginFails: true})
	err := (&kinbaseConnectStep{}).Apply(context.Background(), w.env)
	if err == nil || !strings.Contains(err.Error(), "Google sign-in did not complete") {
		t.Fatalf("expected the sign-in to fail, got %v", err)
	}
	// Even with an earlier snapshot, no Google session is no connection.
	w.snapshot = true
	if st, _, _ := (&kinbaseConnectStep{}).Check(context.Background(), w.env); st == StatusDone {
		t.Fatal("a profile without a sign-in reads as connected")
	}
}

func TestWithoutTableKeepsTheRest(t *testing.T) {
	in := "a = 1\n[personal]\nx = 1\n[company]\nurl = \"u\"\n\n[hosts]\ny = 2\n"
	if got := withoutTable(in, "company"); got != "a = 1\n[personal]\nx = 1\n[hosts]\ny = 2\n" {
		t.Fatalf("got %q", got)
	}
}

// The runner hands the summary what to do about a skipped step.
func TestASkippedConnectCarriesItsNextStep(t *testing.T) {
	w := newKinbaseWorld(t, kinbaseWorld{})
	outcomes, err := (&Runner{Env: w.env}).Run(context.Background(), &Plan{Options: w.env.Opts, Steps: []Step{&kinbaseConnectStep{}}})
	if err != nil || len(outcomes) != 1 || outcomes[0].Next == nil || outcomes[0].Next.Title != "Connect Kinbase" {
		t.Fatalf("no next step on the skipped connect: %v %+v", err, outcomes)
	}
}

type fixedStep struct {
	id     string
	status Status
	ran    *[]string
}

func (s fixedStep) ID() string    { return s.id }
func (s fixedStep) Title() string { return s.id }
func (s fixedStep) Check(context.Context, *Env) (Status, string, error) {
	*s.ran = append(*s.ran, s.id)
	return s.status, "", nil
}
func (s fixedStep) Apply(context.Context, *Env) error { return nil }

func TestASkippedStepDoesNotStopTheRun(t *testing.T) {
	env := testEnv(t, kindexOptions())
	var ran []string
	p := &Plan{Options: env.Opts, Steps: []Step{
		fixedStep{"first", StatusSkipped, &ran}, fixedStep{"second", StatusDone, &ran},
	}}
	outcomes, err := (&Runner{Env: env}).Run(context.Background(), p)
	if err != nil || len(outcomes) != 2 || !slices.Equal(ran, []string{"first", "second"}) {
		t.Fatalf("run stopped at the skipped step: err %v, ran %v", err, ran)
	}
}
