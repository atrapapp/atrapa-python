"""Hatch build hook of the sdist only (pyproject.toml): leave the VCS ignore file out of the archive.

hatchling force-includes the nearest ``.gitignore`` in every sdist, and ``exclude`` cannot remove a forced file. Not
shipped (the wheel, also when built from the sdist, does not use it).
"""

import os
from typing import Any, Dict

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class SdistWithoutVcsIgnore(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: Dict[str, Any]) -> None:
        forced: Dict[str, str] = build_data["force_include"]
        for source in [s for s in forced if os.path.basename(s) in (".gitignore", ".hgignore")]:
            del forced[source]
