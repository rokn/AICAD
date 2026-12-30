STARTER = '''from build123d import *
from aicad import param, show

# Bearing seat, outside diameter x width, by bearing number
BEARINGS = {"608": (22, 7), "6001": (28, 8), "6202": (35, 11)}

bearing = param("Bearing", "608", choices=list(BEARINGS), group="Bearing")
clearance = param("Seat clearance", 0.1, min=0, max=0.5, step=0.05, unit="mm", group="Bearing",
                  help="Added to the seat diameter for fit")
wall = param("Housing wall", 6.0, min=3, max=15, step=0.5, unit="mm", group="Housing")
depth = param("Housing depth", 18.0, min=12, max=40, step=1, unit="mm", group="Housing")
centre_height = param("Shaft height", 28.0, min=20, max=70, step=1, unit="mm", group="Housing")
foot = param("Foot length", 22.0, min=14, max=50, step=1, unit="mm", group="Base")
base_height = param("Base thickness", 8.0, min=4, max=16, step=0.5, unit="mm", group="Base")
bolt = param("Bolt hole", 5.5, min=3, max=10, step=0.1, unit="mm", group="Base")
ribs = param("Stiffening ribs", True, group="Base")

seat_d, seat_w = BEARINGS[bearing]
housing_r = seat_d / 2 + wall
length = 2 * (housing_r + foot)

# Base plate, underside on Z=0
base = Pos(0, 0, base_height / 2) * Box(length, depth, base_height)
base = fillet(base.edges().filter_by(Axis.Z), min(5, depth / 4))

# Upright housing with its shaft along Y
upright = Pos(0, 0, centre_height / 2) * Box(2 * housing_r, depth, centre_height)
barrel = Pos(0, 0, centre_height) * Rot(90, 0, 0) * Cylinder(housing_r, depth)
block = base + upright + barrel

if ribs:
    rise = (centre_height - base_height) * 0.7
    run = foot * 0.3
    for side in (-1, 1):
        x = side * housing_r
        profile = Plane.XZ * Polygon(
            (x, base_height), (x + side * run, base_height), (x, base_height + rise), align=None)
        block += extrude(profile, 2.5, both=True)

# Bearing seat from the front, shaft clearance right through
seat = Pos(0, -depth / 2 + seat_w / 2, centre_height) * Rot(90, 0, 0) * Cylinder((seat_d + clearance) / 2, seat_w)
shaft = Pos(0, 0, centre_height) * Rot(90, 0, 0) * Cylinder(seat_d * 0.36, depth * 2)
block -= seat + shaft

# Counterbored mounting holes
for side in (-1, 1):
    x = side * (length / 2 - foot * 0.35)
    block -= Pos(x, 0, base_height) * CounterBoreHole(bolt / 2, bolt * 0.95, base_height * 0.4, base_height)

show(block, "Bearing block")
'''

BLANK = '''from build123d import *
from aicad import param, show
'''
