"""F-chiron-313-3 regression: a matching tar path alone cannot supply a package file."""

import io
import os
import subprocess
import sys
import tarfile
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

CHECKER = Path(__file__).resolve().parents[1] / "scripts/check_distribution.py"
VERSION = "7.8.9"
STEM = f"factory_core-{VERSION}"
INIT = "factory_core/__init__.py"
FILES = (INIT, "factory_runtime/__init__.py", "factory_runtime/cli.py")
SCHEMAS = tuple(
    f"factory_runtime/schemas/{schema}.schema.json"
    for schema in (
        "evidence-bundle", "evidence-bundle-v2", "runner-receipt", "runner-receipt-v2",
        "validator-adversarial-review", "validator-review-subject",
    )
)
PACKAGE = (*FILES, *SCHEMAS)
PROJECT = f'[project]\nname = "factory-core"\nversion = "{VERSION}"\n'
METADATA = f"Metadata-Version: 2.4\nName: factory-core\nVersion: {VERSION}\n\n"


def package_bytes(name: str) -> bytes:
    # Historical schemas are byte-pinned package assets.
    if name.endswith(".json"):
        return (CHECKER.parents[1] / name).read_bytes()
    return b""


class DistributionTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        project = self.root / "project"
        project.mkdir()
        (project / "pyproject.toml").write_text(PROJECT)
        self.dist = self.root / "rowg"
        self.dist.mkdir()
        with zipfile.ZipFile(self.dist / f"{STEM}-py3-none-any.whl", "w") as wheel:
            for name in PACKAGE:
                wheel.writestr(name, package_bytes(name))
            wheel.writestr(f"{STEM}.dist-info/METADATA", METADATA)
            wheel.writestr(
                f"{STEM}.dist-info/entry_points.txt",
                "[console_scripts]\nfactory = factory_runtime.cli:main\n",
            )

    def write_source(self, directory: str | None = None) -> None:
        with tarfile.open(self.dist / f"{STEM}.tar.gz", "w:gz") as archive:
            for name in ("factory_core", "factory_runtime", "factory_runtime/schemas", *PACKAGE):
                member = tarfile.TarInfo(f"pkg/{name}")
                if name not in PACKAGE or name == directory:
                    member.type = tarfile.DIRTYPE
                    archive.addfile(member)
                else:
                    data = package_bytes(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            for name, content in (
                ("pyproject.toml", PROJECT), ("PKG-INFO", METADATA),
                ("LICENSE", "Sample"), ("README.md", "Sample"),
            ):
                member = tarfile.TarInfo(f"pkg/{name}")
                member.size = len(content.encode())
                archive.addfile(member, io.BytesIO(content.encode()))

    def snapshot(self) -> dict[Path, bytes | None]:
        return {p: p.read_bytes() if p.is_file() else None for p in self.root.rglob("*")}

    def check_distribution(self) -> subprocess.CompletedProcess[str]:
        before = self.snapshot()
        result = subprocess.run(
            [sys.executable, "-B", str(CHECKER), "--dist-dir", "rowg", "--project-root", "project"],
            cwd=self.root,
            env={"PATH": os.defpath},
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(before, self.snapshot())
        return result

    def test_required_source_files_cannot_be_directories(self) -> None:
        # A fix specific to the initializer would still accept a directory for the CLI.
        for path in (INIT, "factory_runtime/cli.py"):
            with self.subTest(path=path):
                self.write_source(directory=path)
                result = self.check_distribution()
                self.assertEqual(result.returncode, 1, result)
                self.assertIn(f"sdist is missing required files: {path}", result.stderr)
                self.assertNotIn("distribution artifacts verified", result.stdout)

    def test_empty_regular_initializer_with_parent_directories(self) -> None:
        # Keep the wheel, parent entries and zero length constant relative to the failing case.
        self.write_source()
        restored = self.check_distribution()
        self.assertEqual(restored.returncode, 0, restored)
        expected = f"distribution artifacts verified: factory-core {VERSION}"
        self.assertEqual(restored.stdout.strip(), expected)
