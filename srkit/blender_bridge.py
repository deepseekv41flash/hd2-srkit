"""Optional Blender process boundary. No bpy import in the srkit process."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .errors import CodecError

__all__ = ["export_blend", "read_blend", "read_rebuild", "preview"]


def _run(job, folder, blender, *, worker_name="blender_worker.py"):
    command = str(blender or os.environ.get("SRKIT_BLENDER") or "blender")
    exe = shutil.which(command)
    if not exe:
        raise CodecError(f"Blender executable not found: {command}. Set --blender or SRKIT_BLENDER.")
    worker = Path(__file__).with_name(worker_name)
    if not worker.is_file():
        raise CodecError(f"Missing srkit/{worker_name} in this distribution")
    request = folder / "request.json"
    request.write_text(json.dumps(job, allow_nan=False), encoding="utf-8")
    args = [exe, "--background", "--factory-startup", "--disable-autoexec",
            "--python-exit-code", "1", "--python", str(worker), "--", str(request)]
    timeout = 600 if job["action"] == "preview" else 180
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise CodecError(f"Blender {job['action']} timed out after {timeout}s") from exc
    except OSError as exc:
        raise CodecError(f"Could not start Blender: {exc}") from exc
    response = folder / "result.json"
    if proc.returncode != 0 or not response.is_file():
        tail = proc.stdout.decode("utf-8", "replace")[-1500:].strip()
        raise CodecError(f"Blender {job['action']} failed ({proc.returncode}): {tail}")
    result = json.loads(response.read_text(encoding="utf-8"))
    if "error" in result:
        raise CodecError(f"Blender {job['action']}: {result['error']}")
    return result


def _check_output(path):
    if path.exists() or path.is_symlink():
        raise CodecError(f"Output already exists: {path}")


def _publish(source, target):
    # Refuse to overwrite a file created while Blender was running.
    with source.open("rb") as src, target.open("xb") as dest:
        try:
            shutil.copyfileobj(src, dest)
            dest.flush()
        except OSError:
            dest.close()
            target.unlink(missing_ok=True)
            raise


def export_blend(document: dict, output: Path, *, blender=None) -> dict:
    """Create a new editable .blend with embedded source metadata."""
    output = Path(output)
    if output.suffix.lower() != ".blend":
        raise CodecError("Blender export requires a .blend output")
    _check_output(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="srkit-") as tmp:
        folder = Path(tmp).resolve()
        result = _run(dict(action="export", document=document), folder, blender)
        _publish(folder / "mesh.blend", output)
    return dict(ok=True, file=str(output), **result)


def read_blend(path: Path, *, blender=None) -> dict:
    """Read a trusted .blend made by export_blend, returning the edited mesh document."""
    return _read_file(path, {"action": "read"}, blender)


def read_rebuild(path: Path, reference: dict, *, blender=None) -> dict:
    """Read changed topology against the current WorkspaceMesh.document.

    Each result section maps its output vertices to source templates via
    template_indices. The caller still validates and encodes the GPU layout.
    """
    return _read_file(path, {"action": "rebuild", "reference": reference}, blender)


def _read_file(path, job, blender):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() != ".blend" or not path.is_file():
        raise CodecError("Blender import requires a .blend file")
    with tempfile.TemporaryDirectory(prefix="srkit-") as tmp:
        result = _run(dict(job, path=str(path)), Path(tmp), blender)
    return result["document"]


def preview(document: dict, output: Path, *, blender=None, size=512) -> dict:
    """Write seven same-scale orthographic PNGs to a directory."""
    if type(size) is not int or not 64 <= size <= 2048:
        raise CodecError("Preview size must be an integer between 64 and 2048 pixels")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    views = ["front", "right", "top", "isometric", "back", "left", "bottom"]
    files = [output / f"{name}.png" for name in views]
    for path in files:
        _check_output(path)
    with tempfile.TemporaryDirectory(dir=output, prefix="srkit-") as tmp:
        folder = Path(tmp).resolve()
        result = _run(dict(action="preview", document=document, views=views, size=size),
                      folder, blender)
        for path in files:
            with (folder / path.name).open("rb") as handle:
                if handle.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise CodecError(f"Invalid Blender render: {path.name}")
        for path in files:
            _publish(folder / path.name, path)
    return dict(ok=True, views=views, files=list(map(str, files)), size=size, **result)
