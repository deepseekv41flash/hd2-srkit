"""Selection and exact float32 edits for scalar/vector material variables."""

from __future__ import annotations

import math
import struct

from .errors import CodecError


def _bits(values, size):
    if not isinstance(values, (tuple, list)) or len(values) != size:
        raise CodecError(f"expected {size} float32 component(s)")
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise CodecError("expected finite float32 components")
    try:
        raw = struct.pack(f"<{size}f", *values)
    except OverflowError as exc:
        raise CodecError("float32 overflow") from exc
    rounded = struct.unpack(f"<{size}f", raw)
    if any(x and not y for x, y in zip(values, rounded)):
        raise CodecError("float32 underflow")
    return raw


def describe_variables(ir, decoded, value_blob, names):
    """Report effective, encoded values. The JSON overlay can differ from values.bin."""
    rows = []
    for index, (item, actual) in enumerate(zip(ir["shader_variables"], decoded["shader_variables"])):
        key = actual["id"]
        fmt, start = actual["class"], actual["offset"]
        name = names.shader_variable(key) if names else ""
        stored_name = item.get("name", "")
        size = fmt + 1
        row = dict(index=index, id=key, id_hex=f"0x{key:08X}", name=name or stored_name,
                   class_name=actual["class_name"], offset=start, elements=actual["elements"],
                   element_stride=actual["element_stride"], editable=False)
        if name and stored_name and name != stored_name:
            row["name_conflict"] = stored_name
        if fmt not in (0, 1, 2, 3) or actual["elements"] not in (0, 1):
            row["reason"] = "unsupported class or array"
        elif actual["element_stride"] not in (0, 4, size * 4) or start % 4:
            row["reason"] = "unsupported stride or unaligned variable"
        elif len(actual["values"]) != size:
            row["reason"] = "value span outside values.bin"
        else:
            row["values"] = [x if math.isfinite(x) else None for x in actual["values"]]
            row["values_hex"] = actual["values_hex"]
            try:
                if None in row["values"]:
                    raise CodecError("non-finite stored value")
                if item.get("values_hex") != value_blob[start:start + size * 4].hex():
                    raise CodecError("values_hex snapshot disagrees with values.bin")
                if _bits(item["values"], size).hex() != row["values_hex"]:
                    raise CodecError("JSON values disagree with material readback")
                row["editable"] = True
            except CodecError as error:
                row["reason"] = str(error)
        rows.append(row)

    # A variable's true storage cannot be isolated from an unknown layout.
    # Avoid writing another variable through an overlapping/aliased span.
    spans = sorted((r["offset"], r["offset"] + 4 * len(r["values"]), r["index"])
                   for r in rows if "values" in r)
    if len(spans) != len(rows):
        for row in rows:
            if row["editable"]:
                row.update(editable=False, reason="material contains an unsupported variable layout")
    else:
        high, owner = -1, None
        for start, end, index in spans:
            if start < high:
                for i in (owner, index):
                    rows[i].update(editable=False, reason="overlapping shader variable spans")
            if end > high:
                high, owner = end, index
    return rows


def plan_change(rows, expected, value, *, name=None, var_id=None, index=None, component=None):
    """Return the selected row, complete new value list and the bounded byte edit."""
    if sum(x is not None for x in (name, var_id, index)) != 1:
        raise CodecError("select exactly one of --name, --id or --index")
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise CodecError("expected a non-empty variable name")
        if any("name_conflict" in r and name in (r["name"], r["name_conflict"]) for r in rows):
            raise CodecError("hashlist and workspace names conflict; verify the ID or index")
        matches = [r for r in rows if r["name"] == name]
    elif var_id is not None:
        matches = [r for r in rows if type(var_id) is int and r["id"] == var_id]
    else:
        matches = [r for r in rows if type(index) is int and r["index"] == index]
    if len(matches) != 1:
        raise CodecError(f"expected exactly one shader variable, found {len(matches)}")
    row, = matches
    if not row["editable"]:
        raise CodecError(f"shader variable {row['index']}: {row['reason']}")
    updated = row["values"].copy()
    if component is not None and (type(component) is not int or not 0 <= component < len(updated)):
        raise CodecError("component out of range")
    first = component or 0
    count = 1 if component is not None else len(updated)
    old = _bits(expected, count)
    if old != _bits(updated[first:first + count], count):
        raise CodecError("expected shader variable value does not match")
    new = _bits(value, count)
    updated[first:first + count] = struct.unpack(f"<{count}f", new)
    return row, updated, first * 4, old, new
