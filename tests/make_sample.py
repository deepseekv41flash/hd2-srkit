"""Create a synthetic sample archive so srkit can be tried without game files.

    python tests/make_sample.py <output-dir>

Produces::

    <output-dir>/loose/       plain layout: <name>, .gpu_resources, .stream
    <output-dir>/bundled/     bundles.nxa + bundles.NN.nxa + bundle_database.data

The content is a plausible package with a texture, a unit, a material, a bones
file and one opaque resource (physics), all built from the synthetic fixtures in selftest.py.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from selftest import (  # noqa: E402
    build_bones,
    build_material,
    build_texture,
    build_unit,
)
from srkit.container.bundle import write_bundle_database, write_bundle_set  # noqa: E402
from srkit.container.package import Package, TocEntry, TocType  # noqa: E402
from srkit.util.ids import (  # noqa: E402
    TYPE_BONES,
    TYPE_MATERIAL,
    TYPE_PHYSICS,
    TYPE_TEXTURE,
    TYPE_UNIT,
)

PACKAGE_NAME = "9ba626afa44a3aa3"


def build_package() -> Package:
    texture_toc, texture_gpu, _ = build_texture()
    unit_toc, unit_gpu = build_unit()
    material_toc, _, _ = build_material()
    bones_toc, _, _ = build_bones()
    physics_toc = bytes(range(64))

    package = Package(PACKAGE_NAME)
    package.types = [
        TocType(type_id=TYPE_TEXTURE),
        TocType(type_id=TYPE_UNIT),
        TocType(type_id=TYPE_MATERIAL),
        TocType(type_id=TYPE_BONES),
        TocType(type_id=TYPE_PHYSICS),
    ]
    package.add_entry(TocEntry(file_id=0x1001, type_id=TYPE_TEXTURE,
                               toc_data=bytearray(texture_toc),
                               gpu_data=bytearray(texture_gpu)))
    package.add_entry(TocEntry(file_id=0x1002, type_id=TYPE_UNIT,
                               toc_data=bytearray(unit_toc),
                               gpu_data=bytearray(unit_gpu)))
    package.add_entry(TocEntry(file_id=0x1003, type_id=TYPE_MATERIAL,
                               toc_data=bytearray(material_toc)))
    package.add_entry(TocEntry(file_id=0x1004, type_id=TYPE_BONES,
                               toc_data=bytearray(bones_toc)))
    package.add_entry(TocEntry(file_id=0x1005, type_id=TYPE_PHYSICS,
                               toc_data=bytearray(physics_toc)))
    return package


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    root = os.path.abspath(argv[0])
    loose = os.path.join(root, "loose")
    bundled = os.path.join(root, "bundled")
    os.makedirs(loose, exist_ok=True)
    os.makedirs(bundled, exist_ok=True)

    package = build_package()
    toc, gpu, stream = package.to_bytes()

    for suffix, blob in (("", toc), (".gpu_resources", gpu), (".stream", stream)):
        if blob:
            with open(os.path.join(loose, PACKAGE_NAME + suffix), "wb") as handle:
                handle.write(blob)

    packages = {PACKAGE_NAME: toc}
    if gpu:
        packages[PACKAGE_NAME + ".gpu_resources"] = gpu
    if stream:
        packages[PACKAGE_NAME + ".stream"] = stream
    write_bundle_set(bundled, packages, chunk_size=4096, max_bundle_size=1 << 20)
    with open(os.path.join(bundled, "bundle_database.data"), "wb") as handle:
        handle.write(write_bundle_database([PACKAGE_NAME]))

    print(f"sample archive written to {root}")
    print(f"  loose   : {loose}")
    print(f"  bundled : {bundled}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
