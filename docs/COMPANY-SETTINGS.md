# Factory setup company settings

The Go provisioning installer accepts `--company-config /absolute/path/settings.json`.
The file is deliberately selected by the operator, not discovered in a task's
repository or downloaded by the installer. Obtain it from the company
administrator and verify the endpoint, public signing key, Google desktop
client ID and Doppler project/config before selecting it.

The schema is version 1. All values in this example are **synthetic**; a real
profile must replace them with administrator-approved nonsecret coordinates.

```json
{
  "schema_version": 1,
  "kinbase": {
    "url": "https://kinbase.example.test",
    "oidc_client_id": "example-client.example.test",
    "root_public_key": "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1",
    "doppler_project": "example-project",
    "doppler_config": "example-config",
    "facts_token_name": "EXAMPLE_FACTS_TOKEN",
    "oidc_client_secret_name": "EXAMPLE_CLIENT_SECRET"
  },
  "agent_policy": {
    "opencode_filename": "example-policy.js",
    "pi_filename": "example-policy.ts"
  }
}
```

The optional `kinbase` section chooses the company connection only. The public
root key is not a private signing key. Secret **values** do not belong in this
file: the two names identify values obtained through the user's existing
Doppler permissions. Normal interactive Google authentication and signed
snapshot/proof-clock checks remain in place. No new access is granted by
loading a profile.

Without `kinbase` settings the connection step is explicitly skipped before
a provider call. The binaries and other selected components can still be
prepared. Existing matching company profiles are preserved and can reuse
the existing sign-in. An existing profile whose URL or public identity
differs, or an orphaned session with no bound company config, is held before
reading or writing provider secrets. Ask the administrator to migrate that
profile deliberately; this installer no longer implicitly replaces staging
or another company connection.

The optional `agent_policy` section selects the OpenCode plugin filename and
the pi/prime-agent extension filename, not their directories or the policy
rules. They must be simple `.js` and `.ts` basenames respectively; no traversal
or absolute paths. Without settings their default names are
`factory-policy.js` and `factory-policy.ts`. To upgrade an existing install,
supply its existing installer-managed filenames in this section. The
installer will not create a second managed hook under a different name, nor
replace an unmanaged file. The signet rule definitions, evaluation order,
adapter and signet permissions themselves are unchanged by this setting.

Inspect the intended paths with:

```bash
factory-setup --company-config /absolute/path/settings.json --components agents --agents opencode,pi,prime-agent --print-paths
```

Then use the normal installer with the same explicit profile. The profile is
not persisted as a new credential store and is not automatically substituted
for another company. Existing deployment/account settings belong in the
company-owned settings file, not this generic installer.
