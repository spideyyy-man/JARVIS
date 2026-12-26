"""Builds and animates Spideyy, the assistant's 3D character, and renders its clips.

    blender -b -P art/spideyy.py -- <out dir> [clip,clip] [every nth frame]
    python art/pack.py <out dir>        # frames -> the strips the icon and the window play

Everything is made here from code (no .blend to keep in step): a lean, human-proportioned hero in a red and blue suit, own design.
Axes: x right, z up, the camera looks along +y. One pose is a dict (see REST); a clip is a function of 0..1 -> pose.
"""
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

args = sys.argv[sys.argv.index("--") + 1:]
OUT, ONLY, STEP = Path(args[0]), args[1].split(",") if len(args) > 1 and args[1] else None, int(args[2]) if len(args) > 2 else 1
TAU, sin, cos, pi = math.tau, math.sin, math.cos, math.pi
RED, BLUE, LENS, INK = (0.52, 0.004, 0.010, 1), (0.010, 0.040, 0.27, 1), (0.42, 0.62, 0.95, 1), (0.008, 0.006, 0.02, 1)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene


# -- materials ---------------------------------------------------------------------------------------------------------
def material(name, color, rough=0.45, emit=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = color
    b.inputs["Roughness"].default_value = rough
    if emit:
        b.inputs["Emission Color"].default_value = color
        b.inputs["Emission Strength"].default_value = emit
    return m


def suit_material(name, polar=None):
    """The suit's cloth. Red with dark web lines where the mesh's "red" attribute is above 0, plain blue below it, and a dark seam
    between. The lines follow the "web" UV map; the mask (polar = spokes, rings) has them meet between the eyes instead."""
    m = material(name, RED, 0.42)
    t, links = m.node_tree, m.node_tree.links

    def op(kind, a, b=None, c=None):
        n = t.nodes.new("ShaderNodeMath")
        n.operation = kind
        for i, v in enumerate((a, b, c)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                links.new(v, n.inputs[i])
        return n.outputs[0]

    def mix(factor, a, b):
        n = t.nodes.new("ShaderNodeMix")
        n.data_type = "RGBA"
        links.new(factor, n.inputs["Factor"])
        for socket, v in ((n.inputs[6], a), (n.inputs[7], b)):
            if isinstance(v, tuple):
                socket.default_value = v
            else:
                links.new(v, socket)
        return n.outputs[2]

    sep = t.nodes.new("ShaderNodeSeparateXYZ")
    if polar:
        co = t.nodes.new("ShaderNodeTexCoord")
        norm = t.nodes.new("ShaderNodeVectorMath")
        norm.operation = "NORMALIZE"
        links.new(co.outputs["Object"], norm.inputs[0])
        links.new(norm.outputs[0], sep.inputs[0])
        x, y, z = sep.outputs
        phi = op("ARCCOSINE", op("MULTIPLY", y, -1.0))
        spoke = op("ABSOLUTE", op("SINE", op("MULTIPLY", op("ARCTAN2", x, op("ADD", z, 0.05)), polar[0] / 2)))
        on_spoke = op("LESS_THAN", op("MULTIPLY", spoke, op("SINE", phi)), 0.13)
        v = op("MULTIPLY", phi, polar[1] / pi * 2)
    else:
        uv = t.nodes.new("ShaderNodeUVMap")
        uv.uv_map = "web"
        links.new(uv.outputs[0], sep.inputs[0])
        spoke = op("ABSOLUTE", op("SINE", op("MULTIPLY", sep.outputs[0], pi)))
        on_spoke = op("LESS_THAN", spoke, 0.17)
        v = sep.outputs[1]
    on_ring = op("LESS_THAN", op("FRACT", op("ADD", v, op("MULTIPLY", spoke, 0.3))), 0.13)
    color = mix(op("MAXIMUM", on_spoke, on_ring), RED, INK)
    if not polar:
        red = t.nodes.new("ShaderNodeAttribute")
        red.attribute_name = "red"
        color = mix(op("GREATER_THAN", red.outputs["Fac"], 0.0), BLUE, color)
        color = mix(op("LESS_THAN", op("ABSOLUTE", red.outputs["Fac"]), 0.009), color, INK)
    links.new(color, t.nodes["Principled BSDF"].inputs["Base Color"])
    return m


M_MASK, M_SUIT = suit_material("mask", (14, 5.5)), suit_material("suit")
M_RED, M_INK, M_LENS = material("red", RED, 0.42), material("ink", INK, 0.35), material("lens", LENS, 0.25, 0.25)
M_SILK = material("silk", (0.55, 0.70, 1, 1), 0.6, 0.35)
M_SENSE = material("sense", (1.0, 0.62, 0.10, 1), 0.6, 0.9)


# -- parts ---------------------------------------------------------------------------------------------------------------
def empty(name, parent=None):
    o = bpy.data.objects.new(name, None)
    scene.collection.objects.link(o)
    o.parent = parent
    return o


def skin(name, mat, rows, parent, web=(8, 10), red=None):
    """A closed tube of cloth through rows of points; `red(row, column)` marks the red parts."""
    n, seg = len(rows), len(rows[0])
    me = bpy.data.meshes.new(name)
    me.from_pydata([p for r in rows for p in r], [], [(i * seg + j, i * seg + (j + 1) % seg, (i + 1) * seg + (j + 1) % seg, (i + 1) * seg + j)
                                                      for i in range(n - 1) for j in range(seg)])
    me.materials.append(mat)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    uv = me.uv_layers.new(name="web").data
    for p in me.polygons:
        i, j = divmod(p.index, seg)
        for k, (di, dj) in zip(p.loop_indices, ((0, 0), (0, 1), (1, 1), (1, 0))):
            uv[k].uv = ((j + dj) / seg * web[0], (i + di) / (n - 1) * web[1])
    if red:
        me.attributes.new("red", "FLOAT", "POINT").data.foreach_set("value", [red(i, j) for i in range(n) for j in range(seg)])
    o = bpy.data.objects.new(name, me)
    scene.collection.objects.link(o)
    o.parent = parent
    return o


def ball(name, mat, scale, parent):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, radius=1)
    o = bpy.context.object
    o.name, o.parent, o.scale = name, parent, scale
    o.data.materials.append(mat)
    for p in o.data.polygons:
        p.use_smooth = True
    return o


def tube(name, mat, radius, parent):
    c = bpy.data.curves.new(name, "CURVE")
    c.dimensions, c.bevel_depth, c.bevel_resolution, c.use_fill_caps, c.resolution_u = "3D", radius, 5, True, 10
    s = c.splines.new("NURBS")
    s.points.add(2)
    s.order_u, s.use_endpoint_u = 3, True
    c.materials.append(mat)
    o = bpy.data.objects.new(name, c)
    scene.collection.objects.link(o)
    o.parent = parent
    return o


def bend(o, a, b, c, taper=(1, 1, 1)):
    for p, v, r in zip(o.data.splines[0].points, (a, b, c), taper):
        p.co, p.radius = (*v, 1), r


def smooth(points, t):
    """The value at t on a soft line through (t, value) points."""
    for (t0, a), (t1, b) in zip(points, points[1:]):
        if t <= t1:
            k = max(0.0, (t - t0) / (t1 - t0))
            return a + (b - a) * k * k * (3 - 2 * k)
    return points[-1][1]


PIVOT = 1.3  # the root turns about the middle of the body
root = empty("root")
body = empty("body", root)  # everything but the head: it grows out of the neck

# the torso: rings from the hips to the neck, laid along a bending spine every frame
LEN, SEG = 0.92, 72
HIGH = [-0.10 + 1.18 * i / 63 for i in range(64)]
WIDE = ((-0.10, 0.07), (0.05, 0.225), (0.26, 0.172), (0.44, 0.225), (0.66, 0.315), (0.80, 0.325), (0.90, 0.20), (0.98, 0.115), (1.08, 0.105))
DEEP = ((-0.10, 0.07), (0.05, 0.16), (0.26, 0.125), (0.44, 0.15), (0.66, 0.19), (0.80, 0.165), (0.90, 0.12), (0.98, 0.095), (1.08, 0.09))


def ring(h):
    out = []
    for j in range(SEG):
        a = j / SEG * TAU
        x, y = smooth(WIDE, h) * sin(a), -smooth(DEEP, h) * cos(a)
        if y < 0:  # chest and stomach muscles
            y -= 0.045 * math.exp(-((abs(x) - 0.13) / 0.09) ** 2 - ((h - 0.67) / 0.09) ** 2)
            y -= 0.014 * math.exp(-((abs(x) - 0.055) / 0.04) ** 2) * (h < 0.56) * (h > 0.24) * abs(sin((h - 0.24) * 30))
        out.append((x, y))
    return out


RINGS = [ring(h) for h in HIGH]


def torso_red(i, j):  # shoulders and chest, narrowing to the belt; the sides and hips are blue
    h, x = HIGH[i], abs(RINGS[i][j][0])
    panel = smooth(((0.24, 0.085), (0.50, 0.135), (0.68, 0.23), (0.76, 0.5)), h) - x
    return max(min(panel, h - 0.24), 0.032 - abs(h - 0.24))


torso = skin("torso", M_SUIT, [[(x, y, h) for x, y in r] for h, r in zip(HIGH, RINGS)], body, (14, 13), torso_red)


def spine(h, curve, twist):
    """Where height h of the torso is, and how it is turned there (pelvis space); curve > 0 bends forwards."""
    a, k = curve * h / LEN, curve / LEN
    at = Vector((0, -(1 - cos(a)) / k, sin(a) / k)) if abs(curve) > 1e-4 else Vector((0, 0, h))
    return Matrix.Translation(at) @ Matrix.Rotation(a, 4, "X") @ Matrix.Rotation(twist * h / LEN, 4, "Z")


def limb(name, length, profile, red, web):
    """One bone's flesh, along +z from 0 to its length, round at both ends so two of them meet as a joint."""
    r0, r1 = profile[0][1], profile[-1][1]
    zr = [(-r0 * cos(a), max(r0 * sin(a), 0.001)) for a in (k / 8 * pi / 2 for k in range(8))]
    zr += [(length * k / 28, smooth(profile, k / 28)) for k in range(29)]
    zr += [(length + r1 * sin(a), max(r1 * cos(a), 0.001)) for a in (k / 8 * pi / 2 for k in range(1, 9))]
    rows = [[(r * sin(j / 32 * TAU), -r * cos(j / 32 * TAU), z) for j in range(32)] for z, r in zr]
    return skin(name, M_SUIT, rows, body, web, lambda i, j: red(zr[i][0] / length) * length)


def hand(side):
    h = empty(f"hand{side}", body)
    palm = ball("palm", M_RED, (0.062, 0.034, 0.075), h)
    palm.location = (0, 0, 0.055)
    return h, [tube(f"finger{side}{i}", M_RED, 0.0235, h) for i in range(5)]


UPPER, FORE, THIGH, SHIN = 0.43, 0.41, 0.60, 0.60
ARMS = {s: (limb("upper", UPPER, ((0, 0.115), (0.4, 0.106), (1, 0.074)), lambda t: 0.22 - t, (9, 7)),
            limb("fore", FORE, ((0, 0.074), (0.3, 0.09), (1, 0.053)), lambda t: t - 0.30, (8, 8)), hand(s)) for s in (-1, 1)}
LEGS = {s: (limb("thigh", THIGH, ((0, 0.145), (0.3, 0.155), (1, 0.094)), lambda t: -1, (9, 8)),
            limb("shin", SHIN, ((0, 0.094), (0.3, 0.11), (1, 0.058)), lambda t: t - 0.26, (9, 9)), empty(f"foot{s}", body)) for s in (-1, 1)}
for s in (-1, 1):
    sole = ball("sole", M_RED, (0.074, 0.165, 0.055), LEGS[s][2])
    sole.location = (0, -0.095, -0.03)

neck = empty("neck", root)


def head_point(n):
    """The mask's surface in direction n: an egg, narrow at the chin."""
    k = max(0.0, -n.z)
    return Vector((n.x * 0.245 * (1 - 0.30 * k ** 1.4), n.y * 0.262 * (1 - 0.12 * k), n.z * (0.30 if n.z > 0 else 0.335)))


HEAD_AT = Vector((0, -0.04, 0.215))
head = skin("head", M_MASK, [[head_point(Vector((sin(a) * sin(j / 64 * TAU), -sin(a) * cos(j / 64 * TAU), -cos(a)))) for j in range(64)]
                             for a in (max(0.004, min(pi - 0.004, i / 40 * pi)) for i in range(41))], neck)
head.location = HEAD_AT


def eye(side, grow, lift, mat, name):
    """A lens laid on the mask: a leaf shape, pointed towards the nose, with a "blink" shape key that narrows it."""
    rings, seg = 10, 48

    def place(k, a, blink):
        u, v = 0.38 * cos(a), 0.29 * sin(a) * (0.72 + 0.28 * cos(a)) * (1 - 0.86 * blink)
        u, v = k * u * grow, k * v * (grow + (0.10 if blink else 0))
        r = 0.42
        u, v = u * cos(r) - v * sin(r), u * sin(r) + v * cos(r)
        lon, lat = side * (0.50 + u), 0.0 + v
        return head_point(Vector((sin(lon) * cos(lat), -cos(lon) * cos(lat), sin(lat)))) * lift

    def points(blink):
        return [place(0, 0, blink)] + [place(k / rings, i / seg * TAU, blink) for k in range(1, rings + 1) for i in range(seg)]

    faces = [(0, 1 + i, 1 + (i + 1) % seg) for i in range(seg)]
    for k in range(rings - 1):
        a, b = 1 + k * seg, 1 + (k + 1) * seg
        faces += [(a + i, b + i, b + (i + 1) % seg, a + (i + 1) % seg) for i in range(seg)]
    if side < 0:
        faces = [f[::-1] for f in faces]
    me = bpy.data.meshes.new(name)
    me.from_pydata(points(0), [], faces)
    me.materials.append(mat)
    for p in me.polygons:
        p.use_smooth = True
    o = bpy.data.objects.new(name, me)
    scene.collection.objects.link(o)
    o.parent, o.location = neck, HEAD_AT
    o.shape_key_add(name="open")
    key = o.shape_key_add(name="blink")
    for d, p in zip(key.data, points(1)):
        d.co = p
    return key


BLINKS = [eye(s, g, l, m, f"{n}{s}") for s in (-1, 1) for g, l, m, n in ((1.24, 1.012, M_INK, "rim"), (1.0, 1.03, M_LENS, "lens"))]

# the chest mark: a small spider, its own shape
mark = empty("mark", body)
ball("mark_body", M_INK, (0.026, 0.014, 0.05), mark)
for s in (-1, 1):
    for i, (dz, reach) in enumerate(((0.13, 0.085), (0.05, 0.12), (-0.05, 0.12), (-0.15, 0.085))):
        bend(tube(f"mark_leg{s}{i}", M_INK, 0.009, mark), (0, 0, dz * 0.2), (s * reach * 0.7, -0.008, dz * 0.75), (s * reach, 0.0, dz))

SILK = {k: tube(f"silk_{k}", M_SILK, 0.017, None) for k in ("line", "left", "right")}

# his spider-sense: jagged lines standing out from the head
sense = empty("sense")
for i in range(5):
    a = (i - 2) * 0.60
    o = tube(f"sense{i}", M_SENSE, 0.032, sense)
    s = o.data.splines
    s.remove(s[0])
    line = s.new("POLY")
    line.points.add(4)
    for k, p in enumerate(line.points):
        r, side = 0.40 + 0.07 * k, (0, 0.06, -0.06, 0.06, 0)[k]
        p.co, p.radius = (sin(a) * r + cos(a) * side, 0, cos(a) * r - sin(a) * side, 1), 1.25 - 0.2 * k

# -- poses ---------------------------------------------------------------------------------------------------------------
# Everything is in the root's space: where the hips, hands (wrists) and feet (ankles) are; elbows and knees follow, bending
# towards elbow_*/knee_*. palm_* = the way a palm faces, point_* = where the hand points (None: on from the forearm).
OPEN, LOOSE, FIST, THWIP = (0.05,) * 5, (0.35, 0.42, 0.5, 0.55, 0.3), (1, 1, 1, 1, 0.8), (0, 1, 1, 0, 0)
REST = dict(at=(0, 0, 0), roll=0.0, yaw=0.0, hips=(0, 0, 1.24), lean=0.0, tip=0.0, curve=0.0, twist=0.0, head=(0, 0, 0), blink=0.0,
            hand_l=(-0.55, -0.1, 1.2), hand_r=(0.55, -0.1, 1.2), elbow_l=(-1, 0.6, -0.3), elbow_r=(1, 0.6, -0.3),
            palm_l=(1, -0.3, 0), palm_r=(-1, -0.3, 0), point_l=None, point_r=None, grip_l=LOOSE, grip_r=LOOSE,
            foot_l=(-0.2, 0, 0.09), foot_r=(0.2, 0, 0.09), knee_l=(-0.3, -1, 0), knee_r=(0.3, -1, 0), toe_l=(-0.3, -1, 0), toe_r=(0.3, -1, 0),
            line=None, left=0.0, right=0.0, sense=0.0,
            grow=1.0, view=(1.66, 0, 0.77))  # grow: 0 = only the head, filling the picture; view: the picture's width, x and z of its middle


def frame(along, towards):
    """A turn whose z runs along one direction and whose -y faces the other as nearly as it can."""
    z = Vector(along).normalized()
    y = -Vector(towards)
    y = y - z * y.dot(z)
    y = y.normalized() if y.length > 1e-4 else z.orthogonal().normalized()
    return Matrix((y.cross(z), y, z)).transposed().to_4x4()


def reach(bones, start, target, pole, l1, l2):
    """Two bones from start to target, the joint pushed towards the pole; returns the wrist or ankle and the last bone's direction."""
    way = target - start
    d = max(abs(l1 - l2) + 0.02, min(way.length, (l1 + l2) * 0.995))
    way.normalize()
    a = (l1 * l1 - l2 * l2 + d * d) / (2 * d)
    side = Vector(pole) - way * Vector(pole).dot(way)
    joint = start + way * a + side.normalized() * math.sqrt(max(0.0, l1 * l1 - a * a))
    end = start + way * d
    for o, p, q in ((bones[0], start, joint), (bones[1], joint, end)):
        o.matrix_local = Matrix.Translation(p) @ frame(q - p, (0, -1, 0.01))
    return end, (end - joint).normalized()


def fingers(tubes, side, grip):
    for i, (f, c) in enumerate(zip(tubes, grip)):
        if i < 4:
            x, size = side * (0.045 - 0.03 * i), (0.115, 0.125, 0.115, 0.09)[i]
            base, fan = Vector((x, 0, 0.115 - 0.008 * abs(i - 1))), x * 2.2 * (1 - c)
        else:  # the thumb
            base, fan, size = Vector((side * 0.05, -0.012, 0.04)), side * 0.95 * (1 - 0.6 * c), 0.10
        a, b = c * 1.5, c * 3.0
        mid = base + Vector((sin(fan) * cos(a), -sin(a), cos(fan) * cos(a))) * size * 0.55
        bend(f, base - Vector((0, 0, 0.03)), mid, mid + Vector((sin(fan) * cos(b), -sin(b), cos(fan) * cos(b))) * size * 0.55, (1.05, 1, 0.8))


def pose(**kw):
    p = {**REST, **kw}
    off = Vector((0, 0, -PIVOT))
    root.location = Vector(p["at"]) - off
    root.rotation_euler = (0, p["roll"], p["yaw"])
    pelvis = Matrix.Translation(Vector(p["hips"]) + off) @ Matrix.Rotation(p["tip"], 4, "Y") @ Matrix.Rotation(p["lean"], 4, "X")
    back = [pelvis @ spine(h, p["curve"], p["twist"]) for h in HIGH]
    torso.data.vertices.foreach_set("co", [c for m, r in zip(back, RINGS) for x, y in r for c in m @ Vector((x, y, 0))])
    torso.data.update()
    mark.matrix_local = pelvis @ spine(0.64, p["curve"], p["twist"]) @ Matrix.Translation((0, -0.198, 0))
    neck.location = (pelvis @ spine(1.0, p["curve"], p["twist"])).translation
    neck.rotation_euler = (p["head"][0], p["head"][2], p["head"][1])
    for key in BLINKS:
        key.value = max(0.0, min(1.0, p["blink"]))
    chest = pelvis @ spine(0.79, p["curve"], p["twist"])
    wrists = {}
    for s, side in ((-1, "l"), (1, "r")):
        upper, fore, (palm, tubes) = ARMS[s]
        end, way = reach((upper, fore), chest @ Vector((s * 0.315, 0, 0)), Vector(p["hand_" + side]) + off, p["elbow_" + side], UPPER, FORE)
        palm.matrix_local = Matrix.Translation(end) @ frame(p["point_" + side] or way, p["palm_" + side])
        fingers(tubes, -s, p["grip_" + side])
        wrists[side] = end
        end, way = reach(LEGS[s], pelvis @ Vector((s * 0.125, 0, 0.03)), Vector(p["foot_" + side]) + off, p["knee_" + side], THIGH, SHIN)
        toe = Vector(p["toe_" + side])
        LEGS[s][2].matrix_local = Matrix.Translation(end) @ frame(toe.cross(Vector((0, 0, 1)).cross(toe)), toe)
    grow = max(0.0, p["grow"])
    body.matrix_local = Matrix.Translation(neck.location) @ Matrix.Scale(max(grow, 0.001), 4) @ Matrix.Translation(-neck.location)
    for o in body.children_recursive:
        o.hide_render = grow < 0.02
    bpy.context.view_layer.update()
    face, k = neck.matrix_world @ HEAD_AT, grow
    wide, x, z = p["view"]  # as he grows the camera backs off, so he always takes the same room
    wide, x, z, tilt = 0.70 * (wide / 0.70) ** k, face.x + (x - face.x) * k, face.z - 0.015 + (z - face.z + 0.015) * k, 0.05 * k
    cam.location, cam.rotation_euler, cam.data.ortho_scale = (x, -11, z + 11 * math.tan(tilt)), (pi / 2 - tilt, 0, 0), wide
    sense.location, sense.scale = face - Vector((0, 0.1, 0)), (max(0.01, p["sense"]),) * 3
    for o in sense.children:
        o.hide_render = p["sense"] < 0.05
    for name, o in SILK.items():
        amount = p[name]
        o.hide_render = not amount
        if not amount:
            continue
        if name == "line":  # the thread it hangs from
            a = root.matrix_world @ (Vector(amount) + off)
            b = Vector((a.x * 0.6, a.y, 6))
        else:
            side, s = name[0], -1 if name == "left" else 1
            a = root.matrix_world @ wrists[side]
            b = a + Vector((s * 3.0, -0.2, 1.3)) * amount
        bend(o, a, (a + b) / 2 + Vector((0, 0, -0.05)), b)


def blinks(t, *at, width=0.05):
    return max((max(0.0, 1 - abs(t - a) / width) for a in at), default=0.0)


def swing(t, n=1, phase=0.0):
    return sin((t * n + phase) * TAU)


# on its toes, knees wide: the perch most acts start from
PERCH = dict(hips=(0, 0.20, 0.40), lean=0.62, curve=0.55, foot_l=(-0.40, -0.10, 0.10), foot_r=(0.40, -0.10, 0.10), knee_l=(-0.75, -0.5, 1.2),
             knee_r=(0.75, -0.5, 1.2), toe_l=(-0.7, -1, -0.15), toe_r=(0.7, -1, -0.15))


def idle(t):  # perched, one hand on the ground; breathes, looks around, blinks
    b = swing(t, 2)
    look = 0.5 * (max(0, sin(t * TAU)) ** 2 - max(0, -sin(t * TAU)) ** 2)
    return dict(PERCH, yaw=0.30, hips=(0, 0.20, 0.40 + 0.012 * b), curve=0.55 + 0.03 * b, twist=0.10 * swing(t), head=(0.03 * b, look - 0.25, 0.08 * swing(t)),
                hand_l=(-0.06, -0.50, 0.12), elbow_l=(-1, 0.3, 0.2), palm_l=(0, 0, -1), point_l=(-0.2, -1, -0.25), grip_l=(0.1, 0.1, 0.1, 0.1, 0),
                hand_r=(0.60, -0.40, 0.88), elbow_r=(1, 0.6, 0.1), palm_r=(0, 0.1, -1), point_r=(0.1, -1, -0.5), grip_r=LOOSE,
                blink=blinks(t, 0.27, 0.77, 0.86, width=0.035))


def face(t):  # at rest: only his mask; it looks about and blinks
    return dict(idle(0), grow=0.0, head=(0.05 * swing(t), -0.30 + 0.30 * swing(t), 0.07 * swing(t, 1, 0.2)), blink=blinks(t, 0.30, 0.80, width=0.06))


def grow(t):  # the body springs out from behind the mask, arms first, and lands on the perch
    k = min(1.0, t * 24 / 23)  # its last frame is idle's first
    e = min(1.0, k / 0.72)
    g = e * e * (3 - 2 * e) + 0.06 * sin(pi * max(0.0, (k - 0.5) / 0.5))  # overshoots a little
    p, wide = idle(0), max(0.0, 1 - k) ** 1.5
    for side, s in (("l", -1), ("r", 1)):
        p["hand_" + side] = Vector(p["hand_" + side]).lerp(Vector((s * 0.70, -0.3, 1.50)), wide)
    h = p["head"]
    return dict(p, grow=g, head=(h[0] * k, -0.30 + (h[1] + 0.30) * k, h[2] * k), blink=0.5 * sin(k * pi))


def hover(t):  # his spider-sense goes off: head up, one hand on the ground, the other ready to shoot (the warp behind him: pack.py)
    b, buzz = swing(t, 2), 0.02 * swing(t, 6)
    return dict(PERCH, yaw=0.10, hips=(0, 0.18, 0.40 + 0.015 * b), lean=0.58, curve=0.42, twist=0.12, head=(-0.10 + buzz, -0.10 + 0.10 * swing(t), 0.10 * swing(t) + buzz),
                hand_l=(-0.12, -0.50, 0.12), elbow_l=(-1, 0.3, 0.2), palm_l=(0, 0, -1), point_l=(-0.2, -1, -0.25), grip_l=(0.1, 0.1, 0.1, 0.1, 0),
                hand_r=(0.74, -0.42, 1.10 + 0.03 * b), elbow_r=(1, 0.5, -0.3), palm_r=(0, 0, 1), point_r=(0.35, -0.6, 0.45), grip_r=THWIP,
                sense=0.95 + 0.14 * swing(t, 3), blink=0.12, view=(2.04, 0, 0.93))


def listen(t):  # a hand behind the ear, leaning in, lenses wide
    b = swing(t)
    return dict(PERCH, yaw=-0.15, hips=(-0.04, 0.16, 0.46), lean=0.45, curve=0.45, tip=0.10 + 0.02 * b, head=(0.02, -0.18, 0.20 + 0.04 * b),
                hand_r=(0.42, -0.42, 1.34 + 0.02 * b), elbow_r=(1, 0.1, -0.5), palm_r=(-0.7, -0.9, 0), point_r=(-0.25, 0.1, 1), grip_r=(0.15, 0.15, 0.15, 0.15, 0),
                hand_l=(-0.62, -0.40, 0.88), elbow_l=(-1, 0.6, 0.1), palm_l=(0, 0.1, -1), point_l=(-0.1, -1, -0.4), view=(1.76, 0, 0.82))


def think(t):  # chin in hand: the elbow on the knee, a finger tapping the jaw, looking up at the idea
    slow, tap = swing(t), max(0, swing(t, 5)) * (0.3 < t < 0.72)
    return dict(PERCH, yaw=-0.12, hips=(0, 0.16, 0.45 + 0.01 * swing(t, 2)), lean=0.62, curve=0.50, tip=0.05, head=(-0.02 + 0.05 * slow, 0.05 + 0.18 * slow, 0.20 + 0.05 * slow),
                hand_r=(0.25, -0.84, 0.86), elbow_r=(0.9, -0.2, -1), palm_r=(-0.3, 1, 0.2), point_r=(-0.30, 0.15, 1), grip_r=(0.12 + 0.35 * tap, 0.85, 0.95, 1, 0.1),
                hand_l=(0.14, -0.62, 0.52), elbow_l=(-1, -0.2, -0.3), palm_l=(0, 0.5, 1), point_l=(1, -0.1, 0.1), grip_l=LOOSE, view=(1.68, 0, 0.78),
                blink=max(0.38 + 0.2 * slow, blinks(t, 0.12, 0.85, width=0.04)))


def work(t):  # shooting webs left and right
    l, r = max(0, sin(t * TAU)) ** 0.6, max(0, -sin(t * TAU)) ** 0.6
    return dict(PERCH, hips=(0.05 * (l - r), 0.18, 0.42), tip=0.14 * (r - l), twist=0.35 * (r - l), head=(0, 0.45 * (r - l), 0), blink=0.3,
                hand_l=(-0.42 - 0.40 * l, -0.48 + 0.15 * l, 0.92 + 0.45 * l), elbow_l=(-1, 0.4, -0.6), palm_l=(0, 0, 1), grip_l=THWIP if l > 0.2 else FIST,
                hand_r=(0.42 + 0.40 * r, -0.48 + 0.15 * r, 0.92 + 0.45 * r), elbow_r=(1, 0.4, -0.6), palm_r=(0, 0, 1), grip_r=THWIP if r > 0.2 else FIST,
                left=l * (l > 0.35), right=r * (r > 0.35), view=(1.96, 0, 0.90))


def talk(t):  # explaining with its hands
    a, b = swing(t), swing(t, 2)
    return dict(PERCH, hips=(0, 0.16, 0.48 + 0.015 * b), lean=0.38, curve=0.4, tip=0.05 * a, head=(0.06 * b, 0.16 * a, 0.08 * a),
                hand_l=(-0.68, -0.52, 1.10 + 0.16 * a), elbow_l=(-1, 0.5, -0.8), palm_l=(0.5, -0.5, 1), point_l=(-0.6, -0.4, 0.5), grip_l=(0.1, 0.2, 0.25, 0.3, 0),
                hand_r=(0.68, -0.52, 1.10 - 0.16 * a), elbow_r=(1, 0.5, -0.8), palm_r=(-0.5, -0.5, 1), point_r=(0.6, -0.4, 0.5), grip_r=(0.1, 0.2, 0.25, 0.3, 0),
                blink=0.22 * (0.5 + 0.5 * swing(t, 3)), view=(1.94, 0, 0.90))


def alert(t):  # both arms up, hopping: it needs you
    h, w = abs(swing(t, 1)), swing(t, 2)
    up = dict(palm_l=(0, -1, 0), palm_r=(0, -1, 0), grip_l=OPEN, grip_r=OPEN, elbow_l=(-1, 0, -0.6), elbow_r=(1, 0, -0.6))
    return dict(PERCH, **up, hips=(0, 0.08, 0.56 + 0.22 * h), lean=0.22, curve=0.12, head=(-0.02, 0, 0.06 * w),
                foot_l=(-0.42, -0.02, 0.10 + 0.16 * h), foot_r=(0.42, -0.02, 0.10 + 0.16 * h),
                hand_l=(-0.72 - 0.07 * w, -0.2, 1.84 + 0.18 * h), hand_r=(0.72 - 0.07 * w, -0.2, 1.84 + 0.18 * h), view=(2.52, 0, 1.18))


def oops(t):  # sitting slumped, shaking its head
    return dict(hips=(0, 0.2, 0.17), lean=0.25, curve=0.75, head=(0.38, 0.22 * swing(t, 2), 0.08 * swing(t)), blink=0.55,
                foot_l=(-0.42, -0.62, 0.09), foot_r=(0.42, -0.62, 0.09), knee_l=(-0.6, -0.2, 1), knee_r=(0.6, -0.2, 1),
                hand_l=(-0.42, -0.62, 0.52), hand_r=(0.42, -0.62, 0.52), elbow_l=(-1, 0.3, 0), elbow_r=(1, 0.3, 0),
                palm_l=(0, 0, -1), palm_r=(0, 0, -1), point_l=(0.2, -0.5, -1), point_r=(-0.2, -0.5, -1), view=(1.72, 0, 0.78))


CLIPS = {"face": (face, 36), "grow": (grow, 24), "idle": (idle, 48), "hover": (hover, 24), "listen": (listen, 24), "think": (think, 40), "work": (work, 24), "talk": (talk, 24),
         "alert": (alert, 20), "oops": (oops, 24)}

# -- camera, light, render -----------------------------------------------------------------------------------------------
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
scene.collection.objects.link(cam)
scene.camera, cam.data.type = cam, "ORTHO"


def light(loc, power, size, color=(1, 1, 1)):
    d = bpy.data.lights.new("l", "AREA")
    d.energy, d.size, d.color = power, size, color
    o = bpy.data.objects.new("l", d)
    scene.collection.objects.link(o)
    o.location = loc
    o.rotation_euler = (Vector((0, 0, 1.4)) - o.location).to_track_quat("-Z", "Y").to_euler()


light((-3.5, -5, 5.5), 430, 2.5)
light((4.5, -3, 2.0), 170, 3, (0.80, 0.88, 1))
light((2.5, 4, 4.0), 620, 2, (0.55, 0.72, 1))  # the rims: they keep the blue readable on a dark desktop
light((-3, 4, 2.0), 420, 2, (0.55, 0.72, 1))
scene.world = bpy.data.worlds.new("w")
scene.world.use_nodes = True
scene.world.node_tree.nodes["Background"].inputs[0].default_value = (0.86, 0.92, 1, 1)
scene.world.node_tree.nodes["Background"].inputs[1].default_value = 0.55
scene.render.engine = "BLENDER_EEVEE"
scene.eevee.taa_render_samples = 24
scene.render.film_transparent = True
scene.render.resolution_x = scene.render.resolution_y = 320
scene.view_settings.view_transform = "Standard"
scene.render.image_settings.file_format, scene.render.image_settings.color_mode = "PNG", "RGBA"

OUT.mkdir(parents=True, exist_ok=True)
for name, (clip, n) in CLIPS.items():
    if ONLY and name not in ONLY:
        continue
    for i in range(0, n, STEP):
        pose(**clip(i / n))
        scene.render.filepath = str(OUT / f"{name}_{i:03d}.png")
        bpy.ops.render.render(write_still=True)
print("SPIDEYY DONE")
