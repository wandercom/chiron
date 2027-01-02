import pytest

from tests.test_directory_index_orders import fixture, repeated, source


@pytest.mark.parametrize("layered", [False, True])
@pytest.mark.parametrize("spec,expected", [
    (".", "path:index.tsx"),
    ("./", "path:index.tsx"),
    (".hidden", "package:.hidden"),
    ("./missing", None),
])
def test_probe(spec, expected, layered):
    """A TSX-only directory must resolve without capturing dot-prefixed packages."""
    files = fixture("")
    files["index.tsx"] = files.pop("index.ts")
    files["drop.ts"] = source("./index.tsx")
    files["lift.ts"] = source(spec)
    result = repeated(files, files, "", 4, layered)
    coverage = result["head"]["layer_coverage" if layered else "functional_core"]
    row = next(item for item in coverage["files"] if item["path"] == "lift.ts")
    edge, = row["edges"]
    assert edge["target"] == expected
    if layered and spec in (".", "./"):
        assert edge["resolution"] == "heuristic-relative"
