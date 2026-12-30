"""Track joint readiness across pinned pull requests without granting merge authority."""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sized
from dataclasses import InitVar, dataclass, field, replace
from graphlib import TopologicalSorter
from uuid import UUID, uuid4


def _validated_paths(paths: Iterable[str]) -> set[str]:
    if isinstance(paths, (str, bytes, bytearray)) or not isinstance(paths, Iterable):
        raise ValueError("expected a collection of paths")
    # Consume a one-shot diff before validation so a bad path cannot leave
    # a valid-looking suffix for a retry. Exhaustion is ambiguous with reuse.
    snapshot = tuple(paths)
    if not snapshot and (isinstance(paths, Iterator) or not isinstance(paths, Sized)):
        raise ValueError("empty or exhausted iterator; supply the complete diff")
    return {_validated_path(path) for path in snapshot}


def _validated_path(path: str) -> str:
    if (
        not isinstance(path, str)
        or not path.strip()
        or "\x00" in path
        or "\\" in path
        or re.match(r"[A-Za-z]:", path)
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise ValueError("expected a canonical repository-relative path")
    return path


def _require_name(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonblank identifier")


def _require_pin(commit: str) -> None:
    if not isinstance(commit, str) or not re.fullmatch(
        r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit
    ) or not commit.strip("0"):
        raise ValueError("expected a full nonzero Git object ID")


@dataclass(frozen=True)
class Member:
    name: str
    commit: str
    depends_on: tuple[str, ...] = ()
    interfaces: tuple[str, ...] = ()
    ready: bool = False
    stale: bool = False
    repository: str = "default"

    repo: InitVar[str | None] = field(default=None, kw_only=True)
    generation: UUID | None = field(default=None, kw_only=True, compare=False)

    def __post_init__(self, repo: str | None) -> None:
        if repo is not None:
            if self.repository != "default" and self.repository != repo:
                raise ValueError("conflicting repository identifiers")
            object.__setattr__(self, "repository", repo)
        _require_name(self.repository)
        _require_name(self.name)
        _require_pin(self.commit)
        if type(self.ready) is not bool or type(self.stale) is not bool:
            raise ValueError("review flags must be boolean")
        if not isinstance(self.depends_on, tuple):
            raise ValueError("expected a tuple of dependencies")
        for dependency in self.depends_on:
            _require_name(dependency)
        if not isinstance(self.interfaces, tuple):
            raise ValueError("expected a tuple of interface paths")
        _validated_paths(self.interfaces)


@dataclass(frozen=True)
class ChangeSet:
    members: tuple[Member, ...]
    generation: UUID
    _reviewed: frozenset[str] = field(default_factory=frozenset, repr=False)
    generation_factory: Callable[[], UUID] = field(repr=False, compare=False, kw_only=True)
    _prior: frozenset[UUID] = field(repr=False, compare=False, kw_only=True)

    def __init__(
        self, members: tuple[Member, ...], generation: UUID | None = None,
        _reviewed: frozenset[str] = frozenset(), *,
        generation_factory: Callable[[], UUID] = uuid4,
        _prior: frozenset[UUID] = frozenset(),
    ) -> None:
        by_name = {member.name: member for member in members}
        if not by_name or len(by_name) != len(members):
            raise ValueError("expected a nonempty set of unique members")
        graph = TopologicalSorter[str]()
        for member in members:
            for dependency in member.depends_on:
                if dependency not in by_name:
                    raise ValueError(f"unknown member: {dependency}")
            graph.add(member.name, *member.depends_on)
        # static_order raises CycleError (a ValueError) before publishing the record.
        ordered = tuple(by_name[name] for name in graph.static_order())
        if generation is None:
            generation = generation_factory()
        if not isinstance(generation, UUID) or generation in _prior:
            raise ValueError("expected a fresh generation UUID")
        # Bind copies so a new round cannot retag a previous snapshot's members.
        bound = tuple(replace(member, generation=generation) for member in ordered)
        object.__setattr__(self, "members", bound)
        object.__setattr__(self, "generation", generation)
        object.__setattr__(self, "generation_factory", generation_factory)
        object.__setattr__(self, "_reviewed", _reviewed)
        object.__setattr__(self, "_prior", _prior)

    def _new_round(self, members: tuple[Member, ...]) -> "ChangeSet":
        return ChangeSet(
            members, generation_factory=self.generation_factory,
            _prior=self._prior | {self.generation},
        )

    @property
    def ready(self) -> bool:
        return all(member.ready and not member.stale for member in self.members)

    def _lookup(self, name: str) -> Member:
        for member in self.members:
            if member.name == name:
                return member
        raise ValueError(f"unknown member: {name}")

    def _declarations(
        self, old: Member, interfaces: Mapping[str, tuple[str, ...]] | list[str] | None,
    ) -> dict[str, tuple[str, ...]]:
        if interfaces is None:
            return {}
        if isinstance(interfaces, list):
            paths = []
            for entry in interfaces:
                if not isinstance(entry, str):
                    raise ValueError("expected an interface path")
                repository, separator, path = entry.partition(":")
                if separator and repository != old.repository:
                    raise ValueError("cannot update interfaces in another repository")
                paths.append(path if separator else entry)
            return {old.name: tuple(paths)}
        if not isinstance(interfaces, Mapping):
            raise ValueError("expected an owner mapping or a list of paths")
        declarations = dict(interfaces)
        for owner in declarations:
            if self._lookup(owner).repository != old.repository:
                raise ValueError("cannot update interfaces in another repository")
        return declarations

    def advance(
        self, name: str, commit: str, changed_files: Iterable[str], *,
        interfaces: Mapping[str, tuple[str, ...]] | list[str] | None = None,
    ) -> "ChangeSet":
        """Repin one member using the complete diff from its previous commit."""
        old = self._lookup(name)
        if commit == old.commit:
            raise ValueError("expected a new commit")
        declarations = self._declarations(old, interfaces)

        members = []
        for member in self.members:
            updated = replace(member, interfaces=declarations.get(member.name, member.interfaces))
            if member.name == name:
                updated = replace(updated, commit=commit, ready=False, stale=False)
            members.append(updated)

        # Validate the new pin and declarations before consuming a one-shot diff.
        paths = _validated_paths(changed_files)
        shared = any(
            member.repository == old.repository and (
                paths.intersection(member.interfaces)
                or set(updated.interfaces) != set(member.interfaces)
            )
            for member, updated in zip(self.members, members, strict=True)
        )
        return self._new_round(tuple(
            replace(member, stale=True) if shared and member.name != name else member
            for member in members
        ))

    def reopen_review(self, name: str) -> "ChangeSet":
        """Start a new generation so delayed retries cannot override a reassessment."""
        old = self._lookup(name)
        pending = replace(old, ready=False, stale=True)
        return self._new_round(tuple(pending if m == old else m for m in self.members))

    def record_review(
        self, name: str, commit: str, *, generation: UUID, ready: bool,
    ) -> "ChangeSet":
        """Apply a fresh assessment against this snapshot only."""
        old = self._lookup(name)
        if generation != self.generation:
            raise ValueError("review does not match current generation")
        if commit != old.commit:
            raise ValueError("review does not match pinned commit")
        if name in self._reviewed:
            if ready is not old.ready:
                raise ValueError("conflicting review for this generation")
            return self
        updated = replace(old, ready=ready, stale=False)
        return replace(
            self,
            members=tuple(updated if m == old else m for m in self.members),
            _reviewed=self._reviewed | {name},
        )
