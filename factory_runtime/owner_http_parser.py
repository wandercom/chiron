"""Only a verified, independently supplied Deno may parse an inert copy in private scratch.

One owned lint plugin emits a structural diagnostic on Program exit. A suppressed report,
parse warning, failed sandbox or truncated protocol can never certify an empty module.
"""

import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_core.manifest import digest_bytes
from factory_core.mutation_calls import Unsupported
from factory_core.refactor_policy import Refusal, document
from factory_core.typescript_ast import MAX_NODES, Node, projection
from factory_runtime.refactor_objects import pin
from factory_runtime.runner import RunnerError, RunnerLimits, RunnerProcessResult
from factory_runtime.runner_isolation import SeatbeltSupervisor, _scheme_string
from factory_runtime.runner_termination import EXIT_NONZERO, IDLE_LIMIT, OUTPUT_LIMIT, WALL_LIMIT

# Binary qualification is deliberately narrower than "any policy-pinned executable".
PARSER = {
    "kind": "deno-lint/2.9.8",
    "sha256": "sha256:99614f7c622758cdadf8718857cc0e5c6d6eee64ef8a8ae1908d8397d7ae8749",
}
_LIMITS = RunnerLimits(5, 5, 1, 1, 2 * 1024 * 1024, 0, 0)
_CONFIG = (
    b'{"lock":false,"nodeModulesDir":"none",'
    b'"lint":{"plugins":["./rule.js"],"rules":{"tags":[]}}}'
)
_PLUGIN = r"""
// Every child advertised by the pinned AST must appear once in the wildcard traversal.
// Program:exit issues exactly one structural receipt. Suppressed lint reports are gaps.
export default {
  name: "factory",
  rules: { syntax: { create(context) {
    const text = context.sourceCode.getText();
    const nodes = [], parents = new Map(), pending = new Map();
    const flags = ["computed", "optional", "method", "shorthand", "declare", "static", "definite"];
    const skip = new Set(["constructor", "type", "range", "length", "comments", "parent"]);
    let keys;
    function link(child, role) {
      if (!child || typeof child.type !== "string") return;
      if (pending.has(child) || parents.has(child)) throw Error("duplicate");
      pending.set(child, role);
    }
    return {
      "*"(node) {
        if (nodes.length >= MAX_NODES) throw Error("limit");
        const role = nodes.length ? pending.get(node) : "root";
        const index = nodes.length ? parents.get(node.parent) : -1;
        if (!role || index === undefined || parents.has(node)) throw Error("traversal");
        pending.delete(node);
        parents.set(node, nodes.length);
        keys ??= Object.getOwnPropertyNames(Object.getPrototypeOf(node)).filter(k => !skip.has(k));
        for (const key of keys) {
          const child = node[key];
          if (Array.isArray(child)) for (const item of child) link(item, key);
          else link(child, key);
        }
        let [start, end] = node.range;
        if (node.type === "Identifier" || node.type === "JSXIdentifier") {
          // Some parameter ranges include the annotation. Never normalize escaped names.
          end = start + node.name.length;
          if (text.slice(start, end) !== node.name || end > node.range[1]) throw Error("name");
        }
        const kind = node.importKind ?? node.kind ?? "";
        nodes.push([node.type, role, index, start, end, kind, flags.filter(k => node[k] === true)]);
      },
      "Program:exit"(node) {
        if (pending.size || parents.get(node) !== 0) throw Error("incomplete");
        context.report({node, message: JSON.stringify({units: text.length, nodes})});
      }
    };
  } } }
};
""".replace("MAX_NODES", str(MAX_NODES)).encode()
_PROFILE = r"""(version 1)
(deny default)
(import "system.sb")
(deny network*)
(deny process-fork)
(deny file-write*)
(allow process-exec (literal {binary}))
(allow sysctl-read)
(allow file-read-metadata)
(allow file-read* file-map-executable
    (subpath "/System") (subpath "/usr/lib") (subpath "/usr/share")
    (subpath "/private/var/db/dyld") (literal "/dev/null") (literal "/dev/urandom")
    (regex #"^/nix/store/[^/]+/lib/[^/]+[.]dylib$")
    (literal {binary}) (subpath {scratch}))
(allow file-write* (subpath {cache}))
"""


def _decode(result: RunnerProcessResult, path: Path, data: bytes) -> list[Node]:
    if result.termination_reason in (IDLE_LIMIT, OUTPUT_LIMIT, WALL_LIMIT):
        raise Unsupported("parser-limit")
    if result.termination_reason != EXIT_NONZERO or result.returncode != 1 or result.stderr:
        raise Unsupported("parser-incomplete")
    try:
        report = document(result.stdout.encode())
        if (
            report.keys() != {"version", "diagnostics", "errors", "checked_files"}
            or type(report["version"]) is not int
            or report["version"] != 1
            or report["checked_files"] != [str(path)]
            or report["errors"] != []
            or not isinstance(report["diagnostics"], list)
            or len(report["diagnostics"]) != 1
        ):
            raise Unsupported("parse-uncertain")
        diagnostic = report["diagnostics"][0]
        if (
            not isinstance(diagnostic, dict)
            or diagnostic.keys() != {"filename", "code", "hint", "range", "message"}
            or diagnostic["filename"] != path.as_uri()
            or diagnostic["code"] != "factory/syntax"
            or diagnostic["hint"] is not None
            or not isinstance(diagnostic["message"], str)
        ):
            raise Unsupported("parser-protocol")
        nodes = projection(data, document(diagnostic["message"].encode()))
        location = diagnostic["range"]
        if not isinstance(location, dict) or location.keys() != {"start", "end"}:
            raise Unsupported("parser-protocol")
        for edge, expected in zip(("start", "end"), nodes[0].span, strict=True):
            point = location[edge]
            if (
                not isinstance(point, dict)
                or point.keys() != {"line", "col", "bytePos"}
                or not all(type(v) is int and v >= 0 for v in point.values())
                or not point["line"]
                or point["bytePos"] != expected
            ):
                raise Unsupported("parser-protocol")
        return nodes
    except Unsupported:
        raise
    except (ValueError, TypeError, LookupError, RecursionError) as exc:
        raise Unsupported("parser-protocol") from exc


def _trusted(binary: Path, repo: Path) -> os.stat_result:
    # Protect the check-to-exec interval: no writable ancestor can substitute a binary.
    # The root-owned Nix store is group writable with the sticky bit set.
    for parent in binary.parents:
        entry = parent.stat()
        if (
            entry.st_uid != 0
            or (entry.st_mode & 0o022 and not entry.st_mode & stat.S_ISVTX)
            or parent.samefile(repo)
        ):
            raise Refusal("parser-untrusted")
    entry = binary.lstat()
    if (
        not stat.S_ISREG(entry.st_mode)
        or entry.st_uid != 0
        or entry.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022)
        or not entry.st_mode & 0o111
        or entry.st_size > 160 * 1024 * 1024
        or binary.resolve(strict=True) != binary
    ):
        raise Refusal("parser-untrusted")
    return entry


@dataclass(frozen=True)
class HttpParser:
    binary: Path

    @classmethod
    def bind(cls, binary: Path, supplied: str, policy: dict[str, Any], repo: Path) -> "HttpParser":
        expected = pin(supplied, "parser-digest-mismatch")
        if policy != PARSER or expected != policy["sha256"]:
            raise Refusal("parser-digest-mismatch")
        try:
            if not binary.is_absolute():
                raise Refusal("parser-untrusted")
            entry = _trusted(binary, repo)
            with binary.open("rb") as stream:
                if not os.path.samestat(entry, os.fstat(stream.fileno())):
                    raise Refusal("parser-untrusted")
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if "sha256:" + actual != expected:
                raise Refusal("parser-digest-mismatch")
        except (OSError, RuntimeError) as exc:
            raise Refusal("parser-unavailable") from exc
        return cls(binary)

    def evidence(self) -> dict[str, str]:
        return dict(
            **PARSER,
            plugin_sha256=digest_bytes(_PLUGIN),
            config_sha256=digest_bytes(_CONFIG),
            profile_template_sha256=digest_bytes(_PROFILE.encode()),
        )

    def parse(self, suffix: str, data: bytes) -> list[Node]:
        if suffix not in (".ts", ".tsx", ".mts", ".cts") or len(data) > 131072:
            raise Unsupported("parser-limit")
        if b"\0" in data or data.startswith(b"\xef\xbb\xbf"):
            raise Unsupported("invalid-source")
        try:
            data.decode()
            with tempfile.TemporaryDirectory(dir="/private/tmp") as directory:
                root = Path(directory)
                cache = root / "io"
                cache.mkdir()
                path = root / ("source" + suffix)
                config = root / "deno.json"
                config.write_bytes(_CONFIG)
                (root / "rule.js").write_bytes(_PLUGIN)
                path.write_bytes(data)
                profile = _PROFILE.format(
                    binary=_scheme_string(str(self.binary)),
                    scratch=_scheme_string(directory),
                    cache=_scheme_string(str(cache)),
                )
                result = SeatbeltSupervisor(Path("/usr/bin/sandbox-exec"), profile).run(
                    (
                        str(self.binary), "lint", "--json", "--config", str(config),
                        "--deny-import", str(path),
                    ),
                    cwd=root,
                    environment={
                        "HOME": str(cache),
                        "TMPDIR": str(cache),
                        "DENO_DIR": str(cache / "deno"),
                        "DENO_NO_UPDATE_CHECK": "1",
                        "DENO_NO_PROMPT": "1",
                        "NO_COLOR": "1",
                    },
                    stdin=b"",
                    limits=_LIMITS,
                )
                if result.stderr.startswith("sandbox-exec:"):
                    raise Refusal("parser-sandbox-unavailable")
                return _decode(result, path, data)
        except UnicodeDecodeError as exc:
            raise Unsupported("invalid-source") from exc
        except (OSError, RunnerError) as exc:
            raise Refusal("parser-unavailable") from exc
