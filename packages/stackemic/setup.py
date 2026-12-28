"""Build hook that ships the interface file finder ``.pth`` at the root of ``site-packages``.

``pyproject.toml`` holds all other build configuration. Setuptools has no declarative option for
a top-level ``.pth`` file, so ``build_py`` copies it: into the build library for a regular
wheel, and into the unpacked wheel root for an editable wheel, where the editable install
command points ``install_lib``.
"""

from __future__ import annotations

from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

FINDER_PTH = Path(__file__).resolve().parent / "_stackemic_import_finder.pth"


class build_py_with_finder_pth(build_py):
    def run(self) -> None:
        super().run()
        if self.editable_mode:
            target = Path(self.get_finalized_command("install").install_lib)
        else:
            target = Path(self.build_lib)
        self.copy_file(str(FINDER_PTH), str(target / FINDER_PTH.name), preserve_mode=False)

    def get_outputs(self, include_bytecode: bool = True) -> list[str]:
        outputs = list(super().get_outputs(include_bytecode))
        if not self.editable_mode:
            outputs.append(str(Path(self.build_lib) / FINDER_PTH.name))
        return outputs


setup(cmdclass={"build_py": build_py_with_finder_pth})
