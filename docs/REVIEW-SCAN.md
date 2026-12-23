# Review pinned sources in a PR or portfolio

Run from a trusted Factory installation or checkout. The store must be an
ordinary local repository root or a bare Git repository. No checkout of the
compared revisions is needed. Supply pins obtained independently of the
proposed change.

```sh
factory review-scan --mode pr --repo "$STORE" --repo-id example \
  --base "$BASE_TIP" --expect-merge-base "$MERGE_BASE" --head "$HEAD" \
  --path src --path tests \
  --policy "$EXTERNAL_POLICY" --policy-sha256 "$POLICY_SHA256" \
  --anchor-path .rule-review/rules/boundary.json \
  --anchor-blob "$RULE_BLOB" --anchor-sha256 "$RULE_SHA256"
```

Change only `--mode` to `portfolio` for a ranked queue over the same evidence.
Exit 0 delivers one `factory-review-scan/1` JSON packet, including when a lens
is unknown. Invalid inputs, ambiguous merge bases, unverifiable authority and
hard limit violations exit 2 with a short diagnostic and empty stdout. A
digest binds data. It cannot grant permission or establish who chose a pin.

## What supplies authority

* Use exact lowercase Git IDs. `--base` names the requested tip. The comparison
  starts at its unique merge base with `--head`. Both tips, the ancestor and
  their tree IDs are bound even when the compared bytes are identical.
* Use a public opaque repository ID. Never supply credentials, URLs or local
  paths as identifiers. IDs begin with an ASCII letter or digit, continue
  with letters, digits, periods, underscores or hyphens and have at most 128
  characters. Consecutive periods and recognized credential forms refuse.
* Repeat `--path` for 1–32 distinct literal files or directories.
  Names are case sensitive and repository relative. Components use ASCII
  letters, digits, periods, underscores and hyphens. Dot components, `.git`,
  patterns, case collisions, blocked ancestors and nonregular entries refuse.
* Both byte pins use SHA-256, optionally prefixed with `sha256:`. The external
  policy is a regular single-link file outside the store. The anchor must be
  the exact regular blob at the given **merge-base** path. Each file is
  limited to 128 KiB. Both must pass the existing closed policy parsers.
  Duplicate keys and extra fields refuse.

The anchor is a `factory-arch-policy/1` file. A portable example follows.

```json
{
  "schema": "factory-arch-policy/1",
  "revision": "r1",
  "rules": [{
    "id": "engine-api-only",
    "kind": "forbidden-dependency",
    "from": ["src/feature/"],
    "to": ["src/engine/internal/"]
  }]
}
```

The external file can contain that same architecture policy, or the existing
[owner policy](REFACTOR-CANDIDATE.md#inputs-and-evidence) with this object in
`architecture`, the exact `repo` and `effective_merge_base`, and, for example,
`"owners": [{"prefix":"src/engine/","owner":"engine"}]` and `"refactors": []`.
The parsed architecture objects must match, including rule order. Formatting
can differ. A plain policy supplies no owners. Only an explicit longest
prefix in the external owner policy can assign an owner. Missing or mixed
assignments remain `unknown`. No refactor or execution grant is consumed.

`policy` records the external byte digest, the native scanner's projection
pin, the canonical architecture and owner digests, the whole anchor and each
rule's exact JSON byte range. A standalone projection uses the external
bytes. An embedded projection uses canonical JSON. `repo_rules` records
sorted `repo-rules/1` file metadata from each tree, including the anchor and
CODEOWNERS. Compare the two manifests for drift. Head edits, repository
instructions and owner files are evidence only. No worktree rule discovery
or project configuration evaluation takes place.

## Optional mutation callsites

To inspect direct calls in a declared file such as `--path src/feature/call.ts`,
add all five options below to the review command. Keep the architecture pins.
With none of these options, `lenses.runtime_write_authority` stays `not-run`.

```sh
--mutation-policy "$EXTERNAL_CALLS" --mutation-policy-sha256 "$CALLS_SHA256" \
--mutation-anchor-path .rule-review/rules/calls.json \
--mutation-anchor-blob "$CALLS_BLOB" --mutation-anchor-sha256 "$CALLS_ANCHOR_SHA256"
```

The external file and the regular merge-base blob have independent byte pins
and the same limits as the architecture files. Both must parse to the same
closed document, including array order. A head edit is recorded under the
lens's `policy.head` and cannot change the rules. Here is a synthetic policy.

```json
{
  "schema": "factory-mutation-policy/1",
  "revision": "r1",
  "owners": [
    {"prefix": "src/feature/", "owner": "feature"},
    {"prefix": "src/storage/", "owner": "storage"}
  ],
  "rules": [
    {
      "id": "storage-boundary", "kind": "direct-foreign-mutation",
      "from": ["src/feature/", "src/storage/"], "owner": "storage",
      "module": "@fixture/storage", "export": "writeRow", "arity": 1
    },
    {
      "id": "seed-missing", "kind": "required-atomic-argument",
      "from": ["src/feature/"], "owner": "storage",
      "module": "@fixture/service", "export": "seedRows", "arity": 1,
      "argument": 0, "property": "onlyMissing", "value": true
    }
  ]
}
```

Each array takes 1–64 entries. Use unique public rule IDs, unique
`(module, export)` pairs and public owner IDs. Only the longest matching
`owners` selector in this document supplies the caller owner. Each `prefix`
or `from` selector ending in `/` names a directory, otherwise an exact file.
The lens uses the intersection of `from` and the requested paths. The module
is an exact bare package specifier, optionally scoped or with a subpath.
The unaliased named export must be the called identifier. `arity` pins the
exact argument count from 0 to 32. An atomic rule also requires a zero-based
argument index within that count, an identifier property and Boolean `true`.

For example, after `import { writeRow } from "@fixture/storage";`, the call
`writeRow({ id: 1 })` in the feature file is foreign. Under `src/storage/` it
is an in-owner non-violation. The separately configured API import
`import { seedRows } from "@fixture/service";` selects only the second rule.
`seedRows({ id: 1 })` lacks the property. Literal `false` also violates the
rule. `seedRows({ id: 1, onlyMissing: true })` satisfies just this callsite
requirement. None of these observations verifies execution or atomicity.

The Factory lexer reads complete UTF-8 TypeScript modules up to 128 KiB.
With `factory-mutation-policy/1`, it accepts named imports, bare top-level
calls, scalar `const` declarations (optionally exported), strings, empty
statements and `export {}`. Arguments are scalars or flat literal objects
with unique identifier keys, optionally quoted. Scalars are unescaped
strings, unsigned decimal integers, booleans or `null`. Only the indexed
object is checked for the required property. Aliases, re-exports, rebinding,
functions, branches, optional or indirect calls, computed keys, spreads and
any unsupported tail make the file unknown. So do unmapped callers,
unconfigured calls, arity mismatches and unproven Boolean values. No
resolver or target code runs.

The flat `factory-mutation-scan/1` lens groups by rule ID and exact caller path.
Each side's `count` counts violations only. `occurrences` includes supported
non-violations. Unknown sides have null counts and occurrences. Source spans
bind the import, binding and call, plus the object and key/value or its
closing brace (`missing_at`). `authority_digest` covers the lens's `policy`,
including the canonical projection, owner and rule pins, anchor evidence
and `scope_digest` over `{repo_id, paths}` from `subject`.

`findings` holds new and worsened counts. `history` holds inherited and
resolved counts. Portfolio mode also references inherited counts in
`candidates`. A head call with no violations on either side is listed in
`non_violations`. A gap anywhere in a rule's selected scope withholds that
comparison in `uncertain`. Missing trees, possible moves and offsetting
changes across callers also prevent confident classification. The lens
refuses more than 256 in-scope calls per side. A bounded observation or an
empty list gives no runtime assurance. `runtime_behavior` remains `not-run`.

### Opting in to named function bodies

In **both** the external document and the pinned merge-base document, set
`"schema": "factory-mutation-policy/2"` and add the required top-level field
`"call_grammar": "nested-explicit/1"`. Keep the same rule and owner fields.
Supply the five pins above for the updated documents. Both trees use the
same grammar and rule projection. No CLI option, environment setting or
head edit can select the grammar.

For the second rule above, the following call is missing the required flag.

```ts
import { seedRows } from "@fixture/service";
export async function serve(item) {
  if (item.good) {
    await seedRows({ id: item.id });
  }
}
```

The grammar adds named top-level functions, optional `export` and `async`,
plain identifier parameters, braced blocks and braced `if`/`else`. Guards
allow literals and local data reads with optional negation or simple
equality. Parameters and earlier `const` bindings can supply non-flag
data, including dotted member reads. The indexed argument must still be a
closed literal object. Adding `onlyMissing: true` to it satisfies this
callsite requirement. Direct calls can stand alone or follow `return`.
In an async function the call can also follow `await`, `return await` or
`const result = await`.

Every statement in the module and all enclosing bindings must be supported.
An import used as data, shadowing, a later `var` even in a sibling branch,
loops, exception handlers, nested functions, callbacks, destructuring,
assignments, type annotations, casts and computed expressions leave the
file unknown. At most 32 blocks can enclose a call, including the function
body. The scanner never evaluates guards or calls and makes no claim
about reachability or storage behavior.

The lens additionally groups by `function_digest`, the digest of the exact
function name bytes, or null at module level. Each occurrence adds callee,
argument, function, name and outer-to-inner block spans. Wrapping the same
call in a supported branch preserves the caller identity. Opposing count
changes or a possible exchange of calls between functions leave the affected
comparisons unknown. Existing limits and the report-only disposition apply.

### Declared owner HTTP requests

Use `factory-mutation-policy/3` with `owner-http/1` in **both** mutation
policy inputs. Keep the architecture arguments and all five mutation pins.
Supply two more independent arguments to `review-scan` for this grammar only.

```sh
--mutation-parser "$ABSOLUTE_DENO_BINARY" --mutation-parser-sha256 "$DENO_SHA256"
```

The parser path is a canonical, executable, root-owned regular file outside
the repository, with protected ancestors. The command-line digest, file bytes,
qualified Deno 2.9.8 digest and policy digest for the parser must agree. The
two arguments alone cannot select this grammar. No search of PATH or project
configuration occurs. A synthetic policy follows.

```json
{
  "schema": "factory-mutation-policy/3",
  "call_grammar": "owner-http/1",
  "revision": "r1",
  "parser": {
    "kind": "deno-lint/2.9.8",
    "sha256": "sha256:99614f7c622758cdadf8718857cc0e5c6d6eee64ef8a8ae1908d8397d7ae8749"
  },
  "owners": [{"prefix": "src/feature/", "owner": "feature"}],
  "rules": [
    {
      "id": "conditional", "kind": "required-atomic-body",
      "from": ["src/feature/"], "owner": "resource",
      "origin": {"kind": "named-import", "module": "@fixture/api", "export": "transport"},
      "method": "POST", "route": "/resource/conditional-seed", "arity": 2, "route_argument": 0,
      "argument": 1, "body_path": ["body"], "allowed_options": [],
      "property": "onlyMissing", "value": true
    },
    {
      "id": "notify", "kind": "owner-api-route",
      "from": ["src/feature/"], "owner": "resource",
      "origin": {"kind": "named-import", "module": "@fixture/api", "export": "transport"},
      "method": "POST", "route": "/resource/notify", "arity": 2, "route_argument": 0
    }
  ]
}
```

```ts
import { transport } from "@fixture/api";
export async function serve(id: string) {
  await transport.POST("/resource/conditional-seed", {body: {id}});
  await transport.POST("/resource/notify", {onResponse: result => result.id});
}
```

The first call lacks the specified own property. Adding `onlyMissing: true`
satisfies that source condition. Literal `false` counts as a violation.
The second rule reports `declared-owner-route` with transport and options
unassessed. Another literal route on the same method produces no match.
Each (origin, method, route) is unique. Rules sharing an origin and method
agree on the zero-based route index. Route rules specify 1–32 arguments.
Body rules require exactly two, with the other index selecting the options.

The options must be a direct object. Follow 1–8 identifier keys in
`body_path` through inline objects. Only the outermost level can also carry
keys explicitly listed in `allowed_options`. Choices are `cache`,
`credentials`, `headers`, `keepalive`, `mode`, `redirect` and `referrerPolicy`.
These values must be static scalars or, for headers, a closed scalar map.
Incidental body fields can also use uncomputed identifier reads or shorthand.
Computed, duplicate, escaped, `__proto__` and `toJSON` keys, spreads,
accessors, methods, casts and dynamic flags leave the check unknown. A
missing body container cannot establish omission of a key inside it.

#### Pinned factory origin

To select `import init from "@fixture/sdk"; const client = init<Api>({baseUrl:"/v1"});`
and calls on `client`, replace the rule's entire `origin` with this object.

```json
{
  "kind": "factory-const", "module": "@fixture/sdk", "export": "default",
  "factory": "init", "receiver": "client",
  "initializer_sha256": "sha256:be40577661d1991ef5bb27750d56e687225b8d3a3a4472f81c1abf46f6f58f73"
}
```

Hash the exact UTF-8 initializer expression, here `init<Api>({baseUrl:"/v1"})`,
without surrounding whitespace or the semicolon. A named factory export
must equal `factory`. The initializer is a direct call or construction with
no arguments, one unescaped string, or one closed static options object.
Supported factory keys are `baseUrl`, `baseURL`, `basePath`, `prefixUrl`
and `headers`. Hooks and dynamic configuration are unsupported even when
pinned. Module spellings, including relative ones, attest only the import
declaration. The scanner does no local mapping, package resolution, type
analysis or re-export traversal.

#### Evidence and limits

The scanner takes a whole-module census before recognizing references.
A second binding, including a later hoisted declaration, causes abstention.
Every use must be a direct, non-optional call of a configured method with
a literal unescaped route. Aliases, escapes, assignments, interceptors and
ambiguous scopes invalidate the receiver. A callback is just lexical
containment. The lens makes no inference about its execution.

The existing mutation lens labels these observations `declared-owner-api`.
Its counts concern source violations only. Occurrences bind the import,
receiver, initializer when applicable, enclosing declarations, call, method,
route and, for a body check, the options, path, whole body and literal
or closing brace. Compare multiplicities within the same path and lexical
declaration under one pinned rule. Offsets and call formatting do not
define identity. A retained omission is inherited and a surplus can worsen
it. Missing counterparts, competing moves and scope gaps withhold judgments.
The packet leaves module resolution, the client object's state, configured
host, fetch and transforms, transmitted data, transitive effects, execution,
transactions, SQL and storage unverified.

Only the macOS sandboxed lint path is supported. A fresh private directory
holds a verified blob copy, a Factory-owned plugin and a fixed configuration.
The process gets fresh HOME, TMPDIR and DENO_DIR, denied remote imports,
no network or child processes and writes confined to private cache space.
The policy evidence includes the binary, plugin, configuration and sandbox
template digests. The scanner requires the one expected structural diagnostic,
the exact checked file, no errors and empty stderr. It converts UTF-16 ranges
to original UTF-8 byte offsets, checks that child ranges fit their enclosing
syntax and checks for omitted statements, class members and elements.
Non-UTF-8, BOM, NUL, warnings, incomplete trees, suppressed receipts
and limit failures cannot prove absence. Limits per file are 128 KiB,
24,000 nodes, depth 128, five seconds and 2 MiB combined parser output.
Unavailable isolation refuses the request. There is no parser fallback.

## Optional Kindex observation

To record an existing local observation alongside a PR or portfolio report,
add the external file and the exact selection you made independently.

```sh
--kindex-manifest "$MANIFEST" \
--kindex-evidence-id 00000000-0000-0000-0000-000000000002 \
--kindex-evidence-id 00000000-0000-0000-0000-000000000001
```

Supply 1–12 distinct lowercase UUIDs in any order. Use a regular file
with a single hard link outside the scanned repository. The file itself
cannot be a symlink. The path must stay outside the repository even while
following directory links. The reader bounds the path argument at 4096
characters and walks at most 256 directory and link components.

Use the canonical ASCII JSON for
`kindex.selected_evidence_manifest/1` (at most 8192 bytes, optionally
followed by one LF). Only a complete, sorted match for the whole selection
with a consistent payload SHA-256 can yield
`"kindex_context":{"status":"captured","manifest_sha256":"<64 lowercase hex digits>"}`.

A single-dash value immediately after a receipt option is its data, even
when it starts with `-h`. Standalone `review-scan -h` still shows help.

The receipt's UTC `evaluated_at` must omit the fraction at whole seconds
and use exactly six fractional digits otherwise. It must end in `Z`.

By default the observation has no age check. To compare it with an explicit
instant, add both `--kindex-as-of 2026-01-02T03:05:05.123456Z` and
`--kindex-max-age-seconds 60`. For `--kindex-as-of`, use UTC with a literal
`T`, seconds, optional fractional seconds (up to six digits) and a final `Z`.
Supply the maximum age as one to five decimal digits from 0 to 86400. The
observation must be at or before that instant and within the stated age,
including both endpoints.

Any missing, malformed, unreadable, incomplete, mismatched or out-of-window
receipt gives only `"kindex_context":{"status":"unknown"}`. The same applies
to incomplete options, duplicate IDs or repeated single-value options.
With no Kindex options the field is absent.

The scanner first validates the original report, including its byte limit.
If the attachment would push it over 1 MiB including the output LF, the
original report and digest are emitted unchanged. Otherwise `packet_digest`
covers the added field too.

The digest checks local byte consistency only. It cannot establish identity,
authenticity, signature, transport, permission, source authority or freshness.
The scanner never contacts Kindex or revalidates the graph. Even with the
age check, the receipt cannot certify that the observation still holds.
The selection has no implied connection to the Git subject, findings,
coverage or review decisions.

## Reading a packet

* `lenses.architecture.findings` contains only new or worsened lexical matches
  whose source is in scope. The example rule can match a relative import of
  an internal module. A reference to `src/engine/api.ts` does not match that
  rule. Neither observation establishes runtime writes. See `history` for
  inherited and resolved matches and `uncertain` for lost coverage or
  ambiguous comparisons. Each match links by rule ID and digest to the
  merge-base witness. A target span covers the module, with no symbol claim.
* `lenses.advisory.leads` retains the native clone, duplicate-test and
  test-shape occurrences with their baseline states. Matching bodies can
  have different setup or intent. The packet omits test labels, code, diff
  text and suggested edits. Test quality stays `not-run`. The optional
  mutation lens reports only the pinned syntax described above.
* In portfolio mode, `candidates` references inherited boundary observations
  and advisory leads by evidence ID. The same grouping over the same parsed
  bodies also retains wholly matched groups and test signals, even when
  both commits are identical. Their occurrences keep their actual baseline
  states. The native digest still covers the original differential report.
  Sort priority is explicit owner, matched rule, bounded evidence, then
  descending occurrence count, with ID as a deterministic tie breaker.
  Coverage here refers to the cited sources. A bounded lead can survive
  unrelated gaps in its lens. A boundary uses the target owner. A group
  needs one common owner. Follow the refutation hint and inspect all cited
  occurrences. No candidate authorizes removal or dismissal.

### Coverage and missing objects

`inventory.changed` compares leaf paths, modes and object IDs. A move counts
as a deletion and an addition. `tree_entry_total` counts changed addresses
when both trees can be enumerated. `total` is null when changed blobs cannot
be checked. Missing subtrees also make the tree total and `in_scope` unknown.
The counts then cover only enumerated changes. `observed` in this inventory
means readable supported source bytes. Consult each lens for syntax coverage.
`requested` and `sources` distinguish a proven first missing component under
a verified parent tree from a declared but unavailable object.

For each scanner the base and head counters independently partition the same
`selected_paths` union. The changed counters partition `changed_paths` once,
including `omitted` paths outside the request. The supported counts are subsets
for that lens's suffixes. A gap on either side takes precedence over a
comparison. An addition with proven prior absence uses the head observation.
A readable deletion is `proven-absent` at head. Unsupported languages,
unresolved dependencies, parse uncertainty and work not run stay distinct.
Inventory detail lists show at most 256 rows with full count, overflow and
digest of all ordered rows. Eligibility for the review queue is never
silently truncated.

The architecture detector needs the whole dependency inventory for resolution
and move matching. Any missing tree or blob in the compared snapshots leaves
it unknown with no native receipt. Advisory excludes affected paths on
**both** sides before scanning the remaining declared paths. Its native
receipt identifies that projection. No fetch, substitution, checkout or
target execution is attempted. Bounded observations never establish
repository-wide absence.

### Rechecking the evidence

Recompute `packet_digest` with `factory_core.manifest.digest_obj` over the
packet with only that field removed. Object digests use sorted compact JSON
with ASCII escaping and the `sha256:` prefix. Each native digest covers the
original full detector report before redaction. Reproduce with the same
Factory and Python versions, pins and object availability. For a span, look
up the path in its named tree, verify the blob and hash the bytes from
`start_byte` inclusive to `end_byte` exclusive. Manifest `sha256` fields use
unprefixed hex.

The bounded reader admits up to 4,096 files, 4,096 directories, 4 MiB of
tree metadata, 16 MiB of blobs and 2 MiB of TypeScript per compared tree.
Repeated blobs are charged per path. Linked stores, alternates, shallow
history, grafts and LFS pointers refuse. Architecture retains the 1 MiB
file limit and the graph's 256-edge and 256-occurrence bounds. Advisory
retains its 200-file and 4 MiB limits per side, a 128 KiB file limit and 50
results per list or group. Oversize individual files are gaps. Truncated
eligible evidence or a packet over 1 MiB refuses.
