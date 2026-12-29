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

An `agent_policy` section, which named the files of the signet-eval guard that
setup used to install, is still read and has no effect. Setup no longer
installs a tool-call guard. It leaves one that an earlier release installed as
it is, so a machine keeps its protection until its owner moves it to another
guard, such as nessus.

Inspect the intended paths with:

```bash
factory-setup --company-config /absolute/path/settings.json --components agents --agents claude-code,codex --print-paths
```

Then use the normal installer with the same explicit profile. The profile is
not persisted as a new credential store and is not automatically substituted
for another company. Existing deployment/account settings belong in the
company-owned settings file, not this generic installer.
