"""Regression cases for cleanup inventory during archive publication."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory_runtime.storage import inventory


class InventoryCases(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runs = Path(directory.name).resolve()
        self.stage = self.runs / ".r-abcdefgh.tar.gz"
        self.published = self.runs / "r.tar.gz"
        self.stage.write_bytes(bytes(4096))
        os.link(self.stage, self.published)

    def check_archives(self, expected):
        result = inventory(self.runs)
        self.assertEqual(result["archives"], [
            {"path": str(path), "bytes": size} for path, size in sorted(expected.items())
        ])
        self.assertEqual(result["total_archive_bytes"], sum(expected.values()))
        self.assertEqual(result["total_storage_bytes"], sum(expected.values()))

    def test_publication(self):
        self.check_archives({self.published: 4096})

    def check_late_publication(self, remove_stage):
        self.published.unlink()
        is_file = Path.is_file

        def publish_after_check(path):
            regular = is_file(path)
            if path == self.stage:
                os.link(path, self.published)
                if remove_stage:
                    path.unlink()
            return regular

        with patch.object(Path, "is_file", publish_after_check):
            self.check_archives({self.published: 4096})

    def test_publication_after_listing(self):
        self.check_late_publication(remove_stage=False)

    def test_publication_and_unlink_after_listing(self):
        self.check_late_publication(remove_stage=True)

    def test_unlink_during_scan(self):
        is_file = Path.is_file

        def unlink_after_check(path):
            regular = is_file(path)
            if path == self.stage:
                path.unlink()
            return regular

        with patch.object(Path, "is_file", unlink_after_check):
            self.check_archives({self.published: 4096})
        self.assertFalse(self.stage.exists())

    def test_distinct_archives(self):
        other = self.runs / "other.tar.gz"
        other.write_bytes(bytes(123))
        self.check_archives({self.published: 4096, other: 123})

    def test_unrelated_hidden_archive(self):
        other = self.runs / ".r-12345678.tar.gz"
        other.write_bytes(bytes(17))
        self.check_archives({self.published: 4096, other: 17})
