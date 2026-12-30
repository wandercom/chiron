# Change sets

Use one `ChangeSet` for pull requests that must ship together. Give each
member a unique pull request identifier and a full lowercase Git commit ID
(40 or 64 hex digits). The caller verifies that each ID resolves to the
current pull request head. The helper checks the format offline and
rejects an all-zero ID because it can stand for a missing object.

```python
from harness.change_set import ChangeSet, Member

group = ChangeSet((
    Member("client#2", "b" * 40, depends_on=("api#1",), ready=True),
    Member("api#1", "a" * 40, interfaces=("schema.json",), ready=True),
))
assert [m.name for m in group.members] == ["api#1", "client#2"]
group = group.advance(
    "api#1", "c" * 40, changed_files=["schema.json", "contract.json"],
    interfaces={"api#1": ("contract.json",)},
)
assert not group.ready
# Capture this value before starting either assessment.
generation = group.generation
# Record each result with the generation it assessed.
group = group.record_review("api#1", "c" * 40, generation=generation, ready=True)
group = group.record_review("client#2", "b" * 40, generation=generation, ready=True)
assert group.ready
```

Members appear in dependency order. Empty sets, duplicate names, unknown
references and cycles raise `ValueError`. Readiness defaults to false.
The group is ready only when every member is ready and no review is stale.

Keep the returned snapshot after each update. Call
`advance(name, commit, changed_files, *, interfaces=None)` with a new
commit. Repeating the current pin raises `ValueError`. The required
`changed_files` argument lists all repository-relative changes since the
previous pin, including deletions and both names of renames. Interface paths match
exactly. A new pin clears that member's readiness. An interface change
also marks every other review stale, even outside the dependency chain.
An unrelated change cannot clear a peer's stale flag.

Use nonblank strings for both changed paths and interface declarations.
Separate components with a single forward slash. Absolute paths, drive
prefixes, backslashes, NULs, trailing slashes and `.` or `..` components
raise `ValueError`. Pass a collection of paths even for a single change.

Use an empty list for a known empty diff. The helper reads the supplied
paths once, in full, before validating them. Empty iterators and empty
iterables without a length raise `ValueError` because they cannot prove
the diff was empty. After a path
error, retry with the complete corrected diff in a fresh collection.

### Why validation happens before review

Interface declarations and changed files use the same path rules because
a spelling accepted on only one side can leave an outdated approval in
place. The helper rejects ambiguous spellings instead of normalizing them.
For example, `api//schema.json` must fail before a caller can mistake it
for an unrelated change to `api/schema.json`. Reordering or repeating valid
paths has no effect on which reviews become stale.

Each member validates its own identifiers, pin, flags and collections
together so the same constraints hold at construction and after an update.
Names and repository identifiers must be nonblank strings. Use tuples for
dependencies and interface paths so editing a caller's list cannot change
a snapshot. Both review flags require actual booleans because a nonempty
string such as `"false"` would otherwise count as approval. Invalid values
raise `ValueError` and leave the previous snapshot unchanged.

### Validation properties

The following rules apply to every snapshot, including the first one.

| Input | Observable result |
| --- | --- |
| Commit ID | Only 40 or 64 lowercase hexadecimal digits with at least one nonzero digit qualify. Adding or removing a digit at either length makes a valid pin invalid. |
| Member and dependency names | Every name must contain a non-whitespace character. One blank dependency invalidates the member regardless of its position in the tuple. |
| Review flags | Each flag independently requires a boolean. Integers such as `0` and `1` raise `ValueError` even when the other flag is valid. |
| Repository-relative paths | The same path must be valid as a changed file and as a declaration in an owner's tuple. One invalid entry rejects the entire collection, regardless of order or duplicates. |
| Complete diff | With declarations fixed, adding a changed path can make peers stale but can never restore a stale approval. |

Pin and declaration errors leave the diff unread. A malformed path in
the diff itself leaves a one-shot iterator exhausted. This distinction
prevents a retry from using just the suffix after the malformed path.

### Repository scope

Give members in the same repository the same `repository` identifier.
The constructor also accepts `repo=` as shorthand. It supplies the value
when `repository` is `"default"`. A conflicting nondefault identifier raises
`ValueError`. Read the result from `member.repository`. Omitting both
places members in the shared `"default"` repository. A change
matches any interface declared in the advancing member's repository,
even when another member owns the declaration. Identical paths in a
different repository do not trigger invalidation.

When paths move, pass `interfaces` to `advance` as shown above. Supply the
complete replacement tuple for each affected owner, including unchanged
paths. An empty tuple removes that owner's declarations. Omitted owners
keep their paths. Unknown owners and owners in another repository raise
`ValueError` before the helper reads `changed_files`. Changing the declared
path set invalidates peer reviews even with an empty diff. Subsequent
updates match the replacement paths.

For the advancing member alone, `interfaces=["contract.json"]` replaces
its paths and `interfaces=[]` clears them. In this list form a colon
separates a repository identifier from the path. A foreign prefix raises
`ValueError` before diff consumption. Use the mapping form for paths
containing literal colons.

### Review generations

Each pin change creates a new generation. The change set assigns its
generation to every member in the snapshot, including unchanged peers.
Reading `member.generation` on that snapshot gives the same UUID as
`group.generation`. Earlier snapshots retain their original UUID.
Capture it before assessment
and return it with the member name, commit and result. Apply results to
the latest snapshot. A mismatched generation or commit raises `ValueError`,
even if only a peer moved. Recording a review preserves the generation so
other results from the same assessment round can still arrive. Never
substitute the latest generation for the one the reviewer saw.

To control review identities, pass `generation_factory` to `ChangeSet`.
This optional keyword takes a zero-argument callable that returns a fresh
`uuid.UUID` each time. It defaults to `uuid.uuid4`. Construction requests
one UUID unless you supply an initial `generation`. Each successful
`advance` or `reopen_review` requests one more from the same callable.
`record_review` requests none. A snapshot retains earlier generation IDs
so a repeated ID in its history or a non-UUID result raises `ValueError`.
Factory exceptions propagate. Keep IDs unique across independent groups
and branches as well, since they do not share history.

Record one terminal result per member per generation. The initial flags
and results carried over from an earlier generation are starting values.
The first result for a member in this generation replaces those values.
An identical retry has no effect. A conflicting retry raises `ValueError`.
Serialize updates against the latest snapshot.

To reassess an unchanged commit, call `reopen_review` before the new
assessment. This marks the selected member stale and unready immediately.
All pins and peer review flags stay unchanged. The new generation rejects
outstanding results from the previous round, including peer results. Restart
any pending assessments with the new generation.

```python
group = group.reopen_review("client#2")
generation = group.generation
group = group.record_review("client#2", "b" * 40, generation=generation, ready=False)
```

The refusal clears the stale flag and keeps the group blocked. Reopen again
before a later approval. Recording `ready=True` then restores joint readiness
if every peer is ready and current. An unknown name raises `ValueError`.

The caller owns storage and review evidence. This in-memory record grants
no merge authority and performs no Git or provider operations.
