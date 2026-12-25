"""Builds and animates Spideyy, the assistant's 3D character, and renders its clips.

    blender -b -P art/spideyy.py -- <out dir> [clip,clip] [every nth frame]
    python art/pack.py <out dir>        # frames -> the strips the icon and the window play

Everything is made here from primitives (no .blend to keep in step). An own design: a red mask with web lines, white suit.
Axes: x right, z up, the camera looks along +y. One pose is a dict (see REST); a clip is a function of 0..1 -> pose.
"""
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
OUT, ONLY, STEP = Path(args[0]), args[1].split(",") if len(args) > 1 and args[1] else None, int(args[2]) if len(args) > 2 else 1
TAU, sin, cos, pi = math.tau, math.sin, math.cos, math.pi
RED, DARK, WHITE, INK = (0.78, 0.012, 0.022, 1), (0.22, 0.0, 0.008, 1), (0.93, 0.93, 0.95, 1), (0.012, 0.008, 0.02, 1)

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


def web_material(name, spokes, rings, width):
    """Red with dark web lines: spokes meeting at the face's centre, and rings sagging between them."""
    m = material(name, RED, 0.38)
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

    co = t.nodes.new("ShaderNodeTexCoord")
    norm = t.nodes.new("ShaderNodeVectorMath")
    norm.operation = "NORMALIZE"
    links.new(co.outputs["Object"], norm.inputs[0])
    sep = t.nodes.new("ShaderNodeSeparateXYZ")
    links.new(norm.outputs[0], sep.inputs[0])
    x, y, z = sep.outputs
    theta = op("ARCTAN2", x, op("ADD", z, 0.08))
    phi = op("ARCCOSINE", op("MULTIPLY", y, -1.0))
    spoke = op("ABSOLUTE", op("SINE", op("MULTIPLY", theta, spokes / 2)))
    on_spoke = op("LESS_THAN", op("MULTIPLY", spoke, op("SINE", phi)), width * spokes / 2)
    ring = op("FRACT", op("ADD", op("MULTIPLY", phi, rings / pi * 2), op("MULTIPLY", spoke, 0.28)))
    on_ring = op("LESS_THAN", ring, width * rings * 0.95)
    mix = t.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    links.new(op("MAXIMUM", on_spoke, on_ring), mix.inputs["Factor"])
    mix.inputs[6].default_value, mix.inputs[7].default_value = RED, DARK
    links.new(mix.outputs[2], t.nodes["Principled BSDF"].inputs["Base Color"])
    return m


M_WEB = web_material("mask", 12, 4.5, 0.026)
M_BODY = web_material("body", 10, 3.5, 0.04)
M_RED, M_WHITE = material("red", RED), material("white", WHITE, 0.5)
M_INK, M_LENS = material("ink", INK, 0.35), material("lens", (1, 1, 1, 1), 0.2, 0.55)
M_SILK = material("silk", (1, 1, 1, 1), 0.6, 0.6)


# -- parts ---------------------------------------------------------------------------------------------------------------
def empty(name, parent=None):
    o = bpy.data.objects.new(name, None)
    scene.collection.objects.link(o)
    o.parent = parent
    return o


def ball(name, mat, scale, parent, loc=(0, 0, 0)):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=32, radius=1)
    o = bpy.context.object
    o.name, o.parent, o.location, o.scale = name, parent, loc, scale
    o.data.materials.append(mat)
    for p in o.data.polygons:
        p.use_smooth = True
    return o


def tube(name, mat, radius, parent):
    c = bpy.data.curves.new(name, "CURVE")
    c.dimensions, c.bevel_depth, c.bevel_resolution, c.use_fill_caps, c.resolution_u = "3D", radius, 8, True, 16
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


root = empty("root")
torso = ball("torso", M_BODY, (0.5, 0.4, 0.56), root, (0, 0, 1.0))
belt = ball("belt", M_RED, (0.44, 0.36, 0.3), root, (0, 0, 0.72))
neck = empty("neck", root)
HEAD_R = Vector((0.98, 0.9, 0.92))
head = ball("head", M_WEB, HEAD_R, neck, (0, 0, 0.72))


def eye(side, grow, lift, mat, name):
    """A lens laid on the mask: a leaf shape, pointed towards the nose, with a "blink" shape key that narrows it."""
    rings, seg = 10, 48

    def place(k, a, blink):
        u, v = 0.37 * cos(a), 0.36 * sin(a) * (0.76 + 0.24 * cos(a)) * (1 - 0.86 * blink)
        u, v = k * u * grow, k * v * (grow + (0.10 if blink else 0))
        r = 0.34
        u, v = u * cos(r) - v * sin(r), u * sin(r) + v * cos(r)
        lon, lat = side * (0.49 + u), 0.0 + v
        n = Vector((sin(lon) * cos(lat), -cos(lon) * cos(lat), sin(lat)))
        return Vector((n.x * HEAD_R.x, n.y * HEAD_R.y, n.z * HEAD_R.z)) * lift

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
    o.parent, o.location = neck, (0, 0, 0.72)
    o.shape_key_add(name="open")
    key = o.shape_key_add(name="blink")
    for d, p in zip(key.data, points(1)):
        d.co = p
    return key


BLINKS = [eye(s, g, l, m, f"{n}{s}") for s in (-1, 1) for g, l, m, n in ((1.27, 1.012, M_INK, "rim"), (1.0, 1.026, M_LENS, "lens"))]

# the chest mark: a small spider, its own shape
mark = empty("mark", root)
ball("mark_body", M_INK, (0.075, 0.03, 0.11), mark, (0, -0.415, 1.02))
for s in (-1, 1):
    for i, (dz, reach) in enumerate(((0.17, 0.2), (0.07, 0.25), (-0.06, 0.25), (-0.18, 0.2))):
        leg = tube(f"mark_leg{s}{i}", M_INK, 0.018, mark)
        bend(leg, (0, -0.41, 1.02 + dz * 0.2), (s * reach * 0.6, -0.42, 1.02 + dz * 1.3), (s * reach, -0.36, 1.02 + dz * 0.95))

ARMS = {s: (tube(f"arm{s}", M_WHITE, 0.155, root), ball(f"hand{s}", M_RED, (0.215, 0.2, 0.215), root),
            tube(f"cuff{s}", M_RED, 0.18, root)) for s in (-1, 1)}
LEGS = {s: (tube(f"leg{s}", M_WHITE, 0.185, root), ball(f"foot{s}", M_RED, (0.23, 0.33, 0.18), root),
            tube(f"boot{s}", M_RED, 0.21, root)) for s in (-1, 1)}
SILK = {k: tube(f"silk_{k}", M_SILK, 0.035, None) for k in ("line", "left", "right")}

# -- poses ---------------------------------------------------------------------------------------------------------------
REST = dict(at=(0, 0, 0), roll=0.0, yaw=0.0, lean=0.0, squash=1.0, head=(0, 0, 0), blink=0.0,  # head = (nod, turn, tilt)
            hand_l=(-0.78, -0.12, 0.72), hand_r=(0.78, -0.12, 0.72), elbow_l=(-0.2, 0.1, 0), elbow_r=(0.2, 0.1, 0),
            foot_l=(-0.34, -0.08, 0.12), foot_r=(0.34, -0.08, 0.12), knee_l=(-0.1, -0.2, 0), knee_r=(0.1, -0.2, 0),
            line=None, left=0.0, right=0.0)


def pose(**kw):
    p = {**REST, **kw}
    root.location = (p["at"][0], p["at"][1], p["at"][2] + 1.4)
    root.rotation_euler = (p["lean"], p["roll"], p["yaw"])
    k = p["squash"]
    off = Vector((0, 0, -1.4))  # the root turns about the middle of the body
    torso.location, torso.scale = Vector((0, 0, 1.0 * k)) + off, (0.5 / k ** 0.5, 0.4 / k ** 0.5, 0.56 * k)
    belt.location = Vector((0, 0, 0.72 * k)) + off
    mark.location = Vector((0, 0, 1.0 * k - 1.0)) + off
    neck.location = Vector((0, 0, 1.38 * k)) + off
    neck.rotation_euler = (p["head"][0], p["head"][2], p["head"][1])
    for key in BLINKS:
        key.value = max(0.0, min(1.0, p["blink"]))
    for s, side in ((-1, "l"), (1, "r")):
        for (limb, end, sleeve), start, target, hint, cut in (
                (ARMS[s], Vector((s * 0.36, 0, 1.26 * k)), Vector(p["hand_" + side]), Vector(p["elbow_" + side]), 0.62),
                (LEGS[s], Vector((s * 0.22, 0, 0.66 * k)), Vector(p["foot_" + side]), Vector(p["knee_" + side]), 0.52)):
            mid = (start + target) / 2 + hint
            bend(limb, start + off, mid + off, target + off)
            # the glove or boot covers the last part of the same curve
            at = lambda t: start * (1 - t) ** 2 + mid * 2 * t * (1 - t) + target * t * t  # noqa: E731
            m = at(cut) * -0.5 + at((1 + cut) / 2) * 2 + target * -0.5
            bend(sleeve, at(cut) + off, m + off, target + off)
            end.location = target + off
    bpy.context.view_layer.update()
    hold = {"left": ("hand_l", -1), "right": ("hand_r", 1)}
    for name, o in SILK.items():
        amount = p[name]
        o.hide_render = not amount
        if not amount:
            continue
        if name == "line":  # the thread it hangs from
            a = root.matrix_world @ (Vector(amount) + off)
            b = Vector((a.x * 0.6, a.y, 6))
        else:
            hand, s = hold[name]
            a = root.matrix_world @ (Vector(p[hand]) + off)
            b = a + Vector((s * 3.2, -0.2, 1.1)) * amount
        bend(o, a, (a + b) / 2 + Vector((0, 0, -0.05)), b)


def blinks(t, *at, width=0.05):
    return max((max(0.0, 1 - abs(t - a) / width) for a in at), default=0.0)


def swing(t, n=1, phase=0.0):
    return sin((t * n + phase) * TAU)


CROUCH = dict(foot_l=(-0.72, -0.2, 0.42), foot_r=(0.72, -0.2, 0.42), knee_l=(-0.42, -0.25, 0.34), knee_r=(0.42, -0.25, 0.34))


def idle(t):  # perched, one hand on the ground; breathes, looks around, blinks
    b = swing(t, 2)
    look = 0.42 * (max(0, sin(t * TAU)) ** 2 - max(0, -sin(t * TAU)) ** 2)
    return dict(CROUCH, at=(0, 0, -0.32 + 0.025 * b), squash=1 + 0.02 * b, head=(0.04 * b, look, 0.10 * swing(t)),
                hand_l=(-0.12, -0.55, 0.36), elbow_l=(-0.32, -0.1, 0.1), hand_r=(0.86, -0.42, 0.98), elbow_r=(0.22, 0.05, -0.12),
                blink=blinks(t, 0.27, 0.77, 0.86, width=0.035))


def hover(t):  # hello: up on its feet, waving
    w = swing(t, 2)
    return dict(at=(0, 0, 0.10 * abs(swing(t, 1))), head=(-0.05, 0.10, 0.16 + 0.05 * w), roll=0.05 * w,
                hand_r=(1.28 + 0.16 * w, -0.25, 1.98), elbow_r=(0.34, 0, -0.22), hand_l=(-0.62, -0.16, 0.86), elbow_l=(-0.42, 0.1, 0.05),
                blink=0.35 * (0.5 + 0.5 * swing(t)))


def listen(t):  # a hand behind the ear, leaning in, lenses wide
    b = swing(t)
    return dict(at=(-0.08, 0, 0.02 * b), roll=0.10 + 0.02 * b, head=(0.02, -0.22, 0.20 + 0.03 * b),
                hand_r=(1.17, -0.30, 1.72 + 0.03 * b), elbow_r=(0.34, 0, -0.30), hand_l=(-0.60, -0.20, 0.80), elbow_l=(-0.40, 0.1, 0.05))


def think(t):  # upside down on its thread, swaying, tapping its chin
    a = 0.15 * swing(t)
    tap = 0.05 * max(0, swing(t, 4))
    return dict(at=(-0.95 * a, 0, 0.06), roll=pi + a, yaw=0.30 * swing(t, 1, 0.25), head=(0.10, 0.12 * swing(t, 1, 0.5), 0.10),
                hand_r=(0.40, -0.92, 1.36 + tap), elbow_r=(0.42, -0.12, -0.28), hand_l=(-0.02, -0.56, 0.98), elbow_l=(-0.42, -0.1, -0.15),
                foot_l=(-0.13, -0.05, 0.02), foot_r=(0.13, -0.10, 0.14), knee_l=(-0.62, -0.25, 0.06), knee_r=(0.62, -0.25, 0.06),
                line=(0, -0.05, 0.1), blink=0.35 + 0.65 * blinks(t, 0.5, width=0.04))


def work(t):  # shooting webs left and right
    l, r = max(0, sin(t * TAU)) ** 0.6, max(0, -sin(t * TAU)) ** 0.6
    return dict(CROUCH, at=(0.08 * (l - r), 0, -0.24), roll=0.10 * (r - l), head=(0, 0.45 * (r - l), 0), blink=0.3,
                hand_l=(-0.66 - 0.72 * l, -0.42 + 0.1 * l, 0.92 + 0.62 * l), elbow_l=(-0.18, 0.05, -0.2 * (1 - l)),
                hand_r=(0.66 + 0.72 * r, -0.42 + 0.1 * r, 0.92 + 0.62 * r), elbow_r=(0.18, 0.05, -0.2 * (1 - r)), left=l * (l > 0.35), right=r * (r > 0.35))


def talk(t):  # explaining with its hands
    a, b = swing(t), swing(t, 2)
    return dict(at=(0, 0, 0.03 * abs(b)), roll=0.04 * a, head=(0.07 * b, 0.16 * a, 0.08 * a),
                hand_l=(-0.98, -0.52, 1.10 + 0.22 * a), elbow_l=(-0.16, 0.05, -0.32), hand_r=(0.98, -0.52, 1.10 - 0.22 * a), elbow_r=(0.16, 0.05, -0.32),
                blink=0.22 * (0.5 + 0.5 * swing(t, 3)))


def alert(t):  # both arms up, hopping: it needs you
    h, w = abs(swing(t, 1)), swing(t, 2)
    return dict(at=(0, 0, 0.26 * h - 0.04), squash=0.95 + 0.07 * h, head=(-0.08, 0, 0.05 * w),
                hand_l=(-1.24 - 0.12 * w, -0.2, 1.98), elbow_l=(-0.32, 0, -0.2), hand_r=(1.24 - 0.12 * w, -0.2, 1.98), elbow_r=(0.32, 0, -0.2))


def oops(t):  # sitting slumped, shaking its head
    return dict(CROUCH, at=(0, 0, -0.42), head=(0.26, 0.20 * swing(t, 2), 0.08 * swing(t)), blink=0.55,
                hand_l=(-0.74, -0.45, 0.55), hand_r=(0.74, -0.45, 0.55))


CLIPS = {"idle": (idle, 48), "hover": (hover, 24), "listen": (listen, 24), "think": (think, 40), "work": (work, 24), "talk": (talk, 24),
         "alert": (alert, 20), "oops": (oops, 24)}

# -- camera, light, render -----------------------------------------------------------------------------------------------
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
scene.collection.objects.link(cam)
scene.camera, cam.location, cam.rotation_euler = cam, (0, -11, 2.1), (pi / 2 - 0.05, 0, 0)
cam.data.type, cam.data.ortho_scale = "ORTHO", 3.6


def light(loc, power, size, color=(1, 1, 1)):
    d = bpy.data.lights.new("l", "AREA")
    d.energy, d.size, d.color = power, size, color
    o = bpy.data.objects.new("l", d)
    scene.collection.objects.link(o)
    o.location = loc
    o.rotation_euler = (Vector((0, 0, 1.4)) - o.location).to_track_quat("-Z", "Y").to_euler()


light((-3.5, -5, 5.5), 520, 2.5)
light((4.5, -3, 2.0), 150, 3, (1, 0.86, 0.84))
light((1.5, 4.5, 4.5), 700, 2)  # the rim
scene.world = bpy.data.worlds.new("w")
scene.world.use_nodes = True
scene.world.node_tree.nodes["Background"].inputs[0].default_value = (1, 0.94, 0.94, 1)
scene.world.node_tree.nodes["Background"].inputs[1].default_value = 0.42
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
