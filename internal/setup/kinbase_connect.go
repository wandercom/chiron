package setup

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/BurntSushi/toml"
)

// Connecting to an operator-configured Company store. Secret values remain
// behind the existing Doppler access and interactive Google sign-in; this
// installer only consumes the nonsecret coordinates from CompanySettings.

// kinbaseDir is where kinbase reads its config, beside the secrets and the
// Google session it keeps there.
func kinbaseDir(o Options) string {
	if v := os.Getenv("XDG_CONFIG_HOME"); v != "" {
		return filepath.Join(v, "kinbase")
	}
	return filepath.Join(o.Home, ".config", "kinbase")
}

func personalRoot(o Options) string {
	if v := os.Getenv("XDG_STATE_HOME"); v != "" {
		return filepath.Join(v, "kinbase-personal")
	}
	return filepath.Join(o.Home, ".local", "state", "kinbase-personal")
}

// companySection renders the selected endpoint and public identity.
func companySection(o Options) string {
	dir := kinbaseDir(o)
	k := o.CompanySettings.Kinbase
	return fmt.Sprintf(`[company]
url = %q
allow_non_loopback = true
facts_token_file = %q
root_public_key_file = %q
cache_root = %q
oidc_issuer = "https://accounts.google.com"
oidc_client_id = %q
snapshot_timeout_seconds = 120
oidc_client_secret_file = %q`, k.URL, filepath.Join(dir, "facts.token"), filepath.Join(dir, "root-public.key"),
		filepath.Join(dir, "cache-production"), k.OIDCClientID, filepath.Join(dir, "oidc-client.secret"))
}

// kinbaseBin is the kinbase this machine runs: the kindex component's when that
// one is in use (kindexReady), else the devshell's.
func kinbaseBin(o Options) string {
	if kindexReady(o) {
		return o.LocalBin("kinbase")
	}
	return o.DevshellBin("kinbase")
}

// The Doppler steps only the person can do.
var partDopplerLogin = NextStep{Title: "Sign in to Doppler", Text: "It opens a browser.", Cmds: []string{"doppler login"}}

func partDopplerAsk(o Options) NextStep {
	k := o.CompanySettings.Kinbase
	return NextStep{
		Title: "Get access to the configured Doppler project/config if needed",
		Text:  "Ask your organization's Doppler administrator. Selected project/config: " + k.DopplerProject + "/" + k.DopplerConfig,
	}
}

// partConnect runs setup again for the component whose Kinbase this machine
// uses. It goes through install.sh because loading the devshell turns
// ~/.local/bin/factory-setup into the devshell's own command of that name,
// which takes no --components.
func partConnect(o Options) NextStep {
	component := ComponentDevshell
	if kindexReady(o) {
		component = ComponentKindex
	}
	cmd := `gh api -H "Accept: application/vnd.github.raw" repos/wandercom/chiron/contents/install.sh | bash -s -- --components ` + string(component)
	if o.CompanyConfigPath != "" {
		cmd += " --company-config '" + strings.ReplaceAll(o.CompanyConfigPath, "'", "'\"'\"'") + "'"
	}
	return NextStep{
		Title: "Connect",
		Text:  "A Google sign-in tab opens: choose the account authorized for the selected company store. It waits up to 5 minutes, then checks the connection with a fresh signed snapshot. Steps that already finished are skipped.",
		Cmds:  []string{cmd},
	}
}

func dopplerInstall() NextStep {
	step := NextStep{Title: "Install the Doppler CLI"}
	if runtime.GOOS == "darwin" {
		step.Cmds = []string{"brew install dopplerhq/cli/doppler"}
		return step
	}
	sudo := "sudo "
	if os.Geteuid() == 0 {
		sudo = ""
	}
	step.Cmds = []string{`curl -Ls --tlsv1.2 --proto "=https" --retry 3 https://cli.doppler.com/install.sh | ` + sudo + "sh"}
	return step
}

// connectNextStep is what to do for a machine that cannot connect yet.
func connectNextStep(o Options, why string, parts ...NextStep) NextStep {
	return NextStep{
		Title: "Connect Kinbase",
		Text:  "Kinbase is the company knowledge store; Claude Code and Codex read it through kindex. " + why,
		Parts: append(parts, partConnect(o)),
	}
}

type kinbaseConnectStep struct {
	// next is what Check found left to do when it skipped.
	next NextStep
}

func (*kinbaseConnectStep) ID() string    { return "kinbase.connect" }
func (*kinbaseConnectStep) Title() string { return "Connect to the selected Kinbase company store" }

// NextStep is what to do about a skipped Check.
func (s *kinbaseConnectStep) NextStep() NextStep { return s.next }

func (s *kinbaseConnectStep) skip(next NextStep) (Status, string, error) {
	s.next = next
	return StatusSkipped, "not connected yet: " + next.Text, nil
}

// dopplerBin is the Doppler CLI on PATH, or the devshell's.
func dopplerBin(env *Env) (string, bool) {
	if p, ok := env.Have("doppler"); ok {
		return p, true
	}
	return env.Have(env.Opts.DevshellBin("doppler"))
}

func dopplerSecret(ctx context.Context, env *Env, doppler, name string) (string, error) {
	return env.Output(ctx, doppler, "secrets", "get", name, "--plain", "--project", env.Opts.CompanySettings.Kinbase.DopplerProject, "--config", env.Opts.CompanySettings.Kinbase.DopplerConfig)
}

// companyBinding contains only profile coordinates, never credential values.
type companyBinding struct {
	URL              string `toml:"url"`
	ClientID         string `toml:"oidc_client_id"`
	Issuer           string `toml:"oidc_issuer"`
	RootKeyFile      string `toml:"root_public_key_file"`
	FactsTokenFile   string `toml:"facts_token_file"`
	ClientSecretFile string `toml:"oidc_client_secret_file"`
}

func readCompany(config string) (*companyBinding, error) {
	b, err := os.ReadFile(config)
	if os.IsNotExist(err) {
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	var c struct {
		Company *companyBinding `toml:"company"`
	}
	if _, err := toml.Decode(string(b), &c); err != nil {
		return nil, fmt.Errorf("company config TOML is invalid")
	}
	return c.Company, nil
}

// verifyCompanyBinding refuses implicit provider/identity migration. On a
// fresh profile the configured coordinates will be written by Apply; an
// existing profile must match before any provider call or credential write.
func verifyCompanyBinding(o Options) (bool, error) {
	k := o.CompanySettings.Kinbase
	if k == nil {
		return false, fmt.Errorf("no Kinbase company settings selected")
	}
	if err := k.validate(); err != nil {
		return false, err
	}
	dir := kinbaseDir(o)
	existing, err := readCompany(filepath.Join(dir, "config.toml"))
	if err != nil {
		return false, err
	}
	mismatch := fmt.Errorf("existing Kinbase profile does not match the selected company identity; coordinate profile migration with the administrator before connecting")
	if existing == nil {
		for _, filename := range []string{"oidc.json", "facts.token", "oidc-client.secret", "root-public.key", "cache-production"} {
			if Exists(filepath.Join(dir, filename)) {
				return false, mismatch
			}
		}
		return false, nil
	}
	if existing.URL != k.URL || existing.ClientID != k.OIDCClientID || existing.Issuer != "https://accounts.google.com" ||
		existing.RootKeyFile != filepath.Join(dir, "root-public.key") ||
		existing.FactsTokenFile != filepath.Join(dir, "facts.token") ||
		existing.ClientSecretFile != filepath.Join(dir, "oidc-client.secret") {
		return false, mismatch
	}
	// This file is the store's public verification key. No other existing
	// credential file is read to verify the nonsecret binding.
	key, err := os.ReadFile(existing.RootKeyFile)
	if err != nil || !strings.EqualFold(strings.TrimSpace(string(key)), k.RootPublicKey) {
		return false, mismatch
	}
	return true, nil
}

// connected reports whether the profile is set up and Kinbase answers from it,
// and what to say about it. A store that is out of reach right now leaves the
// connection as it is: signing in again would not bring it back.
func connected(ctx context.Context, env *Env) (bool, string) {
	bound, err := verifyCompanyBinding(env.Opts)
	if !bound || err != nil {
		return false, ""
	}
	dir := kinbaseDir(env.Opts)
	for _, f := range []string{"facts.token", "oidc-client.secret", "oidc.json"} {
		if !nonEmpty(filepath.Join(dir, f)) {
			return false, ""
		}
	}
	url := env.Opts.CompanySettings.Kinbase.URL
	// Asking makes Kinbase refresh its cache, and a dry run changes nothing.
	if env.DryRun {
		return true, "set up for " + url + "; a dry run does not ask Kinbase"
	}
	switch err := checkClock(ctx, env); {
	case err == nil:
		return true, "connected to " + url
	case errors.Is(err, errStoreUnreachable):
		return true, "set up for " + url + ", which did not answer just now"
	default:
		return false, ""
	}
}

func (s *kinbaseConnectStep) Check(ctx context.Context, env *Env) (Status, string, error) {
	o := env.Opts
	k := o.CompanySettings.Kinbase
	if k == nil {
		return s.skip(NextStep{Title: "Choose Kinbase company settings", Text: "No company connection selected. Obtain the administrator-approved nonsecret settings file and rerun with --company-config. No provider was contacted."})
	}
	if _, err := verifyCompanyBinding(o); err != nil {
		return s.skip(NextStep{Title: "Verify the selected Kinbase profile", Text: err.Error()})
	}
	if ok, detail := connected(ctx, env); ok {
		return StatusDone, detail, nil
	}
	if !env.Interactive {
		return s.skip(connectNextStep(o, "Signing in opens a browser tab, and this run has no terminal to open it from.",
			NextStep{Title: "Run the connect from a terminal on a machine with a browser"}))
	}
	doppler, ok := dopplerBin(env)
	if !ok {
		return s.skip(connectNextStep(o, "It reads two values from Doppler, and the Doppler CLI is not installed.",
			partDopplerAsk(o), dopplerInstall(), partDopplerLogin))
	}
	if _, err := env.Output(ctx, doppler, "me"); err != nil {
		return s.skip(connectNextStep(o, "It reads two values from Doppler, and Doppler is not signed in.",
			partDopplerAsk(o), partDopplerLogin))
	}
	for _, name := range []string{k.FactsTokenName, k.OIDCSecretName} {
		if v, err := dopplerSecret(ctx, env, doppler, name); err != nil || strings.TrimSpace(v) == "" {
			return s.skip(connectNextStep(o, "Doppler is signed in, but cannot read a required secret from the selected project/config.",
				partDopplerAsk(o)))
		}
	}
	return StatusMissing, "", nil
}

func (*kinbaseConnectStep) Apply(ctx context.Context, env *Env) error {
	o := env.Opts
	k := o.CompanySettings.Kinbase
	if _, err := verifyCompanyBinding(o); err != nil {
		return err
	}
	doppler, ok := dopplerBin(env)
	if !ok {
		return fmt.Errorf("the Doppler CLI is not installed")
	}
	secrets := map[string]string{"root-public.key": k.RootPublicKey}
	for file, name := range map[string]string{"facts.token": k.FactsTokenName, "oidc-client.secret": k.OIDCSecretName} {
		v, err := dopplerSecret(ctx, env, doppler, name)
		if err != nil || strings.TrimSpace(v) == "" {
			return fmt.Errorf("cannot read a required secret from the selected Doppler project/config (doppler login, or ask for access)")
		}
		secrets[file] = strings.TrimSpace(v)
	}
	dir := kinbaseDir(o)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	// kinbase refuses a secret another user can read.
	for file, value := range secrets {
		if err := env.WriteFile(filepath.Join(dir, file), []byte(value), 0o600); err != nil {
			return err
		}
	}
	if err := writeCompany(env); err != nil {
		return err
	}

	kinbase := kinbaseBin(o)
	// A Google session from an earlier sign-in is tried before a new one.
	if !nonEmpty(filepath.Join(dir, "oidc.json")) || !freshSnapshot(ctx, env, kinbase) {
		if err := env.Run(ctx, o.Home, kinbase, "auth", "login"); err != nil {
			return fmt.Errorf("Google sign-in did not complete; run it again, it keeps the config and only redoes the sign-in (%w)", err)
		}
		if !freshSnapshot(ctx, env, kinbase) {
			return fmt.Errorf("the store did not return a fresh signed snapshot; run it once more, and if it repeats, contact the company store administrator")
		}
	}
	return checkClock(ctx, env)
}

// writeCompany keeps a matching existing company section intact. The caller
// validated the binding before writing any key material; foreign profiles
// are never migrated by this installer.
func writeCompany(env *Env) error {
	o := env.Opts
	config := filepath.Join(kinbaseDir(o), "config.toml")
	current, err := readCompany(config)
	if err != nil {
		return err
	}
	if current != nil {
		return nil
	}
	cur, err := os.ReadFile(config)
	if os.IsNotExist(err) {
		body := fmt.Sprintf("schema_version = \"1\"\n\n[personal]\ndata_root = %q\n\n%s\n", personalRoot(o), companySection(o))
		return env.WriteFile(config, []byte(body), 0o600)
	} else if err != nil {
		return err
	}
	return env.WriteFile(config, []byte(strings.TrimRight(string(cur), "\n")+"\n\n"+companySection(o)+"\n"), 0o600)
}

// withoutTable is TOML text without the [name] table: its header line and
// everything up to the next table header.
func withoutTable(text, name string) string {
	var out []string
	in := false
	for _, line := range strings.SplitAfter(text, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, "[") {
			in = trimmed == "["+name+"]"
		}
		if !in {
			out = append(out, line)
		}
	}
	return strings.Join(out, "")
}

// freshSnapshot asks the store for a snapshot stamped with this moment: a
// cached answer is not proof.
func freshSnapshot(ctx context.Context, env *Env, kinbase string) bool {
	repo, err := scratchRepo(ctx, env)
	if err != nil {
		return false
	}
	defer os.RemoveAll(repo)
	asOf := time.Now().UTC().Format("2006-01-02T15:04:05") + ".000Z"
	var got struct {
		Company struct {
			RefreshedAt string `json:"refreshed_at"`
		} `json:"company"`
	}
	out, _ := kinbaseStatus(ctx, env, repo, kinbase, "--as-of", asOf)
	return json.Unmarshal([]byte(out), &got) == nil && got.Company.RefreshedAt == asOf
}

// checkClock asks Kinbase to answer as of its newest verified snapshot, the way
// kindex reads it. It returns nil when Kinbase could, and otherwise what went
// wrong. A Kinbase too old for "snapshot" refuses the --as-of value itself; its
// other refusals are passed on as it words them. Only Kinbase opens its private
// store.
func checkClock(ctx context.Context, env *Env) error {
	repo, err := scratchRepo(ctx, env)
	if err != nil {
		return fmt.Errorf("could not make a repository to ask kinbase from: %w", err)
	}
	defer os.RemoveAll(repo)
	kinbase := kinbaseBin(env.Opts)
	out, runErr := kinbaseStatus(ctx, env, repo, kinbase, "--as-of", "snapshot")
	var got struct {
		AsOf  string `json:"as_of"`
		Error struct {
			Code        string `json:"code"`
			Message     string `json:"message"`
			Remediation string `json:"remediation"`
		} `json:"error"`
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		if runErr != nil {
			err = runErr
		}
		return fmt.Errorf("%s did not answer, so its clock was not checked; run this step once more (%w)", kinbase, err)
	}
	// An answer from the cache carries as_of beside its error.
	switch {
	case got.Error.Code == "" && got.AsOf != "":
		return nil
	case got.Error.Code == "COMPANY_UNREACHABLE":
		return fmt.Errorf("%w: %s", errStoreUnreachable, got.Error.Message)
	case strings.HasPrefix(got.Error.Remediation, "Pass --as-of"):
		return fmt.Errorf("%s has no clock: it cannot answer as of its signed snapshot, so it is older than the one setup installs. To replace it, run: %s",
			kinbase, partConnect(env.Opts).Cmds[0])
	default:
		return fmt.Errorf("%s could not answer as of its signed snapshot: %s %s %s", kinbase, got.Error.Code, got.Error.Message, got.Error.Remediation)
	}
}

// errStoreUnreachable is checkClock's answer when Kinbase works but its store
// did not reply.
var errStoreUnreachable = errors.New("the store did not answer; run this step once more")

// scratchRepo is an empty repository: status refuses to run outside one.
func scratchRepo(ctx context.Context, env *Env) (string, error) {
	repo, err := os.MkdirTemp("", "kinbase-check-*")
	if err != nil {
		return "", err
	}
	if _, err := env.Output(ctx, "git", "-C", repo, "init", "-q"); err != nil {
		os.RemoveAll(repo)
		return "", err
	}
	return repo, nil
}

// kinbaseStatus is what `kinbase --json status` prints, and how it exited: it
// reports a refusal in the document as well.
func kinbaseStatus(ctx context.Context, env *Env, dir, kinbase string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Minute)
	defer cancel()
	var out bytes.Buffer
	c := exec.CommandContext(ctx, kinbase, append([]string{"--json", "status"}, args...)...)
	c.Dir = dir
	c.Env = env.childEnv()
	c.Stdout = &out
	err := env.run(ctx, c)
	if ctx.Err() != nil {
		err = ctx.Err()
	}
	return strings.TrimSpace(out.String()), err
}

func nonEmpty(path string) bool {
	st, err := os.Stat(path)
	return err == nil && st.Size() > 0
}
