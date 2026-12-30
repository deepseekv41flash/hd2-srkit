"""Read-only preflight for an unpacked HD2 V1 manager manifest and its relative paths.

Usage: python check_manifest.py path/to/manifest.json
Scope: https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/misc/manifest.html
"""

import argparse
import json
from pathlib import Path, PureWindowsPath
from uuid import UUID


def _reject_constant(value):
    raise ValueError(f"Invalid JSON number {value}")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Ambiguous duplicate JSON key {key!r}")
        result[key] = value
    return result


def check(path):
    errors, warnings = [], []

    def text(item, field, prefix):
        value = item.get(field)
        if not isinstance(value, str):
            errors.append(f"{prefix}.{field} must be a string")
        elif not value.strip():
            warnings.append(f"{prefix}.{field} is blank")

    def asset(value, key, folder=False):
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{key} needs a nonempty relative path")
            return
        relative = PureWindowsPath(value)
        if relative.anchor or ".." in relative.parts or ":" in value or "\x00" in value:
            errors.append(f"{key} must stay inside the mod root: {value!r}")
            return
        candidate = root.joinpath(*relative.parts).resolve()
        if not candidate.is_relative_to(root):
            errors.append(f"{key} resolves outside the mod root: {value!r}")
        elif folder and not candidate.is_dir():
            errors.append(f"{key} folder not found: {value!r}")
        elif not folder and not candidate.is_file():
            errors.append(f"{key} file not found: {value!r}")

    def options(items, key):
        if not isinstance(items, list):
            errors.append(f"{key} must be an array")
            return
        for i, item in enumerate(items):
            label = f"{key}[{i}]"
            if not isinstance(item, dict):
                errors.append(f"{label} must be an object")
                continue
            text(item, "Name", label)
            text(item, "Description", label)
            asset(item.get("Image"), f"{label}.Image")
            children = item.get("SubOptions", [])
            if children and key != "Options":
                warnings.append(f"{label} uses deeper nesting than the Wiki documents")
            options(children, f"{label}.SubOptions")
            if "Include" in item or not children:
                folders = item.get("Include")
                if not isinstance(folders, list) or (not folders and not children):
                    errors.append(f"{label}.Include needs an array of folders")
                    continue
                for j, folder in enumerate(folders):
                    asset(folder, f"{label}.Include[{j}]", folder=True)

    try:
        root = path.parent.resolve()
        data = json.loads(path.read_text(encoding="utf-8-sig"),
                          parse_constant=_reject_constant, object_pairs_hook=_object)
        if not isinstance(data, dict):
            raise ValueError("Expected a manifest JSON object")
        if type(data.get("Version")) is not int or data["Version"] != 1:
            errors.append("This checker supports numeric Version 1 only")
        try:
            if not isinstance(data.get("Guid"), str):
                raise ValueError
            guid = UUID(data["Guid"])
            if not guid.int:
                raise ValueError
        except ValueError:
            errors.append("Guid must be a valid nonzero GUID")
        text(data, "Name", "manifest")
        text(data, "Description", "manifest")
        if "IconPath" in data:
            asset(data["IconPath"], "IconPath")
        options(data.get("Options", []), "Options")
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(str(exc))
    return {"ok": not errors, "errors": errors, "warnings": warnings}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    result = check(parser.parse_args().manifest)
    print(json.dumps(result))
    raise SystemExit(0 if result["ok"] else 1)
