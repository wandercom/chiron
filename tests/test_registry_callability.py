"""F-chiron-free-registry-noncallable-method-1 requires live, callable adapter methods."""

import gc
import weakref
from collections.abc import Callable
from functools import partial

import pytest

from factory_core.registry import AdapterRegistry, AdapterResolutionError
from factory_core.target import load_target_manifest
from tests.conftest import SYNTHETIC_TARGET
from tests.test_adapters import ConformingStub


class MemorySink:
    """A structural sink whose first use is observable even if a probe discards its result."""

    def __init__(self) -> None:
        self.blobs: dict[tuple[str, str], bytes] = {}
        self.used = False

    def put(self, kind: str, key: str, blob: bytes) -> str:
        self.used = True
        self.blobs[kind, key] = blob
        return f"{kind}/{key}"

    def get(self, kind: str, key: str) -> bytes:
        self.used = True
        return self.blobs[kind, key]


def test_rechecks_shared_sink_after_put_is_shadowed_and_restored() -> None:
    """Caching success or failure would miss a change on the same instance."""
    sink = MemorySink()
    registry = AdapterRegistry()
    registry.register("artifact_sink", "tiles", lambda _: sink)

    assert registry.resolve("artifact_sink", "tiles") is sink
    sink.put = "pending"
    with pytest.raises(AdapterResolutionError):
        registry.resolve("artifact_sink", "tiles")

    del sink.put
    restored = registry.resolve("artifact_sink", "tiles")
    assert restored is sink
    assert not sink.used
    restored.put("note", "blue", b"blue")
    assert restored.get("note", "blue") == b"blue"


@pytest.mark.parametrize(
    "method",
    [
        "get",
        "clone",
        "read_file",
        "list_files",
        "provider_operations",
        "caller_edges",
        "create_branch",
        "open_pull_request",
        "read_working_agreement",
        "read_knowledge",
        "write_affinity",
        "inventory_rows",
        "invariants",
        "impact_preview",
        "authenticate",
        "claims_to_capabilities",
    ],
)
def test_manifest_rejects_any_other_noncallable_method(method: str) -> None:
    """Checking only put or only strings would let a numeric field through another seam."""
    manifest = load_target_manifest(SYNTHETIC_TARGET)
    adapter = ConformingStub()
    registry = AdapterRegistry()
    for kind, name in manifest.adapters.items():
        registry.register(kind, name, lambda _: adapter)

    assert registry.resolve_for(manifest) == dict.fromkeys(manifest.adapters, adapter)
    setattr(adapter, method, 42)
    with pytest.raises(AdapterResolutionError):
        registry.resolve_for(manifest)


def test_resolves_callable_fields_but_refuses_an_unreadable_method() -> None:
    """A class-only check would overlook a disconnected reader behind a property."""
    storage = MemorySink()

    class Sink:
        read_file = "pending"  # Outside the selected protocol.

        def __init__(self) -> None:
            self.connected = True
            self.put = partial(storage.put)

        @property
        def get(self) -> Callable[[str, str], bytes]:
            if not self.connected:
                raise RuntimeError("reader disconnected")
            return storage.get

    sink = Sink()
    registry = AdapterRegistry()
    registry.register("artifact_sink", "tiles", lambda _: sink)
    assert registry.resolve("artifact_sink", "tiles") is sink
    sink.connected = False
    with pytest.raises(AdapterResolutionError):
        registry.resolve("artifact_sink", "tiles")
    assert not storage.used


def test_expired_sink_proxy_fails_at_resolution() -> None:
    """A provider keeping only a weak proxy must not leak ReferenceError to the caller."""
    storage = MemorySink()
    sink = weakref.proxy(storage)
    registry = AdapterRegistry()
    registry.register("artifact_sink", "tiles", lambda _: sink)
    assert registry.resolve("artifact_sink", "tiles") is sink

    del storage
    gc.collect()
    with pytest.raises(AdapterResolutionError):
        registry.resolve("artifact_sink", "tiles")
