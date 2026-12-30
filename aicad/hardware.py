"""Screws, nuts, inserts, bearings and magnets for printed parts.

Holes are solids to subtract. Every hole starts at the origin and goes down -Z,
so place it with Pos(x, y, top_z) * hardware.screw_hole(...). Sizes allow for
printed holes coming out small; `fit` is the extra diameter.
"""

from build123d import Align, Cone, Cylinder, Part, Pos, RegularPolygon, extrude

# nominal: shank, socket head d/h, nut across flats/height, insert hole d/length, self-tapping hole d
SIZES = {
    "M2": (2.0, 3.8, 2.0, 4.0, 1.6, 3.2, 4.0, 1.7),
    "M2.5": (2.5, 4.5, 2.5, 5.0, 2.0, 4.0, 5.7, 2.1),
    "M3": (3.0, 5.5, 3.0, 5.5, 2.4, 4.0, 5.7, 2.6),
    "M4": (4.0, 7.0, 4.0, 7.0, 3.2, 5.6, 8.1, 3.5),
    "M5": (5.0, 8.5, 5.0, 8.0, 4.7, 6.4, 9.5, 4.4),
    "M6": (6.0, 10.0, 6.0, 10.0, 5.2, 8.0, 12.7, 5.3),
}
BEARINGS = {  # bore, outside diameter, width
    "623": (3, 10, 4), "624": (4, 13, 5), "625": (5, 16, 5), "688": (8, 16, 5), "608": (8, 22, 7),
    "6000": (10, 26, 8), "6001": (12, 28, 8), "6002": (15, 32, 9), "6202": (15, 35, 11),
}
_TOP = (Align.CENTER, Align.CENTER, Align.MAX)
_BOTTOM = (Align.CENTER, Align.CENTER, Align.MIN)


def _size(size):
    if size not in SIZES:
        raise ValueError(f"Unknown screw size {size!r}. Use one of {', '.join(SIZES)}")
    return SIZES[size]


def _down(d, depth):
    return Cylinder(d / 2, depth, align=_TOP)


def _hex(flats, height):
    return extrude(RegularPolygon(flats / 2, 6, major_radius=False), height)


def _named(shape, label):
    shape.label = "hw:" + label
    return shape


def screw_hole(size, depth, head=None, fit=0.4) -> Part:
    """Clearance hole. head: None, "socket" (counterbore) or "countersunk"."""
    d, head_d, head_h, *_ = _size(size)
    hole = _down(d + fit, depth)
    if head == "socket":
        hole += _down(head_d + fit + 0.2, head_h + 0.2)
    elif head == "countersunk":
        r = d + 0.2  # head diameter is about twice the shank
        hole += Cone((d + fit) / 2, r, r - (d + fit) / 2, align=_TOP)
    elif head is not None:
        raise ValueError('head must be None, "socket" or "countersunk"')
    return hole


def insert_hole(size, depth=None) -> Part:
    """Hole for a brass heat-set insert, 1 mm deeper than the insert for melted plastic."""
    *_, d, length, _tap = _size(size)
    return _down(d, depth or length + 1)


def tap_hole(size, depth) -> Part:
    """Hole for a machine screw that cuts its own thread in the plastic."""
    return _down(_size(size)[7], depth)


def nut_trap(size, depth=None, fit=0.3) -> Part:
    """Hexagonal pocket for a nut."""
    s = _size(size)
    depth = depth or s[4] + 0.3
    return Pos(0, 0, -depth) * _hex(s[3] + fit, depth)


def bearing_seat(number, fit=0.15) -> Part:
    """Pocket for a ball bearing, pressed in from the top."""
    _, od, width = BEARINGS[number]
    return _down(od + fit, width)


def magnet_pocket(diameter, height, fit=0.2) -> Part:
    return _down(diameter + fit, height + 0.2)


# Stand-ins to look at, never printed. Show them with show(..., reference=True).


def screw(size, length, head="socket") -> Part:
    """The seat of the head is at the origin and the shank points down."""
    d, head_d, head_h, *_ = _size(size)
    body = _down(d, length)
    if head == "countersunk":
        body += Cone(d / 2, d, d / 2, align=_TOP)
    else:
        body += Cylinder(head_d / 2, head_h, align=_BOTTOM) - Pos(0, 0, head_h * 0.45) * _hex(d * 0.8, head_h)
    return _named(body, f"{size} x {length:g} {head} screw")


def nut(size) -> Part:
    s = _size(size)
    return _named(_hex(s[3], s[4]) - Cylinder(s[0] / 2, 40), f"{size} nut")


def insert(size) -> Part:
    s = _size(size)
    return _named(_down(s[5] + 0.5, s[6]) - Cylinder(s[0] / 2, 60), f"{size} heat-set insert, {s[6]:g} mm")


def bearing(number) -> Part:
    bore, od, width = BEARINGS[number]
    ring = _down(od, width) - _down(bore, width)
    groove = _down(od * 0.84, 0.4) - _down(bore + (od - bore) * 0.3, 0.4)
    return _named(ring - groove - Pos(0, 0, -width + 0.4) * groove, f"{number} bearing")


def magnet(diameter, height) -> Part:
    return _named(_down(diameter, height), f"{diameter:g} x {height:g} mm disc magnet")
