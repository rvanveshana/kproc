"""Setuptools configuration for platform-tagged native kproc wheels.

kproc ships a compiled KiranaLang C-ABI shared library (`.dll`/`.so`/`.dylib`)
loaded via `ctypes`. Because the library is native to the host OS/architecture
but independent of the CPython C-API version, wheels are tagged as:
    `py3-none-<platform>` (e.g. `py3-none-win_amd64`, `py3-none-manylinux_2_17_x86_64`)
rather than `py3-none-any`.
"""

from __future__ import annotations

import os
from setuptools import Distribution, setup

try:
    from setuptools.command.bdist_wheel import bdist_wheel as _bdist_wheel
except ImportError:
    from wheel.bdist_wheel import bdist_wheel as _bdist_wheel  # type: ignore[no-redef]


class NativeDistribution(Distribution):
    """Mark the distribution as containing platform-specific native binaries."""

    def has_ext_modules(self) -> bool:
        return True


class PlatformWheel(_bdist_wheel):
    """Emit a Python-version-agnostic, platform-specific wheel tag (`py3-none-<plat>`)."""

    def finalize_options(self) -> None:
        super().finalize_options()
        self.root_is_pure = False
        plat_override = os.environ.get("KPROC_PLAT_NAME")
        if plat_override and not self.plat_name_supplied:
            self.plat_name = plat_override
            self.plat_name_supplied = True

    def get_tag(self) -> tuple[str, str, str]:
        _impl, _abi, plat = super().get_tag()
        return ("py3", "none", plat)


setup(
    distclass=NativeDistribution,
    cmdclass={"bdist_wheel": PlatformWheel},
)
