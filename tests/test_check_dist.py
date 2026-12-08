"""tools/check_dist.py, which checks a build's wheel before it's published:
run against wheels made here, a complete one and broken ones."""

import importlib.util
import zipfile
from pathlib import Path

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "check_dist.py"
_spec = importlib.util.spec_from_file_location("check_dist", _TOOL)
check_dist = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_dist)

COMPLETE = [
    "remmi/__init__.py",
    "remmi/client.py",
    "remmi/geo/__init__.py",
    "remmi/knowledge/__init__.py",
    "remmi/knowledge/wikidata.py",
    "remmi/news/__init__.py",
    "remmi/orgs/__init__.py",
    "remmi/space/__init__.py",
    "remmi-0.19.0.dist-info/METADATA",
    "remmi-0.19.0.dist-info/licenses/LICENSE",
    "remmi-0.19.0.dist-info/licenses/NOTICE",
]


def built(folder, names):
    """A dist folder with a wheel holding `names`, and a source archive."""
    with zipfile.ZipFile(folder / "remmi-0.19.0-py3-none-any.whl", "w") as wheel:
        for name in names:
            wheel.writestr(name, "")
    (folder / "remmi-0.19.0.tar.gz").write_bytes(b"")
    return folder


def test_a_complete_build_passes(tmp_path):
    assert check_dist.check(built(tmp_path, COMPLETE)) == []
    assert check_dist.main([str(tmp_path)]) == 0


def test_missing_files_and_stray_ones_are_named(tmp_path):
    names = [
        name
        for name in COMPLETE
        if name
        not in ("remmi/space/__init__.py", "remmi-0.19.0.dist-info/licenses/NOTICE")
    ]
    names += ["tests/test_client.py", "remmi/__pycache__/client.cpython-312.pyc"]
    problems = check_dist.check(built(tmp_path, names))
    text = "\n".join(problems)
    assert "remmi/space/__init__.py: 0 found, 1 needed" in text
    assert "remmi-*.dist-info/licenses/NOTICE: 0 found, 1 needed" in text
    assert "tests/test_client.py: shouldn't be in the wheel" in text
    assert "__pycache__" in text
    assert check_dist.main([str(tmp_path)]) == 1


def test_a_folder_without_a_build_says_so(tmp_path):
    problems = check_dist.check(tmp_path)
    assert problems == [
        f"0 wheels in {tmp_path}, expected 1",
        f"0 source archives in {tmp_path}, expected 1",
    ]
