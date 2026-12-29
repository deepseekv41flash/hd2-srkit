"""Vehicle directory reader for nine measured HD2 layouts. No pattern-search fallback."""
from __future__ import annotations

from hashlib import sha256
import math
import struct

from .errors import CodecError

# Digest of the entire Physics with only the named, editable float slots zeroed.
_PROFILES = {
    0x16474112801385B6: "e338f57c9011bb76a3ae099710eca81e4579f64d3e50401c48caf757b8e7e2f8",
    0x2D85BFE3D8717FE5: "52d5f74bd5542283589d98af8865b604b6af6c060a6c8610b268d6daec6c72a7",
    0x3F70E3503A3293F9: "a04cf37f8fecc88705542713a2bff52e89f21972721427b1f236640dfbb3967d",
    0x423FF97D57AB04F5: "ba6d2c4af43bb02fd055825199a7190828210d79d738cb3bf5c99644377b36dd",
    0x75BE82ED8592A6B3: "cd56381083a7c3e0c0b7681f04916e459df7fe3246ea7875dd3a2f919c7ef184",
    0x9B2140378640432E: "3f0c2f0df322bb2eca71d73a5432ed958bf412dd0b2f3a62ec0fc6b77e7c3ace",
    0xB0C9FAF4AF8903F9: "02b061c161ba1d01210f974beb212f28ef340c3e7e44a7bdc8d44c6be558de3c",
    0xCC21C7FFD3EBEFB9: "27d9e0cdf7a752c51eafa81b30dbae9089ce2728b421a92630f50325b8d6af0f",
    0xEF3A4136B21592CB: "055fd2d6a0caa6fdaa621edb5c2b7f9f73810ea92b7e5e178d79ede3519f745c",
}
_WRITABLE = {"mass", "com_z", "rpm", "torque", "front_brake", "rear_brake", "brake_1",
             "mount_z", "front_mount_z", "rear_mount_z", "grip", "front_grip", "rear_grip"}
_WHEEL = dict(mount_z=20, travel=36, radius=40, grip=52, max_friction=56, visc_friction=60,
              slip_angle=64, torque_weight=76, spring=84, damping=88, relaxation=92)


def _check(value, label):
    if not value:
        raise CodecError(f"physics vehicle: {label}")


def vehicle_fields(toc, layout):
    fid = int(layout["file_id"])
    _check(fid in _PROFILES and layout["bodies"], "unsupported vehicle ID or missing actors")

    def read(p, fmt="<I"):
        _check(0 <= p <= len(toc)-4, "truncated vehicle table")
        value = struct.unpack_from(fmt, toc, p)[0]
        _check(math.isfinite(value), f"non-finite field at {p:#x}")
        return value

    m, vr = read(80), read(84)
    _check(m+16 <= vr <= len(toc)-16 and toc[m:m+4] == b"MR  " and toc[vr:vr+4] == b"VR  "
           and read(vr+4) == 1 and read(vr+8) == 16, "unsupported MR/VR directory")
    base = vr + 16
    tags = ("VRW", "VRE", "VRT", "VRS", "VRB", "VRA", "VRV", "VRD")
    tabs = {key: base+read(base+12+i*4) for i, key in enumerate(tags)}
    ends = dict(zip(tags, list(tabs.values())[1:]+[len(toc)]))
    for key, pos in tabs.items():
        _check(base+44 <= pos <= ends[key]-12 and toc[pos:pos+4] == key.encode()+b" ",
               f"invalid {key} directory")

    fields = {}
    used = set()

    def add(name, positions, low, high):
        slots = []
        for pos in positions:
            _check(low <= pos <= high-4 and pos % 4 == 0 and pos not in used, f"invalid slot for {name}")
            used.add(pos)
            value = read(pos, "<I" if name == "tracked" else "<f")
            slots.append(dict(offset=pos, value=value))
        fields[name] = dict(slots=slots, dtype="u32" if name == "tracked" else "f32")

    def series(key, start, labels):
        pos = tabs[key]
        for i, name in enumerate(labels.split()):
            add(name, [pos+start+4*i], pos+12, ends[key])

    a = layout["bodies"][0]
    origin = a["offset"]
    if fid != 0x75BE82ED8592A6B3:
        _check(a["node_hash"] == "0x4A182741" and a["children"], "unexpected vehicle root")
        add("mass", [a["mass_offset"]], origin, origin+20)
        add("com_z", [origin+read(origin+48)+12], origin+60, a["children"][0]["offset"])
    series("VRE", 16, "idle_rpm opt_rpm rpm torque torque_min_factor torque_max_factor "
                       "resist_min resist_opt resist_max clutch_rpm")
    series("VRT", 28, "downshift_rpm upshift_rpm clutch_delay reverse_ratio primary_ratio")
    gears = read(tabs["VRT"]+52)
    _check(3 <= gears <= 5, "invalid gear count")
    series("VRT", 56, " ".join(f"gear{i+1}" for i in range(gears)))
    series("VRS", read(tabs["VRS"]+8), "steer_angle steer_speed")
    series("VRA", 12, "air_density frontal_area drag_coeff lift_coeff")
    series("VRV", 12, "spin_damp col_spin_damp col_spin_thresh")
    series("VRD", 12, "tracked")
    series("VRD", 28, "torque_roll torque_pitch torque_yaw extra_torque pos_friction_vel "
                       "inertia_yaw inertia_roll inertia_pitch friction_eq clipping_cos fric_mass_ratio")

    w = tabs["VRW"]
    count = read(w+4)
    _check(count in (3, 4, 10), "invalid wheel count")
    wheels = []
    previous = w + 8 + 4*count
    tag_index = {t["offset"]: t for t in layout["unlinked_tagfiles"]}
    for i in range(count):
        p = w + read(w+8+4*i)
        _check(previous <= p <= ends["VRW"]-112, "invalid wheel range")
        previous = p+112
        delta, length = read(p+96), read(p+100)
        tag = None
        if delta or length:
            tag = tag_index.get(p+delta)
            _check(delta >= 112 and p+delta+length <= ends["VRW"] and tag and tag["size"] == length,
                   "invalid wheel TAG0 range")
        wheels.append(dict(index=i, offset=p, y=read(p+16, "<f"), z=read(p+20, "<f"),
                           tag_offset=tag and tag["offset"], root_type=tag and tag["root_type"]))
    for key, delta in _WHEEL.items():
        groups = {"": wheels}
        if count == 4:
            groups = {"front_": wheels[2:], "rear_": wheels[:2]}
        elif key == "torque_weight" and fid == 0x423FF97D57AB04F5:
            groups = {"front_": wheels[:4], "rear_": wheels[4:]}
        for prefix, group in groups.items():
            add(prefix+key, [x["offset"]+delta for x in group], w, previous)
    brake = tabs["VRB"]
    brake_count = read(brake+4)
    _check(brake_count in (1, 2), "unknown brake groups")
    labels = ["brake_1"] if brake_count == 1 else ["front_brake", "rear_brake"]
    if count == 4:
        labels.reverse()
    for i, label in enumerate(labels):
        add(label, [brake+read(brake+8+i*4)], brake+12, ends["VRB"])

    masked = bytearray(toc)
    for key in _WRITABLE.intersection(fields):
        for slot in fields[key]["slots"]:
            pos = slot["offset"]
            masked[pos:pos+4] = bytes(4)
    verified = sha256(masked).hexdigest() == _PROFILES[fid]
    for key, field in fields.items():
        field["editable"] = verified and key in _WRITABLE
    return dict(fields=fields, wheels=wheels, tables=tabs, verified_profile=verified)


def set_vehicle(toc, layout, *, field, slot, offset, expect, value):
    info = vehicle_fields(toc, layout)
    _check(info["verified_profile"], "unverified vehicle template")
    row = info["fields"].get(field)
    _check(row and row["editable"], "field is absent or read-only")
    _check(type(slot) is int and 0 <= slot < len(row["slots"]), "invalid field slot")
    target = row["slots"][slot]
    _check(type(offset) is int and target["offset"] == offset, "slot offset mismatch")
    for number in (expect, value):
        _check(type(number) in (int, float) and abs(number) <= float.fromhex("0x1.fffffep127"),
               "expected finite float32")
    old = toc[offset:offset+4]
    _check(struct.pack("<f", expect) == old, "stale field value")
    new = struct.pack("<f", value)
    stored = struct.unpack("<f", new)[0]
    _check(new != old and (not value or stored != 0), "unchanged or underflowed field")
    if field in ("mass", "rpm"):
        _check(stored > 0, "expected positive value")
    elif field != "com_z" and not field.endswith("mount_z"):
        _check(stored >= 0, "expected non-negative value")
    if field == "rpm":
        _check(stored >= max(info["fields"][key]["slots"][0]["value"] for key in ("idle_rpm", "opt_rpm")),
               "maximum RPM is below idle or optimal RPM")
    return toc[:offset]+new+toc[offset+4:], dict(field=field, slot=slot, offset=offset,
                                               before=target["value"], after=stored,
                                               changed_bytes=sum(a != b for a, b in zip(old, new)))
