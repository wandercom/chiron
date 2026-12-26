# Report pinned TypeScript dependency evidence

Run the standalone architecture scan from a trusted Factory installation. Use
exact base and head Git commit IDs and a policy file outside the repository.
Obtain the policy SHA-256 independently of a proposed change. A pin binds bytes;
it does not establish who approved the policy. The scanner reads Git objects
without checking out or running target code.

```sh
factory arch-scan --repo "$STORE" --base "$BASE" --head "$HEAD" \
  --policy "$EXTERNAL_POLICY" --policy-sha256 "$POLICY_SHA256"
```

The policy schema `factory-arch-policy/1` is unchanged. Its
`forbidden-dependency` rules compare declared source selectors with declared
target paths or literal package specifiers. The report includes source-located
findings and the base/head differential. Use the same policy for both revisions.
To inspect policy-only changes, provide `--base-policy` and
`--base-policy-sha256` as well, with identical base and head commit IDs.

## Optional functional-core/effect coverage

Standalone `arch-scan` accepts an opt-in `factory-arch-policy/2` document.
Use the repository's own reviewed boundary declarations, not the paths below
unless they actually describe its design.

```json
{
  "schema": "factory-arch-policy/2",
  "revision": "r1",
  "rules": [
    {
      "id": "domain-effect-boundary",
      "kind": "forbidden-dependency",
      "from": ["src/domain/"],
      "to": ["src/effects/"],
      "to_packages": ["fixture-storage"]
    }
  ],
  "functional_core": {
    "rule_id": "domain-effect-boundary",
    "shell": ["src/shell/"]
  }
}
```

The referenced existing rule declares the core in `from` and effect
dependencies in `to` and `to_packages`; `shell` separately declares non-core
source paths. Selectors ending in a slash select a directory prefix, otherwise
an exact path. The declaration does not add a second dependency finding. A
literal core import matching the referenced rule follows the existing finding
and differential machinery, including source commit, tree, blob and span.

Only v2 adds `functional_core` to each base/head snapshot. It records the
existing rule ID, exact policy pin and revision, file classifications, observed
core/ambiguous-source edges and class counts. Interpret the report as follows:

- `static-only`: the supported lexical observations were classified; this
  is not proof of behavioral purity, successful execution or absence of defects.
- `partial`: one or more files or edges lack coverage. Undeclared source
  paths, core/non-core overlap, shell/effect overlap, unsupported syntax and
  unreadable or oversized files remain visible rather than silently clean.
- `not-core`: a file is declared shell or effect, not a core observation.
  The ordinary dependency scanner still runs its configured rules.

Core edge statuses include `effect_dependency`, `declared_core`,
`undeclared_target`, `unresolved` and `ambiguous_source`.
A dynamic specifier, unresolved relative import or undeclared target remains
unknown for this boundary. A literal package match is a policy observation,
not proof of runtime module resolution. Path aliases, repository configuration,
transitive calls, effect execution and injected collaborators are not evaluated.
The TypeScript suffix set is the existing scanner's; the count of other
inventory entries is outside this coverage, not successful analysis.

A v1 policy emits its original snapshot shape. A v2 report is advisory evidence
only; it does not authorize a refactor, claim actual runtime purity, prove
performance or establish deployment safety. There is no model scoring,
training or learned classification in this increment.
