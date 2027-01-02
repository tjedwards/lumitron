"""demo_aquarium.py -- Living 21x32 Pixel-Art Aquarium Simulation (coordinator scene)."""

import math
import random
from array import array

import lumitron_run

TITLE = "AQUARIUM"
BRIGHTNESS = 0.16
FRAME_MS = 30

MOOD_DURATION_S = 60.0
MOOD_TRANSITION_S = 8.0
HDR_CAP = 28
IS_MICROPYTHON = lumitron_run.IS_MICROPYTHON

_RAD_U8 = 256.0 / 6.283185307179586
SIN_LUT = array("i", [int(round(math.sin(i * 6.283185307179586 / 256.0) * 256.0)) for i in range(256)])
_BEAM_Q8 = bytearray(min(255, int(round(((i / 300.0) ** 1.6) * 256.0))) for i in range(256))

# Master RGB palette (index 0 = transparent, 1 = true black eye/cave, 64..71 = HDR-tagged)
_PAL = bytes((
    0, 0, 0,        # 0: transparent
    6, 6, 8,        # 1: EYE / CAVE_BLACK (<= BLACK_POINT=8, never tinted)
    255, 105, 14,   # 2: clown orange
    248, 250, 255,  # 3: crisp white
    220, 52, 8,     # 4: clown red-orange tail
    24, 98, 255,    # 5: tang royal blue
    10, 18, 68,     # 6: tang navy
    255, 218, 18,   # 7: bright yellow (tang/gramma/idol/sub/gold)
    95, 190, 255,   # 8: tang cyan belly
    14, 14, 22,     # 9: idol jet black
    255, 130, 24,   # 10: idol orange snout
    210, 36, 240,   # 11: gramma magenta
    248, 206, 52,   # 12: puffer gold
    148, 96, 26,    # 13: puffer brown spot
    255, 246, 204,  # 14: puffer cream / spikes / fangs
    255, 76, 185,   # 15: jelly A pink bell
    255, 178, 232,  # 16: jelly A pink rim
    195, 86, 235,   # 17: jelly A violet tentacle
    48, 210, 255,   # 18: jelly B cyan bell
    165, 245, 255,  # 19: jelly B cyan rim
    120, 120, 255,  # 20: jelly B blue-violet tentacle
    64, 192, 82,    # 21: turtle shell bright green
    24, 104, 50,    # 22: turtle shell dark scute
    148, 218, 96,   # 23: turtle head yellow-green
    232, 224, 142,  # 24: turtle cream belly
    84, 158, 72,    # 25: turtle olive flipper (distinct from head)
    255, 178, 34,   # 26: seahorse golden orange / chest coin base
    192, 106, 18,   # 27: seahorse amber
    255, 236, 152,  # 28: seahorse pale fin
    245, 58, 38,    # 29: crab vivid coral red
    156, 26, 20,    # 30: crab dark crimson legs
    255, 128, 86,   # 31: crab bright orange claws
    244, 68, 52,    # 32: octopus vivid red-orange
    162, 30, 34,    # 33: octopus crimson tentacles
    255, 148, 108,  # 34: octopus salmon highlight
    112, 198, 52,   # 35: moray bright green
    48, 118, 32,    # 36: moray dark green
    238, 86, 128,   # 37: moray pink jaw
    124, 96, 152,   # 38: clam shell hi
    78, 58, 108,    # 39: clam shell lo
    32, 218, 205,   # 40: clam teal mantle
    124, 134, 154,  # 41: rock highlight
    86, 94, 114,    # 42: rock midtone
    58, 64, 84,     # 43: rock shadow
    205, 86, 46,    # 44: staghorn terracotta
    235, 165, 76,   # 45: staghorn warm tip
    152, 62, 36,    # 46: staghorn base shadow
    188, 92, 158,   # 47: brain coral rose-violet
    226, 146, 198,  # 48: brain coral ridge
    76, 126, 86,    # 49: sunken moss highlight
    192, 138, 10,   # 50: sub amber underside
    155, 165, 178,  # 51: sub periscope silver
    158, 90, 36,    # 52: chest wood mid / bottle cork
    96, 50, 22,     # 53: chest wood dark
    78, 56, 118,    # 54: angler dark violet (unused directly -> lifted below)
    142, 106, 188,  # 55: angler mid violet / stalk (pops in Abyss)
    248, 255, 130,  # 56: angler yellow eye
    56, 98, 156,    # 57: diver wetsuit slate-blue
    244, 182, 140,  # 58: diver peach face
    36, 212, 232,   # 59: diver cyan flippers
    188, 225, 252,  # 60: flying fish silver
    32, 140, 255,   # 61: flying fish electric blue wings
    64, 214, 142,   # 62: bottle emerald glass
    248, 236, 196,  # 63: bottle parchment scroll
    196, 136, 72,   # 64: bottle warm tan cork
    255, 238, 255,  # 65: HDR jelly A bell core
    230, 255, 255,  # 66: HDR jelly B bell core
    250, 252, 255,  # 67: HDR clam pearl
    140, 245, 255,  # 68: HDR sub porthole
    255, 248, 210,  # 69: HDR chest gold sparkle
    175, 255, 225,  # 70: HDR angler lure
    255, 255, 220,  # 71: HDR diver headlamp
    215, 255, 235,  # 72: HDR bottle glint
))

_HDR_START = 65
# Linear PWM boosts for palette indices 64..71 (tuned for BRIGHTNESS=0.16, SDR white=41 PWM)
_HDR_BOOST = (
    (66, 28, 64),    # 64: jelly A core (moderate so hue holds)
    (26, 66, 70),    # 65: jelly B core
    (105, 110, 115), # 66: clam pearl (1px punchy)
    (86, 110, 115),  # 67: sub porthole
    (68, 58, 26),    # 68: chest coins (moderate multi-px)
    (92, 115, 96),   # 69: angler lure (1px punchy)
    (110, 108, 88),  # 70: diver headlamp (1px punchy)
    (88, 110, 98),   # 71: bottle glint (1px punchy)
)

# 6 biomes x 8 RGB triples (24 B each):
# sky, surf, mid, deep, sand_hi, sand_lo, caustic, decor_ambient
_MOOD_RGB = bytes((
    # 0: Tropical Reef
    18, 42, 74,   36, 198, 228,  12, 74, 152,   10, 34, 72,
    225, 186, 118, 146, 108, 60,  220, 252, 245,  18, 58, 96,
    # 1: Coral Sunset
    58, 26, 56,   242, 126, 70,  54, 48, 128,   14, 22, 68,
    215, 152, 100, 126, 78, 52,   255, 206, 120,  68, 38, 72,
    # 2: Emerald Kelp
    16, 44, 48,   32, 186, 142,  10, 92, 84,    8, 38, 44,
    182, 174, 112, 104, 100, 62,  198, 248, 186,  18, 64, 58,
    # 3: Bioluminescent Twilight
    14, 16, 40,   44, 58, 156,   16, 28, 92,    8, 14, 48,
    68, 94, 138,   34, 48, 78,    62, 242, 255,   26, 36, 74,
    # 4: Moonlit Reef
    12, 18, 34,   42, 78, 136,   14, 32, 74,    8, 18, 46,
    72, 84, 108,   36, 44, 62,    175, 214, 248,  24, 34, 66,
    # 5: Midnight Abyss
    6, 8, 14,     22, 42, 84,    10, 20, 52,    6, 10, 30,
    44, 50, 72,    22, 26, 42,    90, 220, 255,   12, 18, 46,
))
# (caustic_amp, decor_mix, is_dark) per mood
_MOOD_META = (
    (0.30, 0.08, 0.0),  # 0: reef
    (0.32, 0.20, 0.0),  # 1: sunset
    (0.26, 0.14, 0.0),  # 2: kelp
    (0.24, 0.36, 1.0),  # 3: twilight
    (0.22, 0.42, 1.0),  # 4: midnight
    (0.16, 0.58, 1.0),  # 5: abyss (deep cool contrast vs twilight)
)
_MOOD_MAP = {
    "reef": 0, "sunset": 1, "kelp": 2,
    "twilight": 3, "midnight": 4, "abyss": 5,
}

# School palettes: (tail_r,g,b, mid_r,g,b, head_r,g,b, hdr_r,g,b)
_SCHOOL_PAL = (
    (255, 42, 76,   24, 212, 255,  140, 242, 255,  28, 68, 86),   # 0: Neon Tetras
    (255, 92, 32,   255, 216, 48,  255, 246, 175,  48, 42, 16),   # 1: Golden Minnows
    (235, 58, 64,   232, 242, 255, 255, 192, 46,   44, 48, 52),   # 2: Cardinalfish
)

# Life density presets:
# (max_swim_lo, max_swim_hi, max_schools_lo, max_schools_hi, spawn_scale)
_LIFE_CFG = {
    "calm":     (1, 3, 1, 1, 1.55),
    "lively":   (2, 4, 1, 1, 1.0),
    "bustling": (2, 6, 1, 2, 0.62),
}


def _pack_spr(frames_txt, cmap):
    """Pack ASCII top-down sprite frames into (w, h, bytes_all_frames)."""
    rows0 = frames_txt[0].split("/")
    h = len(rows0)
    w = len(rows0[0])
    buf = bytearray(w * h * len(frames_txt))
    k = 0
    for txt in frames_txt:
        for ch in txt:
            if ch == "/":
                continue
            buf[k] = cmap[ch] if ch != "." else 0
            k += 1
    return (w, h, bytes(buf))


# --- Creature sprites (all face RIGHT, top-down rows) ---
_S_CLOWN = _pack_spr(
    ("4.2121./.121231/4.2121.", "..2121./4121231/..2121."),
    {"1": 2, "2": 3, "3": 1, "4": 4},
)
_S_TANG = _pack_spr(
    ("..1221./3.12151/3311121/...444.", "..1221./3312151/3.11121/...444."),
    {"1": 5, "2": 6, "3": 7, "4": 8, "5": 1},
)
_S_IDOL = _pack_spr(
    ("1....../.11..../..2113./.221145/..2113./...21..",
     ".1...../..11.../..2113./.221145/..2113./...21.."),
    {"1": 3, "2": 9, "3": 7, "4": 1, "5": 10},
)
_S_GRAMMA = _pack_spr(
    ("2.11./22131/2.11.", "..11./22131/..11."),
    {"1": 11, "2": 7, "3": 1},
)
_S_PUFF_0 = _pack_spr(
    ("..121./1.1141/.11111/..333.", "..121./.11141/111111/..333."),
    {"1": 12, "2": 13, "3": 14, "4": 1},
)
_S_PUFF_1 = _pack_spr(
    ("..121./.11141/111111/.13331/..33..",),
    {"1": 12, "2": 13, "3": 14, "4": 1},
)
_S_PUFF_2 = _pack_spr(
    ("..5.5../.51215./5111145/.11121./5133315/.53335./..5.5..",),
    {"1": 12, "2": 13, "3": 14, "4": 1, "5": 14},
)
_S_JELLY_A = _pack_spr(
    (".222./21412/11111", "..2../.242./.111."),
    {"1": 15, "2": 16, "4": 65},
)
_S_JELLY_B = _pack_spr(
    (".222./21412/11111", "..2../.242./.111."),
    {"1": 18, "2": 19, "4": 66},
)
_S_JELLY_LO = _pack_spr(
    (".2./242/111", ".2./.4./111"),
    {"1": 15, "2": 16, "4": 65},
)
# Sea Turtle: distinct flipper shade (6=25) & 1px separation from head (3=23)
_S_TURTLE = _pack_spr(
    (".....66.../..12116.../.121212.33/6121212343/..5555....",
     "........../..12121.../.121212.33/6121212343/..555666.."),
    {"1": 21, "2": 22, "3": 23, "4": 1, "5": 24, "6": 25},
)
_S_SEAHORSE = _pack_spr(
    (".11../.1311/411../41.../.21../..2../.22..",
     ".11../.1311/.11../41.../421../..2../.22.."),
    {"1": 26, "2": 27, "3": 1, "4": 28},
)
_S_CRAB = _pack_spr(
    ("43.34/41114/2.2.2", ".3.3./41114/.2.2.", "4...4/.3.3./21112"),
    {"1": 29, "2": 30, "3": 3, "4": 31},
)
_S_CRAB_LO = _pack_spr(
    ("313/424", "414/323"),
    {"1": 29, "2": 30, "3": 3, "4": 31},
)
_S_OCTO = _pack_spr(
    ("...../.111./13131/11411/1.1.1/2.2.2",
     "...../.111./13131/11411/11.11/.2.2.",
     ".111./13131/.141./.111./.2.2./2...2"),
    {"1": 32, "2": 33, "3": 14, "4": 34},
)

# --- Habitat resident & decor sprites ---
_S_MORAY = _pack_spr(
    ("1211./2113./1211.", "12111/2113./12144"),
    {"1": 35, "2": 36, "3": 7, "4": 37},
)
_S_CLAM = _pack_spr(
    ("...../.111./22222", ".111./23432/.222."),
    {"1": 38, "2": 39, "3": 40, "4": 67},
)
# Cave mouth raised 1px (y=4..6) so Moray's pink jaw pops cleanly above Brain Coral (y=2..3)
_S_ROCK = _pack_spr(
    (".aa.../aabb../abckk./bbckkc/bcckkc/bccccb/cccccc",),
    {"a": 41, "b": 42, "c": 43, "k": 1},
)
_S_ROCK_LO = _pack_spr(
    (".aa./abbc/bckc/cccc",),
    {"a": 41, "b": 42, "c": 43, "k": 1},
)
_S_STAGHORN = _pack_spr(
    ("..t..t/t.m.tm/m.mm.m/.mmmm./..mmd./.dddd.",),
    {"t": 45, "m": 44, "d": 46},
)
_S_CORAL_LO = _pack_spr(
    ("t.t/mmm/.d.",),
    {"t": 45, "m": 44, "d": 46},
)
_S_BRAIN = _pack_spr(
    ("rbr/brb",),
    {"r": 48, "b": 47},
)
_S_SUNKEN_ARCH = _pack_spr(
    (".gaag./abbbba/ac..ca/bc..cb/bc..cb/bc..cg/bc..cb/cc..cc",),
    {"a": 41, "b": 42, "c": 43, "g": 49},
)
_S_AMPHORA = _pack_spr(
    (".t./dmd",),
    {"t": 45, "m": 44, "d": 46},
)
_S_KELP_STONE = _pack_spr(
    (".gaa./abbbc/ccccc",),
    {"a": 41, "b": 42, "c": 43, "g": 49},
)

# --- 6 Easter Egg sprites ---
# Yellow Sub: attached alternating stern propeller blades (col 1 flush against hull col 2)
_S_SUB = _pack_spr(
    (".......44../........4../......1112./.521111111./.521313131./..21111111./...222222..",
     ".......44../........4../......1112./..21111111./.521313131./.521111111./...222222.."),
    {"1": 7, "2": 50, "3": 68, "4": 51, "5": 3},
)
_S_CHEST = _pack_spr(
    ("......./......./.22222./1213121/1113111/2222222",
     ".22222./1222221/4545454/3333333/1113111/2222222"),
    {"1": 52, "2": 53, "3": 26, "4": 7, "5": 69},
)
# Anglerfish: serrated fangs (3.3 / .3. over dark mouth 7) + bobbing HDR lure
_S_ANGLER = _pack_spr(
    ("....556./...5..../..2221../1.11241./11122373/1.11173./..111...",
     "....55../...5..6./..2221../1.11241./11122373/1.11173./..111..."),
    {"1": 54, "2": 55, "3": 14, "4": 56, "5": 55, "6": 70, "7": 1},
)
# Scuba Diver: forward cyan mask (3) in front of peach head (4), forehead headlamp (6)
_S_DIVER = _pack_spr(
    ("...2222.6./5.1111143./551111144./5..1..1...",
     "...2222.6./551111143./5.1111144./.5.1..1..."),
    {"1": 57, "2": 7, "3": 19, "4": 58, "5": 59, "6": 71},
)
_S_FLYING = _pack_spr(
    ("..22../111131/.22...", "...22./111131/..22.."),
    {"1": 60, "2": 61, "3": 1},
)
# 45-degree tilted Message in a Bottle (6x4) with bright tan cork sticking into sky
_S_BOTTLE = _pack_spr(
    ("...3../..141./.1221./..11..",),
    {"1": 62, "2": 63, "3": 64, "4": 72},
)

# Swimmer kind IDs
_K_CLOWN = 0
_K_TANG = 1
_K_IDOL = 2
_K_GRAMMA = 3
_K_PUFFER = 4
_K_JELLY_A = 5
_K_JELLY_B = 6
_K_TURTLE = 7
_K_SEAHORSE = 8
_K_OCTO = 9

# Easter egg kind IDs
_E_SUB = 0
_E_CHEST = 1
_E_ANGLER = 2
_E_DIVER = 3
_E_FLYING = 4
_E_BOTTLE = 5

# Sprite lookup for standard 2-frame swimmers
_SWIM_SPR = (
    _S_CLOWN, _S_TANG, _S_IDOL, _S_GRAMMA, _S_PUFF_0,
    _S_JELLY_A, _S_JELLY_B, _S_TURTLE, _S_SEAHORSE, _S_OCTO,
)


def _water_pass_py(par, bufs):
    rows = par[0]
    cols = par[1]
    t1 = par[2]
    t2 = par[3]
    t_men = par[4]
    c_amp = par[5]
    s2r = par[6]
    s2g = par[7]
    s2b = par[8]
    fb, mood, surf_i, sand_h, sand_top, col_tbl, row_tbl, sin_lut, beam, hdr_px = bufs
    nhdr = 0
    for r in range(rows):
        rb = r << 2
        yn = row_tbl[rb]
        if yn <= 128:
            u = yn << 1
            br = mood[9] + (((mood[6] - mood[9]) * u) >> 8)
            bg = mood[10] + (((mood[7] - mood[10]) * u) >> 8)
            bb = mood[11] + (((mood[8] - mood[11]) * u) >> 8)
        else:
            u = (yn - 128) << 1
            br = mood[6] + (((mood[3] - mood[6]) * u) >> 8)
            bg = mood[7] + (((mood[4] - mood[7]) * u) >> 8)
            bb = mood[8] + (((mood[5] - mood[8]) * u) >> 8)
        dw_amp = (row_tbl[rb + 1] * c_amp) >> 8
        a1 = (row_tbl[rb + 2] + t1) & 255
        sinB = sin_lut[a1]
        cosB = sin_lut[(a1 + 64) & 255]
        a2 = (row_tbl[rb + 3] + t2) & 255
        sinD = sin_lut[a2]
        cosD = sin_lut[(a2 + 64) & 255]
        row_off = r * cols
        o = row_off * 3
        for c in range(cols):
            si = surf_i[c]
            if r > si:
                vr, vg, vb = mood[0], mood[1], mood[2]
            elif r == si:
                cb = c * 5
                cr_q8 = 128 + (sin_lut[(col_tbl[cb + 4] + t_men) & 255] >> 1)
                mm = 108 + ((cr_q8 * 102) >> 8)
                om = 256 - mm
                vr = (mood[3] * om + mood[18] * mm) >> 8
                vg = (mood[4] * om + mood[19] * mm) >> 8
                vb = (mood[5] * om + mood[20] * mm) >> 8
                if cr_q8 > 230 and nhdr < 6:
                    hdr_px[nhdr] = row_off + c
                    nhdr += 1
            elif r < sand_h[c]:
                if r == sand_h[c] - 1:
                    cb = c * 5
                    w1 = (col_tbl[cb] * cosB + col_tbl[cb + 1] * sinB) >> 8
                    ca = (w1 * 36) >> 8 if w1 > 0 else 0
                    if sand_top[c]:
                        vr, vg, vb = mood[12], mood[13], mood[14]
                    else:
                        vr = (mood[12] + mood[15]) >> 1
                        vg = (mood[13] + mood[16]) >> 1
                        vb = (mood[14] + mood[17]) >> 1
                    vr += (mood[18] * ca) >> 8
                    vg += (mood[19] * ca) >> 8
                    vb += (mood[20] * ca) >> 8
                elif ((c + r) & 1) == 0:
                    vr, vg, vb = mood[15], mood[16], mood[17]
                else:
                    vr, vg, vb = s2r, s2g, s2b
            else:
                cb = c * 5
                w1 = (col_tbl[cb] * cosB + col_tbl[cb + 1] * sinB) >> 8
                w2 = (col_tbl[cb + 3] * cosD - col_tbl[cb + 2] * sinD) >> 8
                bm = (166 * w1 + 90 * w2) >> 8
                if bm > 38:
                    bi = ((bm - 38) * 300) >> 8
                    if bi > 255:
                        bi = 255
                    ca = (beam[bi] * dw_amp) >> 8
                else:
                    ca = 0
                if r == si - 1:
                    ca += 36
                vr = br + ((mood[18] * ca) >> 8)
                vg = bg + ((mood[19] * ca) >> 8)
                vb = bb + ((mood[20] * ca) >> 8)
            fb[o] = 255 if vr > 255 else vr
            fb[o + 1] = 255 if vg > 255 else vg
            fb[o + 2] = 255 if vb > 255 else vb
            o += 3
    return nhdr


def _build_water():
    if not IS_MICROPYTHON:
        return _water_pass_py, "python"
    try:
        import micropython

        @micropython.viper
        def _water_pass_viper(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821
            rows = int(par[0])
            cols = int(par[1])
            fb = ptr8(bufs[0])  # noqa: F821
            mood = ptr8(bufs[1])  # noqa: F821
            surf_i = ptr8(bufs[2])  # noqa: F821
            sand_h = ptr8(bufs[3])  # noqa: F821
            sand_top = ptr8(bufs[4])  # noqa: F821
            col_tbl = ptr32(bufs[5])  # noqa: F821
            row_tbl = ptr32(bufs[6])  # noqa: F821
            sin_lut = ptr32(bufs[7])  # noqa: F821
            beam = ptr8(bufs[8])  # noqa: F821
            hdr_px = ptr16(bufs[9])  # noqa: F821
            nhdr = 0
            r = 0
            while r < rows:
                rb = r << 2
                yn = int(row_tbl[rb])
                if yn <= 128:
                    u = yn << 1
                    br = int(mood[9]) + (((int(mood[6]) - int(mood[9])) * u) >> 8)
                    bg = int(mood[10]) + (((int(mood[7]) - int(mood[10])) * u) >> 8)
                    bb = int(mood[11]) + (((int(mood[8]) - int(mood[11])) * u) >> 8)
                else:
                    u = (yn - 128) << 1
                    br = int(mood[6]) + (((int(mood[3]) - int(mood[6])) * u) >> 8)
                    bg = int(mood[7]) + (((int(mood[4]) - int(mood[7])) * u) >> 8)
                    bb = int(mood[8]) + (((int(mood[5]) - int(mood[8])) * u) >> 8)
                dw_amp = (int(row_tbl[rb + 1]) * int(par[5])) >> 8
                a1 = (int(row_tbl[rb + 2]) + int(par[2])) & 255
                sinB = int(sin_lut[a1])
                cosB = int(sin_lut[(a1 + 64) & 255])
                a2 = (int(row_tbl[rb + 3]) + int(par[3])) & 255
                sinD = int(sin_lut[a2])
                cosD = int(sin_lut[(a2 + 64) & 255])
                row_off = r * cols
                o = row_off * 3
                c = 0
                while c < cols:
                    si = int(surf_i[c])
                    sh = int(sand_h[c])
                    if r > si:
                        vr = int(mood[0])
                        vg = int(mood[1])
                        vb = int(mood[2])
                    elif r == si:
                        cb = c * 5
                        cr_q8 = 128 + (int(sin_lut[(int(col_tbl[cb + 4]) + int(par[4])) & 255]) >> 1)
                        mm = 108 + ((cr_q8 * 102) >> 8)
                        om = 256 - mm
                        vr = (int(mood[3]) * om + int(mood[18]) * mm) >> 8
                        vg = (int(mood[4]) * om + int(mood[19]) * mm) >> 8
                        vb = (int(mood[5]) * om + int(mood[20]) * mm) >> 8
                        if cr_q8 > 230:
                            if nhdr < 6:
                                hdr_px[nhdr] = row_off + c
                                nhdr += 1
                    elif r < sh:
                        if r == sh - 1:
                            cb = c * 5
                            w1 = (int(col_tbl[cb]) * cosB + int(col_tbl[cb + 1]) * sinB) >> 8
                            ca = 0
                            if w1 > 0:
                                ca = (w1 * 36) >> 8
                            if int(sand_top[c]) != 0:
                                vr = int(mood[12])
                                vg = int(mood[13])
                                vb = int(mood[14])
                            else:
                                vr = (int(mood[12]) + int(mood[15])) >> 1
                                vg = (int(mood[13]) + int(mood[16])) >> 1
                                vb = (int(mood[14]) + int(mood[17])) >> 1
                            vr += (int(mood[18]) * ca) >> 8
                            vg += (int(mood[19]) * ca) >> 8
                            vb += (int(mood[20]) * ca) >> 8
                        elif ((c + r) & 1) == 0:
                            vr = int(mood[15])
                            vg = int(mood[16])
                            vb = int(mood[17])
                        else:
                            vr = int(par[6])
                            vg = int(par[7])
                            vb = int(par[8])
                    else:
                        cb = c * 5
                        w1 = (int(col_tbl[cb]) * cosB + int(col_tbl[cb + 1]) * sinB) >> 8
                        w2 = (int(col_tbl[cb + 3]) * cosD - int(col_tbl[cb + 2]) * sinD) >> 8
                        bm = (166 * w1 + 90 * w2) >> 8
                        ca = 0
                        if bm > 38:
                            bi = ((bm - 38) * 300) >> 8
                            if bi > 255:
                                bi = 255
                            ca = (int(beam[bi]) * dw_amp) >> 8
                        if r == si - 1:
                            ca += 36
                        vr = br + ((int(mood[18]) * ca) >> 8)
                        vg = bg + ((int(mood[19]) * ca) >> 8)
                        vb = bb + ((int(mood[20]) * ca) >> 8)
                    if vr > 255:
                        vr = 255
                    if vg > 255:
                        vg = 255
                    if vb > 255:
                        vb = 255
                    fb[o] = vr
                    fb[o + 1] = vg
                    fb[o + 2] = vb
                    o += 3
                    c += 1
                r += 1
            return nhdr

        # Self-test covering sky, meniscus+HDR, sand top/sub, midwater caustics, subsurface sheen
        tr, tc = 6, 4
        tm = bytearray(_MOOD_RGB[:24])
        tsi = bytearray((4, 4, 5, 4))
        tsh = bytearray((2, 2, 1, 2))
        tst = bytearray((1, 0, 1, 0))
        tct = array("i", (0, 256, 0, 256, 64, 150, 200, 120, 220, 64, 240, 80, 200, 150, 10, -120, 220, -80, 240, 64))
        trt = array("i", (0, 46, 30, 15, 64, 90, 20, 10, 128, 150, 10, 5, 192, 210, 5, 2, 256, 256, 0, 0, 256, 256, 0, 0))
        tp = array("i", (tr, tc, 0, 0, 0, 80, 170, 130, 80))
        fv, fp = bytearray(72), bytearray(72)
        hv, hp = array("H", (0,) * 6), array("H", (0,) * 6)
        nv = _water_pass_viper(tp, (fv, tm, tsi, tsh, tst, tct, trt, SIN_LUT, _BEAM_Q8, hv))
        np_ = _water_pass_py(tp, (fp, tm, tsi, tsh, tst, tct, trt, SIN_LUT, _BEAM_Q8, hp))
        if nv != np_ or fv != fp or hv[:nv] != hp[:np_]:
            raise ValueError()
        return _water_pass_viper, "viper"
    except Exception as e:
        print("[demo_aquarium] viper:", e)
        return _water_pass_py, "python"


_water_pass, KERNEL_NAME = _build_water()


def _set_px(fb, cols, rows, x, y, r, g, b):
    if 0 <= x < cols and 0 <= y < rows:
        o = (y * cols + x) * 3
        fb[o] = r
        fb[o + 1] = g
        fb[o + 2] = b


def _blend_px(fb, cols, rows, x, y, r, g, b, alpha, additive):
    if 0 <= x < cols and 0 <= y < rows:
        o = (y * cols + x) * 3
        aq = int(alpha * 256.0 + 0.5)
        if additive:
            nr = fb[o] + ((r * aq) >> 8)
            ng = fb[o + 1] + ((g * aq) >> 8)
            nb = fb[o + 2] + ((b * aq) >> 8)
        else:
            inv = 256 - aq
            nr = (fb[o] * inv + r * aq) >> 8
            ng = (fb[o + 1] * inv + g * aq) >> 8
            nb = (fb[o + 2] * inv + b * aq) >> 8
        fb[o] = 255 if nr > 255 else (0 if nr < 0 else nr)
        fb[o + 1] = 255 if ng > 255 else (0 if ng < 0 else ng)
        fb[o + 2] = 255 if nb > 255 else (0 if nb < 0 else nb)


def _add_hdr(hdr, cols, rows, x, y, r, g, b):
    if len(hdr) < HDR_CAP and 0 <= x < cols and 0 <= y < rows:
        hdr.append((y * cols + x, r, g, b))


def _blit(fb, hdr, cols, rows, spr, frame, x0, y0, flip=False,
          tint_mix=0.0, ar=0, ag=0, ab=0):
    """Integer-snapped crisp pixel blitter. (x0, y0) is bottom-left in fb coords."""
    w, h, data = spr
    off = frame * w * h
    pal = _PAL
    hdr_boost = _HDR_BOOST
    tm_q8 = int(tint_mix * 256.0 + 0.5)
    inv_t = 256 - tm_q8
    for sr in range(h):
        py = y0 + h - 1 - sr
        if py < 0 or py >= rows:
            off += w
            continue
        row_px = py * cols
        for sc in range(w):
            ci = data[off]
            off += 1
            if ci == 0:
                continue
            px = (x0 + w - 1 - sc) if flip else (x0 + sc)
            if px < 0 or px >= cols:
                continue
            po = ci * 3
            r = pal[po]
            g = pal[po + 1]
            b = pal[po + 2]
            if tm_q8 > 2 and ci != 1 and ci < _HDR_START:
                r = (r * inv_t + ar * tm_q8) >> 8
                g = (g * inv_t + ag * tm_q8) >> 8
                b = (b * inv_t + ab * tm_q8) >> 8
            o = (row_px + px) * 3
            fb[o] = r
            fb[o + 1] = g
            fb[o + 2] = b
            if ci >= _HDR_START and len(hdr) < HDR_CAP:
                hb = hdr_boost[ci - _HDR_START]
                hdr.append((row_px + px, hb[0], hb[1], hb[2]))


def _mood_colors(t, mood_key, out_rgb):
    """Fill 24-element int list out_rgb and return (caustic_amp, decor_mix, is_dark)."""
    rgb = _MOOD_RGB
    meta = _MOOD_META
    fixed = _MOOD_MAP.get(mood_key)
    if fixed is not None:
        base = fixed * 24
        for i in range(24):
            out_rgb[i] = rgb[base + i]
        return meta[fixed]

    num = 6
    cycle_t = t % (MOOD_DURATION_S * num)
    idx = int(cycle_t // MOOD_DURATION_S)
    elapsed = cycle_t - idx * MOOD_DURATION_S
    base_a = idx * 24
    if elapsed > (MOOD_DURATION_S - MOOD_TRANSITION_S):
        mix = (elapsed - (MOOD_DURATION_S - MOOD_TRANSITION_S)) / MOOD_TRANSITION_S
        mix = mix * mix * (3.0 - 2.0 * mix)
        nxt = (idx + 1) % num
        base_b = nxt * 24
        for i in range(24):
            va = rgb[base_a + i]
            out_rgb[i] = int(va + (rgb[base_b + i] - va) * mix)
        ma = meta[idx]
        mb = meta[nxt]
        om = 1.0 - mix
        return (
            ma[0] * om + mb[0] * mix,
            ma[1] * om + mb[1] * mix,
            ma[2] * om + mb[2] * mix,
        )

    for i in range(24):
        out_rgb[i] = rgb[base_a + i]
    return meta[idx]


def _spawn_bubble(cols, hi, ax=None, start_y=None, open_water=False):
    if ax is None:
        if open_water:
            ax = random.uniform(1.5, max(2.0, cols - 2.5))
        else:
            roll = random.random()
            if hi:
                ax = 2.0 if roll < 0.35 else (16.5 if roll < 0.78 else 10.0)
                ax += random.uniform(-1.0, 1.0)
            else:
                ax = 1.5 if roll < 0.5 else 8.5
                ax += random.uniform(-0.5, 0.5)
    if ax < 0.5:
        ax = 0.5
    elif ax > cols - 1.5:
        ax = cols - 1.5
    by = (0.0 if open_water else (2.5 if hi else 1.5)) if start_y is None else start_y
    vy = random.uniform(2.6, 4.2) if hi else random.uniform(1.6, 2.6)
    return [ax, by, vy, random.uniform(2.2, 3.8), random.uniform(0.0, 6.28)]


def _pick_lane_y(y_lo, y_hi, swimmers, schools):
    """Choose a candidate vertical lane in [y_lo, y_hi] furthest from active actors."""
    if y_hi <= y_lo:
        return y_lo
    best_y = random.uniform(y_lo, y_hi)
    best_d = -1.0
    span = y_hi - y_lo
    for i in range(5):
        cand = y_lo + span * (i + 0.5) * 0.2 + random.uniform(-0.6, 0.6)
        if cand < y_lo:
            cand = y_lo
        elif cand > y_hi:
            cand = y_hi
        min_d = 99.0
        for s in swimmers:
            d = abs(cand - s[3])
            if d < min_d:
                min_d = d
        for sc in schools:
            d = abs(cand - sc[3])
            if d < min_d:
                min_d = d
        if min_d > best_d:
            best_d = min_d
            best_y = cand
    return best_y


def _spawn_swimmer(kind, cols, rows, hi, start_x=None, start_y=None, force_dir=None,
                   swimmers=(), schools=(), open_water=False):
    # [kind, dir, x, y, base_y, spd, phase, state, timer, aux]
    d = force_dir if force_dir is not None else (1 if random.randint(0, 1) == 0 else -1)
    surf_lim = (rows - 2.5) if open_water else ((rows - 6.5) if hi else (rows - 3.5))
    lo_y = 2.5 if open_water else 10.0

    if kind == _K_CLOWN:
        x = start_x if start_x is not None else (
            random.uniform(3.0, cols - 4.0) if open_water
            else (random.uniform(2.5, 8.0) if hi else random.uniform(2.0, 6.5))
        )
        y = start_y if start_y is not None else (
            _pick_lane_y(3.0, rows - 4.0, swimmers, schools) if open_water
            else (_pick_lane_y(11.0, 16.0, swimmers, schools) if hi else _pick_lane_y(5.5, 9.0, swimmers, schools))
        )
        spd = random.uniform(1.2, 1.8) if hi else random.uniform(0.9, 1.2)
        return [kind, d, x, y, y, spd, random.uniform(0.0, 6.28), 0, random.uniform(1.5, 4.0), 0.0]

    if kind == _K_SEAHORSE:
        # Keep bobbing higher (y=13.5..19.5) so Seahorse never merges into orange Staghorn coral
        home_x = start_x if start_x is not None else (
            random.uniform(3.0, cols - 4.0) if open_water
            else (random.uniform(15.5, 18.0) if random.randint(0, 1) == 0 else random.uniform(2.0, 4.5))
        )
        y = start_y if start_y is not None else (
            _pick_lane_y(4.0, rows - 4.5, swimmers, schools) if open_water
            else _pick_lane_y(14.0, 19.5, swimmers, schools)
        )
        return [kind, -1 if home_x > cols * 0.5 else 1, home_x, y, y, 0.35,
                random.uniform(0.0, 6.28), 0, 0.0, home_x]

    if kind == _K_JELLY_A or kind == _K_JELLY_B:
        x = start_x if start_x is not None else random.uniform(3.0, cols - 4.0)
        y = start_y if start_y is not None else _pick_lane_y(
            4.0 if open_water else rows * 0.42, surf_lim - 2.0, swimmers, schools
        )
        spd = random.uniform(0.24, 0.46) if hi else random.uniform(0.18, 0.30)
        return [kind, d, x, y, y, spd, random.uniform(0.0, 6.28), 0, 0.0, 0.0]

    if kind == _K_TURTLE:
        y = start_y if start_y is not None else _pick_lane_y(
            max(4.5, rows - 9.0) if open_water else (rows - 11.5), surf_lim - 1.0, swimmers, schools
        )
        x = start_x if start_x is not None else (-6.0 if d == 1 else cols + 6.0)
        spd = random.uniform(0.90, 1.30)
        return [kind, d, x, y, y, spd, random.uniform(0.0, 6.28), 0, 0.0, 0.0]

    if kind == _K_OCTO:
        x = start_x if start_x is not None else random.uniform(5.0, cols - 5.0)
        y = start_y if start_y is not None else (
            random.uniform(3.0, 7.5) if open_water else random.uniform(5.5, 9.5)
        )
        spd = random.uniform(0.65, 1.05)
        return [kind, d, x, y, y, spd, random.uniform(0.0, 6.28), 0, random.uniform(5.0, 10.0), 0.0]

    # Reef cruisers: TANG, IDOL, GRAMMA, PUFFER
    if kind == _K_TANG:
        y = start_y if start_y is not None else _pick_lane_y(
            lo_y + 1.5 if open_water else 14.5, surf_lim - 1.5, swimmers, schools
        )
        spd = random.uniform(1.5, 2.2)
    elif kind == _K_IDOL:
        y = start_y if start_y is not None else _pick_lane_y(
            lo_y + 1.0 if open_water else 13.0, surf_lim - 2.0, swimmers, schools
        )
        spd = random.uniform(1.15, 1.65)
    elif kind == _K_PUFFER:
        y = start_y if start_y is not None else (
            _pick_lane_y(3.5, rows - 3.5, swimmers, schools) if open_water
            else (_pick_lane_y(11.0, 20.5, swimmers, schools) if hi else _pick_lane_y(6.0, 11.0, swimmers, schools))
        )
        spd = random.uniform(1.0, 1.45) if hi else random.uniform(0.7, 1.0)
    else:  # GRAMMA
        y = start_y if start_y is not None else (
            _pick_lane_y(3.0, rows - 3.5, swimmers, schools) if open_water
            else (_pick_lane_y(10.0, 18.5, swimmers, schools) if hi else _pick_lane_y(5.5, 11.0, swimmers, schools))
        )
        spd = random.uniform(1.4, 2.0) if hi else random.uniform(1.0, 1.4)
    x = start_x if start_x is not None else (-4.5 if d == 1 else cols + 4.5)
    return [kind, d, x, y, y, spd, random.uniform(0.0, 6.28), 0, 0.0, 0.0]


def _pick_swimmer_kind(swimmers, hi):
    """Pick a diverse creature species avoiding excessive duplicates."""
    counts = [0] * 10
    for s in swimmers:
        counts[s[0]] += 1
    if not hi:
        pool = (_K_CLOWN, _K_GRAMMA, _K_PUFFER, _K_JELLY_A)
    else:
        pool = (
            _K_TANG, _K_IDOL, _K_GRAMMA, _K_PUFFER,
            _K_JELLY_A, _K_JELLY_B, _K_TURTLE, _K_OCTO,
            _K_CLOWN, _K_SEAHORSE,
        )
    # Prefer species currently absent (cap turtle/octo/clown/seahorse/jelly at 1)
    cands = []
    for k in pool:
        lim = 1 if k in (_K_CLOWN, _K_TURTLE, _K_SEAHORSE, _K_OCTO, _K_JELLY_A, _K_JELLY_B) else 2
        if counts[k] < lim:
            cands.append(k)
            if counts[k] == 0:
                cands.append(k)  # 2x weight for absent species
    if not cands:
        return _K_GRAMMA if not hi else _K_TANG
    return cands[random.randint(0, len(cands) - 1)]


def _spawn_school(cols, rows, hi, start_x=None, force_dir=None, pal=None, swimmers=(), schools=(), open_water=False):
    p = pal if pal is not None else random.randint(0, 2)
    d = force_dir if force_dir is not None else (1 if random.randint(0, 1) == 0 else -1)
    spd = random.uniform(1.9, 2.6) if hi else random.uniform(1.2, 1.7)
    y = (_pick_lane_y(3.5, rows - 3.5, swimmers, schools) if open_water
         else (_pick_lane_y(12.0, rows - 9.0, swimmers, schools) if hi
               else _pick_lane_y(6.5, rows - 3.8, swimmers, schools)))
    x = start_x if start_x is not None else (-6.0 if d == 1 else cols + 6.0)
    count = random.randint(4, 6) if hi else 3
    members = []
    for i in range(count):
        ox = -d * (0.85 * i + random.uniform(0.0, 0.8)) * (0.9 if hi else 0.55)
        oy = random.uniform(-1.6, 1.6) if hi else random.uniform(-0.8, 0.8)
        members.append((ox, oy, random.uniform(0.0, 6.28)))
    # [pal, dir, x, y, base_y, spd, phase, members]
    return [p, d, x, y, y, spd, random.uniform(0.0, 6.28), members]


def _spawn_egg(cols, rows, hi, is_dark, force_kind=None, open_water=False):
    """Create one Easter Egg: [kind, dir, x, y, vx, vy, age, aux]."""
    if force_kind is not None:
        kind = force_kind
    elif open_water:
        bag = (_E_SUB, _E_ANGLER, _E_ANGLER, _E_DIVER) if is_dark > 0.5 else (_E_SUB, _E_ANGLER, _E_DIVER)
        kind = bag[random.randint(0, len(bag) - 1)]
    elif not hi:
        # Compact eggs suited to 11x16
        kind = (_E_BOTTLE, _E_FLYING, _E_ANGLER)[random.randint(0, 2)]
    else:
        # 2.5x anglerfish weight in dark moods
        if is_dark > 0.5:
            bag = (_E_SUB, _E_CHEST, _E_ANGLER, _E_ANGLER, _E_ANGLER, _E_DIVER, _E_FLYING, _E_BOTTLE)
        else:
            bag = (_E_SUB, _E_CHEST, _E_ANGLER, _E_DIVER, _E_FLYING, _E_BOTTLE)
        kind = bag[random.randint(0, len(bag) - 1)]

    d = 1 if random.randint(0, 1) == 0 else -1
    if kind == _E_SUB:
        x = -7.0 if d == 1 else cols + 7.0
        y = random.uniform(5.0, rows - 5.0) if open_water else random.uniform(17.5, rows - 8.0)
        return [kind, d, x, y, d * 1.45, 0.0, 0.0, 0.0]
    if kind == _E_CHEST:
        return [kind, 1, 8.0, 2.0, 0.0, 0.0, 0.0, 0.0]
    if kind == _E_ANGLER:
        x = -5.0 if d == 1 else cols + 5.0
        y = (random.uniform(4.5, rows - 4.5) if open_water
             else (random.uniform(11.5, rows - 10.5) if hi else random.uniform(6.0, rows - 5.5)))
        return [kind, d, x, y, d * 1.05, 0.0, 0.0, 0.0]
    if kind == _E_DIVER:
        x = -6.5 if d == 1 else cols + 6.5
        y = random.uniform(5.0, rows - 5.0) if open_water else random.uniform(16.0, rows - 8.5)
        return [kind, d, x, y, d * 1.35, 0.0, 0.0, 0.0]
    if kind == _E_FLYING:
        # Launches from midwater, breaches 3-4 sky rows cleanly without clipping top row
        x = 1.5 if d == 1 else cols - 2.5
        y = rows * 0.50
        vx = d * (5.2 if hi else 3.4)
        grav = 11.5 if hi else 9.0
        rise = max(2.5, (rows - 2.1) - y)
        vy = math.sqrt(2.0 * grav * rise)
        return [kind, d, x, y, vx, vy, 0.0, 0.0]  # aux: breach bitmask (1=up, 2=down)
    # _E_BOTTLE
    x = -4.0 if d == 1 else cols + 4.0
    return [kind, d, x, rows - 4.2, d * 0.95, 0.0, 0.0, 0.0]


def _render_swimmer(fb, hdr, cols, rows, hi, s, t):
    kind, d, cx, cy, _, _, phase, state, _, _ = s
    flip = d < 0
    ix = int(round(cx))
    iy = int(round(cy))

    if kind == _K_JELLY_A or kind == _K_JELLY_B:
        # Pulsing bell + procedural waving tentacles
        pulse = math.sin(t * 2.4 + phase)
        fr = 1 if pulse > 0.25 else 0
        if not hi:
            spr = _S_JELLY_LO
        else:
            spr = _S_JELLY_A if kind == _K_JELLY_A else _S_JELLY_B
        w, h, _ = spr
        x0 = ix - (w >> 1)
        y0 = iy - (h >> 1)
        _blit(fb, hdr, cols, rows, spr, fr, x0, y0, False)
        # 3 procedural waving tentacle strands hanging below bell
        pal = _PAL
        tci = 17 if kind == _K_JELLY_A else 20
        tr, tg, tb = pal[tci * 3], pal[tci * 3 + 1], pal[tci * 3 + 2]
        t_len = 4 if hi else 2
        offsets = (-1, 0, 1) if hi else (-1, 1)
        for idx, ox in enumerate(offsets):
            for ty in range(1, t_len + 1):
                wob = int(round(math.sin(t * 3.8 + phase + idx * 1.7 - ty * 0.9) * 0.65))
                px = ix + ox + wob
                py = y0 - ty
                if ty == t_len:
                    _blend_px(fb, cols, rows, px, py, tr, tg, tb, 0.62, False)
                else:
                    _set_px(fb, cols, rows, px, py, tr, tg, tb)
        return

    if kind == _K_PUFFER:
        if state == 2:
            spr = _S_PUFF_2
            fr = 0
        elif state == 1 or state == 3:
            spr = _S_PUFF_1
            fr = 0
        else:
            spr = _S_PUFF_0
            fr = 1 if math.sin(t * 6.5 + phase) > 0.0 else 0
        w, h, _ = spr
        _blit(fb, hdr, cols, rows, spr, fr, ix - (w >> 1), iy - (h >> 1), flip)
        return

    if kind == _K_OCTO:
        if state == 1:  # jetting streamlined
            fr = 2
        else:
            fr = 1 if math.sin(t * 3.2 + phase) > 0.0 else 0
        w, h, _ = _S_OCTO
        _blit(fb, hdr, cols, rows, _S_OCTO, fr, ix - (w >> 1), iy - (h >> 1), flip)
        return

    spr = _SWIM_SPR[kind]
    w, h, _ = spr
    if kind == _K_TURTLE:
        fr = 1 if math.sin(t * 2.2 + phase) > 0.0 else 0
    elif kind == _K_IDOL:
        fr = 1 if math.sin(t * 2.6 + phase) > 0.0 else 0
    elif kind == _K_SEAHORSE:
        fr = 1 if math.sin(t * 7.5 + phase) > 0.0 else 0
    else:
        fr = 1 if math.sin(t * 6.5 + phase) > 0.0 else 0
    _blit(fb, hdr, cols, rows, spr, fr, ix - (w >> 1), iy - (h >> 1), flip)


def _render_egg(fb, hdr, cols, rows, egg, t, surf_i):
    kind, d, ex, ey, _, _, age, _ = egg
    flip = d < 0
    ix = int(round(ex))
    iy = int(round(ey))

    if kind == _E_SUB:
        fr = 1 if (int(t * 10.0) & 1) else 0
        w, h, _ = _S_SUB
        _blit(fb, hdr, cols, rows, _S_SUB, fr, ix - (w >> 1), iy - (h >> 1), flip)
    elif kind == _E_CHEST:
        is_open = 1.6 <= age <= 7.2
        _blit(fb, hdr, cols, rows, _S_CHEST, 1 if is_open else 0, ix, iy, False)
        if is_open:
            # Upward golden shimmer beams & sparkle
            for k in range(3):
                sx = ix + 1 + k * 2
                sy_off = int((age * 4.5 + k * 1.4) % 5.0)
                py = iy + 6 + sy_off
                fade = 0.52 * (1.0 - sy_off * 0.17)
                _blend_px(fb, cols, rows, sx, py, 255, 224, 90, fade, True)
                if sy_off == 1:
                    _add_hdr(hdr, cols, rows, sx, py, 60, 52, 22)
    elif kind == _E_ANGLER:
        fr = 1 if math.sin(t * 4.2) > 0.0 else 0
        w, h, _ = _S_ANGLER
        _blit(fb, hdr, cols, rows, _S_ANGLER, fr, ix - (w >> 1), iy - (h >> 1), flip)
    elif kind == _E_DIVER:
        fr = 1 if math.sin(t * 4.8) > 0.0 else 0
        w, h, _ = _S_DIVER
        x0 = ix - (w >> 1)
        y0 = iy - (h >> 1)
        # Soft additive warm headlamp cone 4-5px ahead of forehead lamp
        lamp_x = (x0 + 8) if not flip else (x0 + 1)
        lamp_y = y0 + 3
        for dist in range(1, 6):
            bx = lamp_x + d * dist
            half_h = 0 if dist == 1 else (1 if dist <= 3 else 2)
            base_a = 0.34 - dist * 0.055
            for dy in range(-half_h, half_h + 1):
                a = base_a * (1.0 if dy == 0 else 0.58)
                _blend_px(fb, cols, rows, bx, lamp_y + dy, 255, 244, 178, a, True)
        _blit(fb, hdr, cols, rows, _S_DIVER, fr, x0, y0, flip)
    elif kind == _E_FLYING:
        fr = 1 if (int(t * 14.0) & 1) else 0
        w, h, _ = _S_FLYING
        _blit(fb, hdr, cols, rows, _S_FLYING, fr, ix - (w >> 1), iy - (h >> 1), flip)
    elif kind == _E_BOTTLE:
        cx_c = 0 if ix < 0 else (cols - 1 if ix >= cols else ix)
        by = surf_i[cx_c] - 2
        w, h, _ = _S_BOTTLE
        _blit(fb, hdr, cols, rows, _S_BOTTLE, 0, ix - (w >> 1), by, flip)


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    ctx.set_brightness(BRIGHTNESS)
    ctx.out.hue_guard = True

    open_water = cols >= 24 and rows < 28
    hi = (cols >= 20 and rows >= 28) or open_water
    surf_base = float(rows) if open_water else ((rows - 4.2) if hi else (rows - 2.0))
    wave_amp = 0.0 if open_water else (1.0 if hi else 0.55)

    # Precomputed per-column & per-row integer Q8 tables for viper water pass
    col_x1 = tuple(c * 0.45 for c in range(cols))
    col_x2 = tuple(c * 0.90 for c in range(cols))
    col_tbl = array("i", [0] * (cols * 5))
    for c in range(cols):
        cb = c * 5
        col_tbl[cb] = int(round(math.sin(c * 0.62) * 256.0))
        col_tbl[cb + 1] = int(round(math.cos(c * 0.62) * 256.0))
        col_tbl[cb + 2] = int(round(math.sin(c * 0.47) * 256.0))
        col_tbl[cb + 3] = int(round(math.cos(c * 0.47) * 256.0))
        col_tbl[cb + 4] = int(round(c * 0.90 * _RAD_U8)) & 255

    inv_wb = 1.0 / max(1.0, (rows - 1.0) if open_water else (surf_base - 2.0))
    row_tbl = array("i", [0] * (rows * 4))
    for r in range(rows):
        yn = max(0.0, min(1.0, (r if open_water else (r - 2.0)) * inv_wb))
        rb = r << 2
        row_tbl[rb] = int(round(yn * 256.0))
        row_tbl[rb + 1] = int(round((0.18 + 0.82 * yn) * 256.0))
        row_tbl[rb + 2] = int(round((rows - r) * 0.298 * _RAD_U8)) & 255
        row_tbl[rb + 3] = int(round((rows - r) * 0.176 * _RAD_U8)) & 255

    if open_water:
        sand_h = bytearray(cols)
    elif hi:
        sand_h = bytearray(2 + (1 if ((c + 1) % 6) in (1, 2, 3) else 0) for c in range(cols))
    else:
        sand_h = bytearray(1 + (1 if (c % 4) in (1, 2) else 0) for c in range(cols))
    sand_top = bytearray(1 if (((c * 5 + 1) % 3) == 0 or (c & 1) == 0) else 0 for c in range(cols))

    # Kelp layouts per decor preset: (base_col, height, phase, sway_amp)
    if open_water:
        kelp_coral = kelp_lush = kelp_sunken = ()
    elif hi:
        kelp_coral = ((1, 8, 0.2, 0.75), (5, 10, 1.6, 0.85), (17, 9, 2.7, 0.80), (19, 11, 0.9, 0.90))
        kelp_lush = (
            (1, 13, 0.2, 1.05), (3, 15, 1.4, 1.15), (6, 11, 2.6, 0.90),
            (15, 12, 3.3, 0.95), (17, 16, 0.8, 1.15), (19, 14, 2.1, 1.05),
        )
        kelp_sunken = ((1, 7, 0.3, 0.70), (5, 8, 1.9, 0.75), (19, 9, 1.1, 0.85))
    else:
        kelp_coral = ((1, 5, 0.2, 0.55), (9, 6, 1.8, 0.60))
        kelp_lush = ((1, 7, 0.2, 0.70), (3, 6, 1.4, 0.65), (8, 7, 2.3, 0.70), (9, 8, 0.9, 0.75))
        kelp_sunken = ((1, 5, 0.4, 0.55), (9, 5, 1.6, 0.55))

    # Pre-warm ecosystem with 4 spacious, non-overlapping lanes across t=0..7s
    if open_water:
        swimmers = [
            _spawn_swimmer(_K_CLOWN, cols, rows, hi, start_x=5.0, start_y=4.5, force_dir=1, open_water=True),
            _spawn_swimmer(_K_TANG, cols, rows, hi, start_x=9.0, start_y=11.0, force_dir=1, open_water=True),
            _spawn_swimmer(_K_TURTLE, cols, rows, hi, start_x=cols - 8.0, start_y=15.5, force_dir=-1, open_water=True),
            _spawn_swimmer(_K_JELLY_A, cols, rows, hi, start_x=cols - 6.0, start_y=10.5, force_dir=-1, open_water=True),
        ]
        swimmers[1][5] = 1.25
        swimmers[2][5] = 0.85
        swimmers[3][5] = 0.20
        schools = [
            _spawn_school(cols, rows, hi, start_x=cols - 5.0, force_dir=-1, pal=0, open_water=True),
        ]
        schools[0][3] = 7.5
        schools[0][4] = 7.5
        schools[0][5] = 1.55
        schools[0][7] = schools[0][7][:4]
        crab = [9.5, 1, 0.0, 0.0]
    elif hi:
        swimmers = [
            _spawn_swimmer(_K_CLOWN, cols, rows, hi, start_x=4.5, start_y=12.5, force_dir=1),
            _spawn_swimmer(_K_TANG, cols, rows, hi, start_x=3.5, start_y=18.5, force_dir=1),
            _spawn_swimmer(_K_TURTLE, cols, rows, hi, start_x=15.0, start_y=23.2, force_dir=-1),
            _spawn_swimmer(_K_JELLY_A, cols, rows, hi, start_x=16.5, start_y=17.5, force_dir=-1),
        ]
        swimmers[1][5] = 1.15  # Tang glides cleanly across left->center
        swimmers[2][5] = 0.78  # Turtle glides calmly across high lane
        swimmers[3][5] = 0.16  # Jellyfish pulses gently in right-midwater
        schools = [
            _spawn_school(cols, rows, hi, start_x=18.0, force_dir=-1, pal=0),
        ]
        schools[0][3] = 13.0
        schools[0][4] = 13.0
        schools[0][5] = 1.45
        schools[0][7] = schools[0][7][:4]
        # Crab: [x, dir, pause_t, wave_t]
        crab = [9.5, 1, 0.0, 0.0]
    else:
        # 11x16: keep uncluttered with 1 lower swimmer + 1 upper 3-fish school + mini crab
        swimmers = [
            _spawn_swimmer(_K_CLOWN, cols, rows, hi, start_x=3.5, start_y=6.0, force_dir=1),
        ]
        schools = [_spawn_school(cols, rows, hi, start_x=8.5, force_dir=-1, pal=0)]
        schools[0][3] = 11.2
        schools[0][4] = 11.2
        schools[0][5] = 1.15
        schools[0][7] = schools[0][7][:3]
        crab = [5.5, 1, 0.0, 0.0]

    bubbles = []
    if ctx.param("bubbles", True):
        nb = 5 if hi else 3
        for i in range(nb):
            by = (1.5 + (rows - 3.0) * (i + 0.4) / nb) if open_water else (4.0 + (surf_base - 6.0) * (i + 0.4) / nb)
            bubbles.append(_spawn_bubble(cols, hi, start_y=by, open_water=open_water))

    flakes = []     # [x, y, vy, phase]
    ink_puffs = []  # [x, y, age, max_age]
    splashes = []   # [x, y, vx, vy, age]
    nibbles = []    # [x, y, age]
    egg = None

    # Habitat resident timers (moray eel in left cave, giant pearl clam on right)
    moray_phase = 0.0   # 0 = hidden, >0 active cycle (duration 6.0s)
    next_moray_t = random.uniform(14.0, 24.0)
    clam_phase = 0.0    # 0 = closed, >0 open cycle (duration 5.5s)
    clam_bubbled = False
    next_clam_t = random.uniform(10.0, 18.0)

    next_bubble_t = 0.7
    next_swim_t = random.uniform(5.0, 9.0)
    next_school_t = random.uniform(9.0, 15.0)
    next_feed_t = random.uniform(20.0, 32.0)
    next_egg_t = random.uniform(45.0, 75.0)
    prev_feeding = None
    prev_surprises = None

    mood_rgb = bytearray(24)
    surf_y = [float(rows + 1.0) if open_water else 0.0] * cols
    surf_i = bytearray([rows] * cols) if open_water else bytearray(cols)
    hdr_px = array("H", [0] * 6)
    w_par = array("i", [rows, cols, 0, 0, 0, 0, 0, 0, 0])
    w_bufs = (fb, mood_rgb, surf_i, sand_h, sand_top, col_tbl, row_tbl, SIN_LUT, _BEAM_Q8, hdr_px)
    water_pass = _water_pass
    sin = math.sin
    cos = math.cos
    last_ms = ctx.now_ms()
    sim_t = 0.0

    while True:
        now_ms = ctx.now_ms()
        dt_ms = lumitron_run.ticks_diff(now_ms, last_ms)
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 250:
            dt_ms = 250
        last_ms = now_ms

        speed = ctx.param("speed", 1.0)
        if speed < 0.1:
            speed = 0.1
        elif speed > 3.0:
            speed = 3.0
        dt = (dt_ms / 1000.0) * speed
        sim_t += dt

        mood_key = ctx.param("mood", "auto")
        life_key = ctx.param("life", "lively")
        decor_key = ctx.param("decor", "coral")
        feed_key = ctx.param("feeding", "auto")
        surp_key = ctx.param("surprises", "rare")
        show_bubbles = ctx.param("bubbles", True)

        # React promptly when user switches feeding/surprises to active modes live
        if feed_key != prev_feeding:
            if feed_key == "frenzy" and next_feed_t > sim_t + 1.2:
                next_feed_t = sim_t + 0.6
            elif feed_key == "auto" and next_feed_t > sim_t + 40.0:
                next_feed_t = sim_t + random.uniform(22.0, 34.0)
            prev_feeding = feed_key
        if surp_key != prev_surprises:
            if surp_key == "often" and next_egg_t > sim_t + 4.0:
                next_egg_t = sim_t + 2.0
            elif surp_key == "rare" and next_egg_t > sim_t + 110.0:
                next_egg_t = sim_t + random.uniform(55.0, 95.0)
            prev_surprises = surp_key

        lcfg = _LIFE_CFG.get(life_key, _LIFE_CFG["lively"])
        max_swim = lcfg[1] if hi else lcfg[0]
        max_schools = lcfg[3] if hi else lcfg[2]
        spawn_mul = lcfg[4]

        # Compute mood palette & undulating water surface
        caustic_amp, decor_mix, is_dark = _mood_colors(sim_t, mood_key, mood_rgb)
        if not open_water:
            for c in range(cols):
                sy_v = surf_base + (0.70 * sin(col_x1[c] + sim_t * 1.4) +
                                    0.35 * cos(col_x2[c] - sim_t * 2.1)) * wave_amp
                surf_y[c] = sy_v
                si = int(round(sy_v))
                if si >= rows:
                    si = rows - 1
                elif si < 2:
                    si = 2
                surf_i[c] = si

        # --- Update food flakes ---
        if feed_key == "off":
            if flakes:
                flakes = []
        else:
            if sim_t >= next_feed_t:
                nf = random.randint(5, 7) if hi else random.randint(3, 4)
                cx_drop = random.uniform(4.0, cols - 5.0)
                for _ in range(nf):
                    fx = cx_drop + random.uniform(-3.0, 3.0)
                    if fx < 1.5:
                        fx = 1.5
                    elif fx > cols - 2.5:
                        fx = cols - 2.5
                    flakes.append([fx, (rows - 0.5) if open_water else (surf_base - 1.0 - random.uniform(0.0, 1.5)),
                                   random.uniform(1.1, 1.7), random.uniform(0.0, 6.28)])
                if feed_key == "frenzy":
                    next_feed_t = sim_t + random.uniform(5.0, 8.0)
                else:
                    next_feed_t = sim_t + random.uniform(26.0, 42.0)

            dead = False
            flake_floor = -0.5 if open_water else 3.0
            for f in flakes:
                f[1] -= f[2] * dt
                f[0] += sin(sim_t * 2.4 + f[3]) * 0.55 * dt
                if f[1] <= flake_floor:
                    f[2] = 0.0
                    dead = True
            if dead:
                flakes = [f for f in flakes if f[2] > 0.0]

        # --- Update bubbles ---
        if show_bubbles:
            if sim_t >= next_bubble_t:
                bubbles.append(_spawn_bubble(cols, hi, open_water=open_water))
                next_bubble_t = sim_t + (random.uniform(0.9, 1.9) if hi else random.uniform(1.5, 2.8))
            dead = False
            for b in bubbles:
                b[1] += b[2] * dt
                b[0] += sin(sim_t * b[3] + b[4]) * 0.45 * dt
                bx_i = int(round(b[0]))
                if bx_i < 0:
                    bx_i = 0
                elif bx_i >= cols:
                    bx_i = cols - 1
                if b[1] >= surf_y[bx_i] - 0.8:
                    b[2] = 0.0
                    dead = True
            if dead:
                bubbles = [b for b in bubbles if b[2] > 0.0]
        elif bubbles:
            bubbles = []

        # --- Update habitat residents (Moray Eel & Pearl Clam) ---
        if hi and not open_water:
            if moray_phase > 0.0:
                moray_phase += dt
                if moray_phase >= 6.0:
                    moray_phase = 0.0
                    next_moray_t = sim_t + random.uniform(20.0, 34.0)
            elif sim_t >= next_moray_t:
                moray_phase = 0.01

            if clam_phase > 0.0:
                clam_phase += dt
                if not clam_bubbled and clam_phase >= 1.2 and show_bubbles:
                    bubbles.append(_spawn_bubble(cols, hi, ax=17.0, start_y=4.0))
                    clam_bubbled = True
                if clam_phase >= 5.5:
                    clam_phase = 0.0
                    clam_bubbled = False
                    next_clam_t = sim_t + random.uniform(18.0, 28.0)
            elif sim_t >= next_clam_t:
                clam_phase = 0.01

        # --- Update Sand Crab ---
        chest_active = egg is not None and egg[0] == _E_CHEST
        crab_lo = (3.5 if chest_active else 6.5) if hi else 3.5
        crab_hi = (5.0 if chest_active else 13.0) if hi else 7.5
        if crab[2] > 0.0:
            crab[2] -= dt
            if crab[3] > 0.0:
                crab[3] -= dt
        else:
            crab[0] += crab[1] * (1.25 if hi else 0.85) * dt
            if crab[0] <= crab_lo:
                crab[0] = crab_lo
                crab[1] = 1
                crab[2] = random.uniform(1.2, 2.8)
                crab[3] = 1.1 if random.random() < 0.65 else 0.0
            elif crab[0] >= crab_hi:
                crab[0] = crab_hi
                crab[1] = -1
                crab[2] = random.uniform(1.2, 2.8)
                crab[3] = 1.1 if random.random() < 0.65 else 0.0
            elif random.random() < 0.008:
                crab[2] = random.uniform(0.9, 1.8)
                crab[3] = 0.9

        # --- Spawn swimmers & schools ---
        if sim_t >= next_swim_t:
            if len(swimmers) < max_swim:
                swimmers.append(_spawn_swimmer(
                    _pick_swimmer_kind(swimmers, hi), cols, rows, hi,
                    swimmers=swimmers, schools=schools, open_water=open_water
                ))
            next_swim_t = sim_t + random.uniform(4.5, 8.5) * spawn_mul

        if sim_t >= next_school_t:
            if len(schools) < max_schools:
                schools.append(_spawn_school(cols, rows, hi, swimmers=swimmers, schools=schools,
                                             open_water=open_water))
            next_school_t = sim_t + random.uniform(9.0, 16.0) * spawn_mul

        # --- Update swimmers ---
        dead = False
        surf_ceil = (rows - 1.5) if open_water else (surf_base - (3.5 if hi else 2.2))
        for s in swimmers:
            kind = s[0]
            # Feeding attraction for reef fish
            ate = False
            if flakes and kind in (_K_CLOWN, _K_TANG, _K_IDOL, _K_GRAMMA, _K_PUFFER):
                if not (kind == _K_PUFFER and s[7] != 0):
                    best_f = None
                    best_d2 = 56.0  # ~7.5 px radius
                    for f in flakes:
                        if f[2] <= 0.0:
                            continue
                        dx = f[0] - s[2]
                        dy = f[1] - s[3]
                        d2 = dx * dx + dy * dy
                        if d2 < best_d2:
                            best_d2 = d2
                            best_f = f
                    if best_f is not None:
                        dx = best_f[0] - s[2]
                        dy = best_f[1] - s[3]
                        dist = math.sqrt(best_d2)
                        if dist < 1.65:
                            best_f[2] = 0.0
                            nibbles.append([best_f[0], best_f[1], 0.0])
                        else:
                            s[1] = 1 if dx >= 0.0 else -1
                            step = (s[5] * 1.45) * dt / dist
                            s[2] += dx * step
                            s[3] += dy * step
                            s[4] = s[3]
                        ate = True

            if not ate:
                if kind == _K_CLOWN:
                    # Territory darting near left anemone (wider range in open water)
                    clown_hi = (cols - 3.0) if open_water else (9.5 if hi else 7.5)
                    s[8] -= dt
                    if s[8] <= 0.0:
                        s[8] = random.uniform(1.6, 3.6)
                        if s[2] > clown_hi - 1.0:
                            s[1] = -1
                        elif s[2] < 2.5:
                            s[1] = 1
                        else:
                            s[1] = -s[1]
                    s[2] += s[1] * s[5] * dt
                    s[3] = s[4] + sin(sim_t * 2.1 + s[6]) * (1.0 if hi else 0.6)
                    if s[2] < 2.0:
                        s[2] = 2.0
                        s[1] = 1
                    elif s[2] > clown_hi:
                        s[2] = clown_hi
                        s[1] = -1
                elif kind == _K_SEAHORSE:
                    # Gentle vertical bobbing near kelp home_x (s[9])
                    s[2] = s[9] + sin(sim_t * 0.7 + s[6]) * 0.9
                    s[3] = s[4] + sin(sim_t * 1.1 + s[6]) * 2.2
                elif kind == _K_JELLY_A or kind == _K_JELLY_B:
                    # Pulse-thrust upward on contraction, drift softly downward on expansion
                    pulse = sin(sim_t * 2.4 + s[6])
                    vy = (1.65 * pulse) if pulse > 0.0 else (0.75 * pulse)
                    s[3] += vy * dt
                    s[2] += s[1] * s[5] * dt
                    if s[3] > surf_ceil - 1.5:
                        s[3] = surf_ceil - 1.5
                    elif s[3] < (3.5 if open_water else (9.5 if hi else 5.5)):
                        s[3] = 3.5 if open_water else (9.5 if hi else 5.5)
                    if (s[1] == 1 and s[2] > cols + 4.0) or (s[1] == -1 and s[2] < -4.0):
                        s[1] = 0
                        dead = True
                elif kind == _K_PUFFER:
                    # Proximity inflation state machine: 0=normal, 1=half-up, 2=full, 3=half-dn
                    if s[7] == 0:
                        if s[9] > 0.0:
                            s[9] -= dt  # cooldown
                        else:
                            for o in swimmers:
                                if o is s or o[1] == 0:
                                    continue
                                dx = o[2] - s[2]
                                dy = o[3] - s[3]
                                if dx * dx + dy * dy < 20.25:  # 4.5 px
                                    s[7] = 1
                                    s[8] = 0.25
                                    break
                        s[2] += s[1] * s[5] * dt
                        s[3] = s[4] + sin(sim_t * 1.5 + s[6]) * 0.85
                    else:
                        s[8] -= dt
                        s[2] += s[1] * (s[5] * 0.18) * dt
                        s[3] = s[4] + sin(sim_t * 3.0 + s[6]) * 0.45
                        if s[8] <= 0.0:
                            if s[7] == 1:
                                s[7] = 2
                                s[8] = 3.0
                            elif s[7] == 2:
                                s[7] = 3
                                s[8] = 0.25
                            else:
                                s[7] = 0
                                s[9] = 4.5
                    if (s[1] == 1 and s[2] > cols + 5.0) or (s[1] == -1 and s[2] < -5.0):
                        s[1] = 0
                        dead = True
                elif kind == _K_OCTO:
                    # Perch/crawl near reef, then jet diagonally up leaving dark ink puff
                    s[8] -= dt
                    if s[7] == 0:
                        s[2] += s[1] * s[5] * dt
                        s[3] = s[4] + sin(sim_t * 1.8 + s[6]) * 0.4
                        if s[2] < 4.0:
                            s[2] = 4.0
                            s[1] = 1
                        elif s[2] > cols - 4.5:
                            s[2] = cols - 4.5
                            s[1] = -1
                        if s[8] <= 0.0:
                            s[7] = 1
                            s[8] = 1.25
                            ink_puffs.append([s[2], s[3], 0.0, 1.65])
                    else:
                        s[2] += s[1] * 3.4 * dt
                        s[3] += 3.8 * dt
                        if s[3] > surf_ceil - 2.0:
                            s[3] = surf_ceil - 2.0
                        if s[8] <= 0.0:
                            s[7] = 0
                            octo_lo = 3.5 if open_water else 6.0
                            octo_hi = min(9.5, rows * 0.45) if open_water else 10.0
                            s[4] = max(octo_lo, min(octo_hi, s[3] - 4.5))
                            s[3] = s[4]
                            s[8] = random.uniform(6.0, 11.0)
                            if s[2] < -4.0 or s[2] > cols + 4.0:
                                s[1] = 0
                                dead = True
                elif kind == _K_TURTLE:
                    stroke = sin(sim_t * 2.2 + s[6])
                    s[2] += s[1] * s[5] * (1.0 + 0.30 * (stroke if stroke > 0.0 else 0.0)) * dt
                    s[3] = s[4] + sin(sim_t * 0.55 + s[6]) * 1.6
                    if (s[1] == 1 and s[2] > cols + 7.0) or (s[1] == -1 and s[2] < -7.0):
                        s[1] = 0
                        dead = True
                else:
                    # TANG, IDOL, GRAMMA
                    sw_amp = 1.35 if kind == _K_TANG else (1.1 if kind == _K_IDOL else 0.9)
                    s[2] += s[1] * s[5] * dt
                    s[3] = s[4] + sin(sim_t * 1.4 + s[6]) * sw_amp
                    if (s[1] == 1 and s[2] > cols + 5.0) or (s[1] == -1 and s[2] < -5.0):
                        s[1] = 0
                        dead = True

        if dead:
            swimmers = [s for s in swimmers if s[1] != 0]
        if flakes:
            flakes = [f for f in flakes if f[2] > 0.0]

        # --- Update schools ---
        dead = False
        for sc in schools:
            glide = 1.0 + 0.25 * sin(sim_t * 2.4 + sc[6])
            sc[2] += sc[1] * (sc[5] * glide) * dt
            sc[3] = sc[4] + sin(sim_t * 1.0 + sc[6]) * (2.2 if hi else 1.2)
            if (sc[1] == 1 and sc[2] > cols + 9.0) or (sc[1] == -1 and sc[2] < -9.0):
                sc[1] = 0
                dead = True
        if dead:
            schools = [sc for sc in schools if sc[1] != 0]

        # --- Update Easter Eggs (max 1 active) ---
        if surp_key == "off":
            egg = None
        else:
            if egg is None and sim_t >= next_egg_t:
                egg = _spawn_egg(cols, rows, hi, is_dark, open_water=open_water)
                if surp_key == "often":
                    next_egg_t = sim_t + random.uniform(16.0, 28.0)
                else:
                    next_egg_t = sim_t + random.uniform(65.0, 110.0)
            if egg is not None:
                ek = egg[0]
                egg[6] += dt
                if ek == _E_CHEST:
                    if 1.6 <= egg[6] <= 1.75 and egg[7] == 0.0 and show_bubbles:
                        egg[7] = 1.0
                        for bx_o in (9.0, 11.0, 13.0):
                            bubbles.append(_spawn_bubble(cols, hi, ax=bx_o, start_y=6.5))
                    if egg[6] >= 9.0:
                        egg = None
                elif ek == _E_FLYING:
                    prev_y = egg[3]
                    egg[2] += egg[4] * dt
                    egg[3] += egg[5] * dt
                    egg[5] -= (11.5 if hi else 9.0) * dt  # gravity arc
                    # Breach & splash detection
                    cx_i = int(round(egg[2]))
                    if 0 <= cx_i < cols:
                        sy_here = surf_y[cx_i]
                        if prev_y <= sy_here < egg[3] and egg[7] < 1.0:
                            egg[7] = 1.0
                            for dv in (-1.6, 0.0, 1.6):
                                splashes.append([egg[2], sy_here + 0.5, dv, random.uniform(2.5, 4.2), 0.0])
                        elif prev_y >= sy_here > egg[3] and egg[7] < 2.0:
                            egg[7] = 2.0
                            for dv in (-1.5, 0.0, 1.5):
                                splashes.append([egg[2], sy_here + 0.5, dv, random.uniform(2.0, 3.6), 0.0])
                    if egg[3] < 3.0 or egg[2] < -6.0 or egg[2] > cols + 6.0:
                        egg = None
                else:
                    egg[2] += egg[4] * dt
                    if ek == _E_SUB:
                        egg[3] += sin(sim_t * 0.9) * 0.45 * dt
                        egg[7] += dt
                        if egg[7] >= 0.45 and show_bubbles:
                            egg[7] = 0.0
                            prop_x = egg[2] - egg[1] * 5.0
                            if 0.5 <= prop_x <= cols - 1.5:
                                bubbles.append(_spawn_bubble(cols, hi, ax=prop_x, start_y=egg[3]))
                    elif ek == _E_DIVER:
                        egg[3] += sin(sim_t * 1.3) * 0.65 * dt
                        egg[7] += dt
                        if egg[7] >= 0.75 and show_bubbles:
                            egg[7] = 0.0
                            mask_x = egg[2] + egg[1] * 3.0
                            if 0.5 <= mask_x <= cols - 1.5:
                                bubbles.append(_spawn_bubble(cols, hi, ax=mask_x, start_y=egg[3] + 1.0))
                    elif ek == _E_ANGLER:
                        egg[3] += sin(sim_t * 0.8) * 0.55 * dt
                    if (egg[1] == 1 and egg[2] > cols + 8.5) or (egg[1] == -1 and egg[2] < -8.5):
                        egg = None

        # --- Update transient particles (ink, splashes, nibbles) ---
        if ink_puffs:
            w = 0
            for p in ink_puffs:
                p[2] += dt
                p[1] -= 0.35 * dt
                if p[2] < p[3]:
                    ink_puffs[w] = p
                    w += 1
            if w < len(ink_puffs):
                del ink_puffs[w:]
        if splashes:
            w = 0
            for sp in splashes:
                sp[4] += dt
                sp[0] += sp[2] * dt
                sp[1] += sp[3] * dt
                sp[3] -= 12.0 * dt
                if sp[4] < 0.55:
                    splashes[w] = sp
                    w += 1
            if w < len(splashes):
                del splashes[w:]
        if nibbles:
            w = 0
            for nb in nibbles:
                nb[2] += dt
                if nb[2] < 0.14:
                    nibbles[w] = nb
                    w += 1
            if w < len(nibbles):
                del nibbles[w:]

        # =====================================================================
        # RENDER PASS 1: Sky, Water Column, Diagonal Sunbeams, Meniscus & Sand
        # =====================================================================
        ar, ag, ab = mood_rgb[21], mood_rgb[22], mood_rgb[23]
        w_par[2] = int(-sim_t * 0.90 * _RAD_U8) & 255
        w_par[3] = int(sim_t * 0.62 * _RAD_U8) & 255
        w_par[4] = int(sim_t * 2.3 * _RAD_U8) & 255
        w_par[5] = int(caustic_amp * 256.0 + 0.5)
        w_par[6] = (mood_rgb[12] + mood_rgb[15] * 2) // 3
        w_par[7] = (mood_rgb[13] + mood_rgb[16] * 2) // 3
        w_par[8] = (mood_rgb[14] + mood_rgb[17] * 2) // 3
        nhdr = water_pass(w_par, w_bufs)
        hdr = []
        for i in range(nhdr):
            hdr.append((hdr_px[i], 55, 85, 95))

        # Subtle twinkling stars in dark sky rows (midnight / abyss)
        if is_dark > 0.5 and hi and not open_water:
            for sc, sr_y, sph in ((3, rows - 1, 0.5), (10, rows - 1, 2.3), (17, rows - 1, 4.1)):
                if sr_y > surf_i[sc] + 1 and sin(sim_t * 1.9 + sph) > 0.35:
                    _set_px(fb, cols, rows, sc, sr_y, 72, 88, 132)

        # =====================================================================
        # RENDER PASS 2: Background Kelp & Reef Architecture
        # =====================================================================
        kelp_list = kelp_lush if decor_key == "kelp" else (kelp_sunken if decor_key == "sunken" else kelp_coral)
        inv_tm = 1.0 - decor_mix
        for base_c, max_h, ph, sway_a in kelp_list:
            y_start = sand_h[base_c] - 1
            for sy_k in range(max_h):
                frac = (sy_k + 1.0) / float(max_h)
                kx = int(round(base_c + sin(sim_t * 1.3 + ph + sy_k * 0.45) * sway_a * frac))
                ky = y_start + sy_k
                if ky >= surf_i[base_c] - 1:
                    break
                kr = int((22 + 26 * frac) * inv_tm + ar * decor_mix)
                kg = int((98 + 86 * frac) * inv_tm + ag * decor_mix)
                kb = int((46 + 38 * frac) * inv_tm + ab * decor_mix)
                _set_px(fb, cols, rows, kx, ky, kr, kg, kb)
                if hi and 2 <= sy_k < max_h - 1 and (sy_k & 1) == 0:
                    side = 1 if ((sy_k >> 1) & 1) == 0 else -1
                    _set_px(fb, cols, rows, kx + side, ky,
                            min(255, kr + 12), min(255, kg + 24), min(255, kb + 10))

        if open_water:
            pass
        elif hi:
            # Left Rock Outcrop + Cave
            _blit(fb, hdr, cols, rows, _S_ROCK, 0, 0, 2, False, decor_mix, ar, ag, ab)
            # Swaying Sea Anemone perched on rock (x=1..4, y=9..11)
            # In dark moods dim lower stalks into ambient so only bioluminescent tips glow
            for idx, ax_b in enumerate((1, 2, 3, 4)):
                sw = int(round(sin(sim_t * 2.4 + idx * 1.1) * 0.55))
                _set_px(fb, cols, rows, ax_b, 9,
                        int(156 * inv_tm + ar * decor_mix),
                        int(42 * inv_tm + ag * decor_mix),
                        int(116 * inv_tm + ab * decor_mix))
                tip_y = 11 if (idx in (1, 2)) else 10
                if tip_y == 11:
                    if is_dark > 0.5:
                        _set_px(fb, cols, rows, ax_b + sw, 10,
                                int(185 * inv_tm + ar * decor_mix),
                                int(54 * inv_tm + ag * decor_mix),
                                int(146 * inv_tm + ab * decor_mix))
                    else:
                        _set_px(fb, cols, rows, ax_b + sw, 10, 235, 76, 178)
                    _set_px(fb, cols, rows, ax_b + sw, 11, 255, 168, 226)
                else:
                    _set_px(fb, cols, rows, ax_b + sw, 10, 245, 96, 192)
                if is_dark > 0.5:
                    _add_hdr(hdr, cols, rows, ax_b + sw, tip_y, 55, 22, 68)

            # Right Reef Architecture by decor preset
            if decor_key == "coral":
                _blit(fb, hdr, cols, rows, _S_BRAIN, 0, 5, 2, False, decor_mix, ar, ag, ab)
                _blit(fb, hdr, cols, rows, _S_STAGHORN, 0, 15, 4, False, decor_mix, ar, ag, ab)
            elif decor_key == "kelp":
                _blit(fb, hdr, cols, rows, _S_BRAIN, 0, 5, 2, False, decor_mix, ar, ag, ab)
                _blit(fb, hdr, cols, rows, _S_KELP_STONE, 0, 16, 3, False, decor_mix, ar, ag, ab)
            else:  # sunken
                _blit(fb, hdr, cols, rows, _S_AMPHORA, 0, 5, 2, False, decor_mix, ar, ag, ab)
                _blit(fb, hdr, cols, rows, _S_SUNKEN_ARCH, 0, 15, 3, False, decor_mix, ar, ag, ab)

            # Giant Pearl Clam (x=15..19, y=1..3)
            clam_open = 0.6 <= clam_phase <= 4.6
            _blit(fb, hdr, cols, rows, _S_CLAM, 1 if clam_open else 0, 15, 1, False,
                  decor_mix * 0.45, ar, ag, ab)

            # Cave Moray Eel peeking from left cave mouth (x=3..7, y=4..6)
            if moray_phase > 0.0:
                if moray_phase < 1.2:
                    mx = int(round(1.0 + moray_phase * 1.8))
                elif moray_phase < 4.8:
                    mx = 3
                else:
                    mx = int(round(3.0 - (moray_phase - 4.8) * 1.8))
                gape = 1 if (1.8 <= moray_phase <= 4.0 and (int(sim_t * 3.0) & 1)) else 0
                _blit(fb, hdr, cols, rows, _S_MORAY, gape, mx, 4, False)
        else:
            _blit(fb, hdr, cols, rows, _S_ROCK_LO, 0, 0, 1, False, decor_mix, ar, ag, ab)
            _blit(fb, hdr, cols, rows, _S_CORAL_LO, 0, 8, 2, False, decor_mix, ar, ag, ab)

        # =====================================================================
        # RENDER PASS 3: Octopus Ink Clouds (alpha-blended darkening!), Bubbles, Food
        # =====================================================================
        if ink_puffs:
            ink_r = 10 if is_dark > 0.5 else 14
            ink_g = 6 if is_dark > 0.5 else 8
            ink_b = 22 if is_dark > 0.5 else 28
            for p in ink_puffs:
                prog = p[2] / p[3]
                fade = (1.0 - prog) * 0.78
                rad = 1.1 + prog * 1.2
                r2 = rad * rad
                px0 = int(round(p[0]))
                py0 = int(round(p[1]))
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        d2 = dx * dx + dy * dy
                        if d2 <= r2:
                            a = fade * (1.0 - (d2 / (r2 + 0.35)))
                            if is_dark > 0.5 and d2 > r2 * 0.45:
                                _blend_px(fb, cols, rows, px0 + dx, py0 + dy, 34, 20, 56, a * 0.85, False)
                            else:
                                _blend_px(fb, cols, rows, px0 + dx, py0 + dy, ink_r, ink_g, ink_b, a, False)

        # Rising crisp 1px bubbles + HDR glint (strictly below meniscus)
        if show_bubbles:
            for b in bubbles:
                bx = int(round(b[0]))
                by = int(round(b[1]))
                if 0 <= bx < cols and by < surf_i[bx]:
                    _blend_px(fb, cols, rows, bx, by, 178, 236, 255, 0.78, False)
                    _add_hdr(hdr, cols, rows, bx, by, 42, 72, 92)

        # Falling fish food flakes (bright cream-gold so they pop on Sunset & Reef)
        for f in flakes:
            fx = int(round(f[0]))
            fy = int(round(f[1]))
            if (int(sim_t * 5.0 + f[3]) & 1) == 0:
                _set_px(fb, cols, rows, fx, fy, 255, 240, 175)
            else:
                _set_px(fb, cols, rows, fx, fy, 255, 216, 118)

        # =====================================================================
        # RENDER PASS 4: Schools, Easter Eggs, Swimmers, Sand Crab & Sparkles
        # =====================================================================
        for sc in schools:
            pal_t = _SCHOOL_PAL[sc[0]]
            d = sc[1]
            sx_c, sy_c = sc[2], sc[3]
            for idx, (ox, oy, ph) in enumerate(sc[7]):
                fx = int(round(sx_c + ox + cos(sim_t * 2.4 + ph) * 0.45))
                fy = int(round(sy_c + oy + sin(sim_t * 4.0 + ph) * 0.55))
                _set_px(fb, cols, rows, fx - d, fy, pal_t[0], pal_t[1], pal_t[2])
                _set_px(fb, cols, rows, fx, fy, pal_t[3], pal_t[4], pal_t[5])
                _set_px(fb, cols, rows, fx + d, fy, pal_t[6], pal_t[7], pal_t[8])
                if (idx & 1) == 0:
                    _add_hdr(hdr, cols, rows, fx, fy, pal_t[9], pal_t[10], pal_t[11])

        # Chest renders behind crab; other eggs render in midwater
        if egg is not None and egg[0] == _E_CHEST:
            _render_egg(fb, hdr, cols, rows, egg, sim_t, surf_i)

        # Swimmers
        for s in swimmers:
            _render_swimmer(fb, hdr, cols, rows, hi, s, sim_t)

        # Swimming / surface Easter Eggs
        if egg is not None and egg[0] != _E_CHEST:
            _render_egg(fb, hdr, cols, rows, egg, sim_t, surf_i)

        # Scuttling Sand Crab in foreground
        if not open_water:
            if hi:
                if crab[3] > 0.0:
                    c_fr = 2 if (int(sim_t * 6.0) & 1) else 0
                elif crab[2] > 0.0:
                    c_fr = 0
                else:
                    c_fr = 1 if (int(sim_t * 7.0) & 1) else 0
                _blit(fb, hdr, cols, rows, _S_CRAB, c_fr, int(round(crab[0])) - 2, 1, False)
            else:
                c_fr = 1 if (crab[2] <= 0.0 and (int(sim_t * 6.0) & 1)) else 0
                _blit(fb, hdr, cols, rows, _S_CRAB_LO, c_fr, int(round(crab[0])) - 1, 1, False)

        # Splash droplets & food nibble sparkles
        for sp in splashes:
            _set_px(fb, cols, rows, int(round(sp[0])), int(round(sp[1])), 235, 248, 255)
        for nb in nibbles:
            nx, ny = int(round(nb[0])), int(round(nb[1]))
            _set_px(fb, cols, rows, nx, ny, 255, 244, 185)
            _add_hdr(hdr, cols, rows, nx, ny, 95, 85, 45)

        ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
