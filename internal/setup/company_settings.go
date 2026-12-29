package setup

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// CompanySettings is operator-provided setup data, not a grant. It contains
// no credential values, and is never loaded from an implicit repository path.
type CompanySettings struct {
	SchemaVersion int                  `json:"schema_version"`
	Kinbase       *KinbaseSettings     `json:"kinbase,omitempty"`
	Policy        *AgentPolicySettings `json:"agent_policy,omitempty"`
}

type KinbaseSettings struct {
	URL            string `json:"url"`
	OIDCClientID   string `json:"oidc_client_id"`
	RootPublicKey  string `json:"root_public_key"`
	DopplerProject string `json:"doppler_project"`
	DopplerConfig  string `json:"doppler_config"`
	FactsTokenName string `json:"facts_token_name"`
	OIDCSecretName string `json:"oidc_client_secret_name"`
}

type AgentPolicySettings struct {
	OpenCodeFilename string `json:"opencode_filename"`
	PiFilename       string `json:"pi_filename"`
}

const maxCompanyConfigBytes = 64 * 1024

// LoadCompanySettings accepts only one bounded, versioned, typed object from
// the explicitly chosen local file. No credentials or raw file data are
// included in errors. No provider is contacted by loading/validating it.
func LoadCompanySettings(path string) (CompanySettings, error) {
	var s CompanySettings
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > maxCompanyConfigBytes {
		return s, fmt.Errorf("company settings must be a regular file at most %d bytes", maxCompanyConfigBytes)
	}
	f, err := os.Open(path)
	if err != nil {
		return s, fmt.Errorf("cannot open company settings: %w", err)
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > maxCompanyConfigBytes {
		return s, fmt.Errorf("company settings must be a regular file at most %d bytes", maxCompanyConfigBytes)
	}
	b, err := io.ReadAll(io.LimitReader(f, maxCompanyConfigBytes+1))
	if err != nil || len(b) > maxCompanyConfigBytes {
		return s, fmt.Errorf("cannot read bounded company settings")
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err := d.Decode(&s); err != nil {
		return CompanySettings{}, fmt.Errorf("invalid company settings JSON or unknown field")
	}
	if err := d.Decode(new(any)); err != io.EOF {
		return CompanySettings{}, fmt.Errorf("company settings must contain exactly one JSON object")
	}
	if err := s.Validate(); err != nil {
		return CompanySettings{}, err
	}
	return s, nil
}

var (
	settingIdentifier = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,253}$`)
	secretIdentifier  = regexp.MustCompile(`^[A-Z][A-Z0-9_]{0,127}$`)
	rootPublicKey     = regexp.MustCompile(`^[0-9a-fA-F]{64}$`)
	policyFilename    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.(js|ts)$`)
)

func (s CompanySettings) Validate() error {
	if s.SchemaVersion != 1 {
		return fmt.Errorf("company settings schema_version must be 1")
	}
	if s.Kinbase != nil {
		if err := s.Kinbase.validate(); err != nil {
			return err
		}
	}
	if s.Policy != nil {
		for _, v := range []struct{ name, field, ext string }{
			{"opencode_filename", s.Policy.OpenCodeFilename, ".js"},
			{"pi_filename", s.Policy.PiFilename, ".ts"},
		} {
			if !policyFilename.MatchString(v.field) || !strings.HasSuffix(v.field, v.ext) || filepath.Base(v.field) != v.field {
				return fmt.Errorf("agent_policy.%s must be a simple %s filename", v.name, v.ext)
			}
		}
	}
	return nil
}

func (k KinbaseSettings) validate() error {
	u, err := url.Parse(k.URL)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil ||
		u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || u.Opaque != "" ||
		!(u.Path == "" || u.Path == "/") || u.RawPath != "" || strings.TrimSpace(k.URL) != k.URL {
		return fmt.Errorf("kinbase.url must be an HTTPS origin without credentials, query, or fragment")
	}
	for _, v := range []struct{ name, val string }{
		{"oidc_client_id", k.OIDCClientID}, {"doppler_project", k.DopplerProject}, {"doppler_config", k.DopplerConfig},
	} {
		if !settingIdentifier.MatchString(v.val) {
			return fmt.Errorf("kinbase.%s must be a nonempty identifier", v.name)
		}
	}
	if !rootPublicKey.MatchString(k.RootPublicKey) {
		return fmt.Errorf("kinbase.root_public_key must be the 64-hex-character public key")
	}
	if !secretIdentifier.MatchString(k.FactsTokenName) || !secretIdentifier.MatchString(k.OIDCSecretName) {
		return fmt.Errorf("kinbase secret references must be nonempty uppercase names (not values)")
	}
	if k.FactsTokenName == k.OIDCSecretName {
		return fmt.Errorf("kinbase token and client-secret references must be distinct")
	}
	return nil
}

func (o Options) openCodePolicyFilename() string {
	if o.CompanySettings.Policy != nil {
		return o.CompanySettings.Policy.OpenCodeFilename
	}
	return "factory-policy.js"
}

func (o Options) piPolicyFilename() string {
	if o.CompanySettings.Policy != nil {
		return o.CompanySettings.Policy.PiFilename
	}
	return "factory-policy.ts"
}

// No implicit config migration: an existing installer-owned hook with another
// name remains installed. The owner must select that filename (or explicitly
// retire it) rather than creating two active hooks or overwriting other code.
func guardPolicyDestination(path string) error {
	if !policyFilename.MatchString(filepath.Base(path)) {
		return fmt.Errorf("invalid policy hook filename")
	}
	dir := filepath.Dir(path)
	entries, err := os.ReadDir(dir)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	const marker = "// Installed by factory-setup. Routes every tool call through signet-eval."
	for _, entry := range entries {
		if filepath.Ext(entry.Name()) != filepath.Ext(path) {
			continue
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		if !info.Mode().IsRegular() {
			if entry.Name() == filepath.Base(path) {
				return fmt.Errorf("policy hook destination is not a regular file")
			}
			continue
		}
		f, err := os.Open(filepath.Join(dir, entry.Name()))
		if err != nil {
			return err
		}
		prefix, err := io.ReadAll(io.LimitReader(f, int64(len(marker)+1)))
		f.Close()
		if err != nil {
			return err
		}
		managed := strings.HasPrefix(string(prefix), marker+"\n")
		if entry.Name() == filepath.Base(path) && !managed {
			return fmt.Errorf("policy hook destination already contains another file; refusing replacement")
		}
		if entry.Name() != filepath.Base(path) && managed {
			return fmt.Errorf("an installer-owned policy hook already exists at %s; select that filename in company settings before configuring this agent", entry.Name())
		}
	}
	return nil
}
