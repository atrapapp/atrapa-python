"""The sdist can rebuild itself, and the metadata version does not depend on the hatchling the build resolves.

The real round trip (build sdist -> unpack -> build sdist and wheel from the unpacked tree) needs the build backend,
which is not a dev dependency; these checks pin the configuration that makes it work.
"""

import sys
from typing import Any, Dict, List

from .helpers import ROOT

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - the 3.9 floor environment
    import tomli as tomllib

PYPROJECT: Dict[str, Any] = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
TARGETS: Dict[str, Any] = PYPROJECT["tool"]["hatch"]["build"]["targets"]


def test_sdist_ships_every_build_hook_its_pyproject_names() -> None:
    include: List[str] = TARGETS["sdist"]["include"]
    hooks: Dict[str, Any] = TARGETS["sdist"].get("hooks", {})
    for hook in hooks.values():
        path = hook["path"]
        assert (ROOT / path).is_file()
        assert path in include, f"{path} is a build hook of the sdist but is not shipped in it"


def test_core_metadata_version_is_pinned_for_both_targets() -> None:
    # hatchling 1.27 (the only release that runs on Python 3.9) writes 2.4; newer releases default to 2.5.
    assert TARGETS["wheel"]["core-metadata-version"] == "2.4"
    assert TARGETS["sdist"]["core-metadata-version"] == "2.4"
    assert PYPROJECT["build-system"]["requires"] == ["hatchling>=1.27"]
