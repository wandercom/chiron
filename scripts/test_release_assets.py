"""Independent local release verification oracle; synthetic assets only, no network/publish."""

import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

P = pathlib.Path
ROOT = P(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts/check_release_assets.py"
TAG = "v7.8.9"
BIN = tuple(
    f"factory-setup-{os}-{arch}" for os in ("darwin", "linux") for arch in ("amd64", "arm64")
)
REQUIRED = (
    "factory_core-7.8.9-py3-none-any.whl",
    "factory_core-7.8.9.tar.gz",
    *BIN,
    "checksums.txt",
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class F:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = P(self.tmp.name)
        self.download = self.root / "download"
        self.local = self.root / "local"
        self.home = self.root / "empty-home"
        for path in (self.download, self.local, self.home):
            path.mkdir()
        self.metadata = self.root / "metadata.json"
        for d in (self.download, self.local):
            for name in REQUIRED[:-1]:
                (d / name).write_bytes(("synthetic-" + name).encode())
            (d / "checksums.txt").write_text(
                "".join(f"{sha((d / name).read_bytes())}  {name}\n" for name in BIN)
            )
        self.value = {
            "tagName": TAG,
            "isDraft": False,
            "assets": [
                {"name": name, "digest": "sha256:" + sha((self.download / name).read_bytes())}
                for name in REQUIRED
            ],
        }

    def manifest(self, text, *, repin=False):
        path = self.download / "checksums.txt"
        path.write_text(text)
        if repin:
            self.metadata_pin("checksums.txt")

    def metadata_pin(self, name):
        for entry in self.value["assets"]:
            if entry["name"] == name:
                entry["digest"] = "sha256:" + sha((self.download / name).read_bytes())

    def snapshot(self):
        result = {}
        for path in self.root.rglob("*"):
            st = path.lstat()
            content = (
                os.readlink(path)
                if path.is_symlink()
                else (sha(path.read_bytes()) if path.is_file() else None)
            )
            result[str(path.relative_to(self.root))] = (
                st.st_mode,
                st.st_size,
                st.st_mtime_ns,
                content,
            )
        return result

    def run(self, state="published", *, expected=False, tag=TAG):
        self.metadata.write_text(json.dumps(self.value))
        before = self.snapshot()
        command = [
            sys.executable,
            str(CHECKER),
            "--tag",
            tag,
            "--state",
            state,
            "--metadata",
            str(self.metadata),
            "--directory",
            str(self.download),
        ]
        if expected:
            command += ["--expected-directory", str(self.local)]
        result = subprocess.run(
            command,
            cwd=self.root,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(self.home),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert self.snapshot() == before, "checker unexpectedly modified fixture"
        return result


class Test(unittest.TestCase):
    def f(self):
        p = F()
        self.addCleanup(p.tmp.cleanup)
        return p

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def bad(self, result):
        self.assertNotEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_exact_published_and_draft_success(self):
        p = self.f()
        self.ok(p.run())
        p.value["isDraft"] = True
        self.ok(p.run("draft", expected=True))

    def test_missing_required_metadata_or_file(self):
        for name in REQUIRED:
            with self.subTest(name=name):
                p = self.f()
                p.value["assets"] = [e for e in p.value["assets"] if e["name"] != name]
                self.bad(p.run())
                p = self.f()
                (p.download / name).unlink()
                self.bad(p.run())

    def test_wrong_tag_state_or_malformed_metadata(self):
        p = self.f()
        p.value["tagName"] = "v7.8.8"
        self.bad(p.run())
        p = self.f()
        p.value["isDraft"] = True
        self.bad(p.run())
        p = self.f()
        self.bad(p.run("draft", expected=True))
        p = self.f()
        p.value["isDraft"] = "false"
        self.bad(p.run())
        p = self.f()
        p.value["assets"] = {}
        self.bad(p.run())
        p = self.f()
        self.bad(p.run(tag="../v7.8.9"))

    def test_duplicate_and_path_traversal(self):
        for name in ("checksums.txt", "../secret", "/tmp/not-an-asset", "folder/item"):
            p = self.f()
            p.value["assets"].append({"name": name, "digest": "sha256:" + "a" * 64})
            self.bad(p.run())
        p = self.f()
        p.manifest(
            (p.download / "checksums.txt").read_text() + "a" * 64 + "  ../elsewhere\n", repin=True
        )
        self.bad(p.run())

    def test_corrupt_binary_or_manifest_exact_rows(self):
        for variant in (
            "binary",
            "missing-row",
            "duplicate-row",
            "invalid-digest",
            "wrong-digest",
            "extra-row",
        ):
            with self.subTest(variant=variant):
                p = self.f()
                manifest = (p.download / "checksums.txt").read_text()
                rows = manifest.splitlines()
                if variant == "binary":
                    (p.download / BIN[0]).write_bytes(b"corrupt")
                    p.metadata_pin(BIN[0])
                elif variant == "missing-row":
                    p.manifest("\n".join(rows[:-1]) + "\n", repin=True)
                elif variant == "duplicate-row":
                    p.manifest(manifest + rows[0] + "\n", repin=True)
                elif variant == "invalid-digest":
                    p.manifest("bad  " + BIN[0] + "\n" + "\n".join(rows[1:]) + "\n", repin=True)
                elif variant == "wrong-digest":
                    p.manifest(
                        "f" * 64 + "  " + BIN[0] + "\n" + "\n".join(rows[1:]) + "\n", repin=True
                    )
                else:
                    p.manifest(manifest + "a" * 64 + "  other\n", repin=True)
                self.bad(p.run())

    def test_metadata_digest_mismatch_and_draft_local_bytes(self):
        p = self.f()
        (p.download / REQUIRED[0]).write_bytes(b"wrong wheel")
        self.bad(p.run())
        for name in REQUIRED:
            p = self.f()
            p.value["isDraft"] = True
            (p.local / name).write_bytes(b"wrong local bytes")
            self.bad(p.run("draft", expected=True))
        p = self.f()
        p.value["isDraft"] = True
        self.bad(p.run("draft"))

    def test_required_files_must_be_regular(self):
        for kind in ("symlink", "directory"):
            p = self.f()
            name = REQUIRED[0]
            path = p.download / name
            path.unlink()
            if kind == "symlink":
                path.symlink_to(p.local / name)
            else:
                path.mkdir()
            self.bad(p.run())

    def test_optional_source_only_when_supplied(self):
        p = self.f()
        for d in (p.download, p.local):
            (d / "source.tar").write_bytes(b"synthetic optional archive")
        p.value["assets"].append(
            {"name": "source.tar", "digest": "sha256:" + sha(b"synthetic optional archive")}
        )
        self.ok(p.run())
        p.value["isDraft"] = True
        self.ok(p.run("draft", expected=True))
        (p.local / "source.tar").write_bytes(b"wrong optional archive")
        self.bad(p.run("draft", expected=True))


class Workflow(unittest.TestCase):
    def test_published_release_workflow_is_read_only(self):
        text = (ROOT / ".github/workflows/factory-setup.yml").read_text()
        section = text.split("\n  release:\n")[-1]
        self.assertIn("types: [published]", text)
        self.assertIn("github.event_name == 'release'", section)
        self.assertNotIn("contents: write", section)
        self.assertNotRegex(section, r"\bgh\s+release\s+(?:upload|create|edit|delete)\b")
        self.assertNotIn("--clobber", section)
        self.assertNotRegex(section, r"\bgh\s+api\b")
        self.assertRegex(section, r"\bgh\s+release\s+view\b")
        self.assertRegex(section, r"\bgh\s+release\s+download\b")
        self.assertIn("check_release_assets.py", section)
        self.assertRegex(section, r"--state\s+published\b")
        self.assertLess(
            section.index("gh release download"), section.index("check_release_assets.py")
        )
        self.assertNotRegex(section, r"\bgo\s+build\b")

    def test_draft_publishing_doc_requires_check_before_explicit_publish(self):
        text = (ROOT / "docs/FACTORY-PUBLISHING.md").read_text()
        # The documented draft verification command must precede the explicit final publication.
        self.assertIn("check_release_assets.py", text)
        check = re.search(r"check_release_assets\.py[\s\S]{0,500}?--state\s+draft\b", text)
        self.assertIsNotNone(check)
        publish = re.search(r"gh\s+release\s+edit[\s\S]{0,300}?--draft(?:=|\s+)false\b", text)
        self.assertIsNotNone(publish)
        self.assertLess(check.start(), publish.start())


if __name__ == "__main__":
    unittest.main()
