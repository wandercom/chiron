# Plan one Python boolean return

Run from a trusted Factory installation or the Factory checkout. Use the exact
`digest` of one `simplify-boolean-return` candidate from `advisory-scan`. Obtain
the expected merge base, repository identity, canonical store, full local ref
and owner-policy byte pin independently of the proposed change.

```sh
factory refactor-candidate --repo "$STORE" --repo-id "$REPOSITORY" --ref "$REF" \
  --base "$BASE" --head "$HEAD" --expect-merge-base "$MERGE_BASE" \
  --path src --expect-patch "$PATCH_ID" \
  --owner-policy "$POLICY" --owner-policy-sha256 "$POLICY_SHA256"
```

Repeat only `--path` for literal files or directories. Each selector must
match at least one file in either snapshot. A directory may contain regular
`README`, Markdown or reStructuredText leaves: they are inventoried and pinned,
but not scanned or edited by the advisory source lens. Selecting only prose
does not admit a source candidate. Use lowercase full Git commit
IDs. The store must be a local bare repository or ordinary repository root.
Linked worktrees, shallow history, grafts and ambiguous merge bases refuse.
A ref starts with `refs/heads/`, `refs/remotes/` or `refs/pull/`. The Factory
never fetches. Only use a ref whose current local value is authoritative for
this operation. A local read cannot establish the current value on a remote.

The default `plan` reads raw objects and compiles Python for syntax checking.
It never runs target code or writes target files. It reports one predicted
delta. The plan binds the canonical store and directory identities by digest,
both revisions and trees, literal scope, policy, toolchain, complete file
inventories, scanner evidence and exact byte substitution. Moving the store
or changing the head commit, even to the same tree, requires a new plan.

## Inputs and evidence

File pins are SHA-256 over exact bytes, with an optional `sha256:` prefix.
Object digests use `factory_core.manifest.digest_obj` (sorted, compact JSON
and the prefix). Recompute `plan_digest` over `plan` and `plan.evidence_digest`
over `evidence`. All external inputs must be regular, single-link files
outside the target. Files are capped at 128 KiB each. Duplicate keys and
extra fields refuse.

The `factory-owner-refactor/1` policy has these fields.

| Field | Meaning |
| --- | --- |
| `schema`, `revision`, `repo`, `effective_merge_base` | Exact schema, policy revision, repository ID and pinned common ancestor. |
| `owners` | Rows with `prefix` and `owner`. A trailing slash selects a directory, otherwise the path is exact. The longest match wins. Duplicate prefixes refuse. A missing match, `null` or `"unknown"` provides no authority. |
| `refactors` | At most one row per owner, with `owner`, `kind`, `paths`, `max_changed_lines`. Only `simplify-boolean-return` qualifies. Four removed lines plus one inserted line cost five. |
| `architecture` | The existing `factory-arch-policy/1` object. Its projection pin hashes the embedded object's canonical JSON, independent of outer file formatting. |
| `reachability` | Optional object with `disposition` set to `report-only`, literal `paths`, exact `entrypoints`, `resolver` and `public_external_entrypoints`. |

Owner, revision and rule IDs start with an ASCII alphanumeric and may also
contain underscores, periods and hyphens. The limit is 128 characters. The
policy permits up to 64 domains, 64 refactor rows and 64 architecture rules.

`evidence.owner_drift` compares the actual common ancestor and head under one
projection. New and worsened violations identify both owners, each source
specifier and the resolved target module. A whole-module span makes no
symbol-level claim. Offsets are zero-based bytes with exclusive ends.
Unchanged violations remain in the architecture summary. Rule applicability
is determined by the rule source domains across both whole trees, not by
the advisory selectors. Incomplete owner evidence and new or worsened
findings prevent a plan. Rule sources must pass the same literal import
check used for reachability, even when a loader alias yields no ordinary
scanner finding.

`evidence.reachability` is a separate report. The supported closure requires
`literal-relative-accepted-arch-lexer` and a certified absence of unresolved
external consumers (`none` or `none-in-this-synthetic-fixture`). It uses every
observed edge before filtering by policy. Follow a reachable node's witness
edge back to its source until reaching the named entrypoint. A negative
classification means only `unreachable-within-certified-scope`. There is no
removal operation. Missing declarations, unaccounted imports, dynamic loading,
unvalidated package or alias resolution, generated entrypoints outside the
root set, incomplete coverage and excessive evidence yield `unknown`.
The supported subset is deliberately small. It excludes non-ASCII modules,
uncertain JSX, templates, triple-slash directives and project resolver config.
No TypeScript compiler or project configuration executes.

Whole-tree limits are 4,096 regular files, 16 MiB charged per occupied path
and 2 MiB of TypeScript per snapshot. Links, submodules, LFS pointers and
case collisions refuse. Advisory limits still apply. More than 256 observed
edges or forbidden occurrences per snapshot exceeds this slice. The graph
receipt has a separate 160 KiB budget. Output is bounded to 1 MiB.

## Explicit scratch verification

Repeat the plan command with the same pins and add all of these arguments.

```sh
--verify-in-scratch --expect-plan "$PLAN_DIGEST" \
--recipe "$RECIPE" --recipe-sha256 "$RECIPE_SHA256" --behavior-tests "$TESTS"
```

The trusted launcher must already have **independent authorization to execute
both exact snapshots and this recipe**. It supplies
`FACTORY_REFACTOR_EXECUTION_SHA256` only in the Factory parent. This is the
canonical object digest of a separate `factory-refactor-execution/1` grant.
The grant contains exactly `schema`, `repo`, `ref`, `binding`, `head`, `tree`,
`after_tree`, `plan_digest` and `recipe_sha256`. The first tree is the
original head tree. The second is the predicted result in `plan.delta`.
Use prefixed SHA-256 values. Verify the store identity, content, roles,
recipe, test bytes and suitability of the exact diff for disclosure outside
the target before admitting those pins. Keep the launcher environment beyond
the control of PRs, workspaces and argument producers. A digest alone cannot
establish who chose it. Never derive permission automatically from CLI output.
No command option sets this grant. An absent or different grant produces
`execution-not-authorized` before scratch work.

The external recipe admits exactly two vectors. The host substitutes the
pinned interpreter and private paths. The test owner is distinct from the
refactor owner. The execution grant binds the recipe bytes, including the
independent test pin. The following shows the wire format with placeholders.

```json
{
  "schema": "factory-refactor-recipe/1",
  "owner": "<refactor owner>",
  "test_owner": "<independent owner>",
  "tests_sha256": "<independently selected test file digest>",
  "build": ["python", "-I", "-B", "-S", "-X", "pycache_prefix={cache}", "-m", "py_compile", "{source}"],
  "behavior": ["python", "-I", "-B", "-S", "{tests}", "{source}", "{challenge}"]
}
```

The independent program receives the exact source filename and a fresh
challenge as its two arguments. It owns loading that source and exercising
the selected function. Its only stdout on success must be one JSON object
with exactly these fields. Failure must exit nonzero. The program and its
assertions require independent review. No tests ship with this command.

| Field | Required observation |
| --- | --- |
| `schema`, `status` | `factory-refactor-behavior/1` and `passed` |
| `challenge`, `source_sha256` | This invocation's challenge and prefixed digest of the source it exercised |
| `truthy`, `falsy` | Each has `calls` and `truth_conversions` equal to integer 1, and `result` equal to the corresponding JSON boolean |
| `exception` | `calls` equal to integer 1 and `propagated` equal to boolean true |

The current backend requires qualified macOS Seatbelt. Factory runs its
local denial probes before staging target files. The supervised Python
processes receive a closed environment and no network. Only the compile
stage can write its private bytecode cache. Each stage permits one process,
15 seconds wall time, 10 seconds idle and 64 KiB combined output. Empty,
skipped, ambiguous or failed evidence cannot pass. There is no fallback
to an unrestricted process.

The verifier reads the bound ref before scratch work, immediately before
the single edit and at completion. It measures the whole disposable tree
before and after the edit, compares every byte and mode and runs both
scanners on the measured result. A `tree:<id>` label identifies uncommitted
scratch bytes. The host checks a write-once CI receipt before disposal.
Retain stdout privately if needed. `verification.evidence_pin` addresses
`verification.evidence`, whose `candidate` is the plan digest.

A `verified-patch` contains the regenerated diff and reports only the named
checks on these exact inputs. It confers no approval, merge or publication.
A refusal exits 2, emits a short diagnostic on stderr and returns JSON with
`status` set to `refused` and a stable `reason`. It never emits a patch.
