"""Build a compact, independently editable package from resolved variant entries."""

from __future__ import annotations

from dataclasses import replace
import ntpath
from pathlib import Path, PureWindowsPath
import tempfile

from . import workspace
from .container.package import Package, TocEntry
from .container.repo import GPU_SUFFIX, STREAM_SUFFIX, Repository
from .errors import CodecError, ValidationError
from .util.ids import NameTable, TYPE_MATERIAL, TYPE_TEXTURE, TYPE_UNIT, type_name

__all__ = ["validate_package_name", "package_from_entries", "write_workspace"]


def validate_package_name(package_name: str) -> None:
    """Reject path components, device names and names hidden by package discovery."""
    if not isinstance(package_name, str) or not package_name or workspace.safe_name(package_name) != package_name:
        raise CodecError(f"invalid package name: {package_name!r}")
    name = package_name.casefold()
    reserved = (ntpath.isreserved(name) if hasattr(ntpath, "isreserved")
                else PureWindowsPath(name).is_reserved())
    if (reserved or name.startswith("bundles.") or name.endswith((GPU_SUFFIX, STREAM_SUFFIX))
            or name in ("bundle_database.data", "manifest.json", "variant.json", "package.json", "resource.json")):
        raise CodecError(f"reserved package name: {package_name!r}")


def package_from_entries(package_name: str, entries: list[TocEntry]) -> Package:
    """Create a minimal package. Its writer assigns fresh offsets and indices."""
    validate_package_name(package_name)
    if not entries:
        raise CodecError("a variant requires at least one entry")
    package = Package(package_name)
    for entry in entries:
        if entry.type_id not in (TYPE_UNIT, TYPE_MATERIAL, TYPE_TEXTURE):
            raise CodecError(f"unsupported variant entry type: {entry.type_id}")
        if type(entry.file_id) is not int or not 0 < entry.file_id < 1 << 64:
            raise CodecError("variant FileID must be a nonzero uint64")
        # Original offsets can be hundreds of MB into unrelated package files.
        # Let the canonical writer group by type, assign indices and align data.
        package.add_entry(replace(
            entry, toc_data_offset=0, gpu_resource_offset=0, stream_offset=0,
            declared_toc_size=0, declared_gpu_size=0, declared_stream_size=0,
            entry_index=0, entry_index_known=False, source_package=package_name,
            toc_data=bytearray(entry.toc_data), gpu_data=bytearray(entry.gpu_data),
            stream_data=bytearray(entry.stream_data),
        ))
    return package


def _verify(folder: Path, output: Path, package: Package, names: NameTable) -> None:
    result = workspace.pack(folder, output, names=names, allow_source_fallback=False)
    if not result["ok"] or result["copied"] or result["reencoded"] != len(package.entries):
        raise ValidationError(f"variant pack failed: {result['details']}")
    check = Repository.open(output).load_package(package.name)
    if check.stream_repairs or len(check.entries) != len(package.entries):
        raise ValidationError("variant package size or stream metadata changed during readback")
    for expected, actual in zip(package.ordered_entries(), check.entries):
        for attr in ("file_id", "type_id", "entry_index", "toc_data", "gpu_data", "stream_data"):
            if getattr(expected, attr) != getattr(actual, attr):
                raise ValidationError(f"variant {expected.label}: {attr} differs after pack")


def write_workspace(folder: Path, package_name: str, entries: list[TocEntry],
                    names: NameTable) -> dict[str, str]:
    """Write into a caller-owned empty staging folder and verify a full pack.

    The caller publishes the staging folder only after all variant checks pass.
    Resource paths in the return value are relative to this workspace root.
    """
    folder = Path(folder)
    if folder.is_symlink() or (folder.exists() and (not folder.is_dir() or any(folder.iterdir()))):
        raise CodecError(f"expected an empty variant staging folder: {folder}")
    package = package_from_entries(package_name, entries)
    with tempfile.TemporaryDirectory(prefix="srkit-variant-") as temp:
        # Reuse the normal unpacker so generated and unpacked resources have the
        # same codec metadata, payload hashes, views and companion bookkeeping.
        source = Path(temp) / "source"
        source.mkdir()
        workspace._save(package, source, compress=False, chunk_size=0x10000)
        messages = []
        stats = workspace.unpack(source, folder, names=names, packages=[package_name], log=messages.append)
        if stats["errors"] or stats["written"] != len(entries):
            raise CodecError("cannot decode variant resources: " + " ".join(messages))
        manifest_path = folder / workspace.MANIFEST_NAME
        manifest = workspace._read_json(manifest_path)
        manifest["source"] = {"kind": "generated"}
        workspace._write_json(manifest_path, manifest)
        _verify(folder, Path(temp) / "packed", package, names)

    meta = workspace._read_json(folder / package_name / workspace.PACKAGE_FILE)
    return {f"{type_name(int(item['type_id']))}:0x{int(item['file_id']):016X}":
            f"{package_name}/{item['resource_dir']}" for item in meta["entries"]}
