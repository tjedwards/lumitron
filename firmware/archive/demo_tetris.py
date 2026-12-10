"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_tetris.py: Autonomous Tetris Spectator Mode & Matrix Game Engine

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).

Panel Layout:
- 11x16: 1x1 native cells (11x16 playfield, or 10x16 + 1px HUD sidebar).
- 21x31: 2x2 bevel-shaded arcade blocks on a classic 10x15 playfield (20x30 px)
         plus a sleek 1px right-side HUD rail (col 20) and top danger rim (row 30).
- 21x32: 2x2 bevel-shaded arcade blocks on a classic 10x16 playfield (20x32 px)
         plus a sleek 1px right-side HUD rail (col 20).

Optimizations:
- Bitmask + popcount-LUT heuristic AI eliminates between-piece pauses on ESP32-S3.
- Flat bytearray framebuffer + precomputed bevel colors + Viper/Native direct
  NeoPixel.buf flush eliminates per-frame tuple allocations.
- Frame-time-compensated pacing keeps arcade drop and slide speeds crisp.
"""

import array
import random
import sys
import time

# =============================================================================
# Hardware & Matrix Configuration (Loaded via devices.py)
# =============================================================================
import devices

CFG = devices.get_device_config()
devices.seed_rng()
IDX_FLAT = devices.build_index_table(CFG)
IDX_BUF_U16 = array.array("H", [idx * 3 for idx in IDX_FLAT])

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS
BRIGHTNESS = 0.02                # Standard 5V rail brightness (0.02 to 0.40)

# Playfield Layout (automatically adapts 1x1 on 11x16, 2x2 shaded blocks on 21x31/21x32)
SHOW_SIDEBAR = False             # On 11x16: False = full 11-wide clean field; True = 10-wide + HUD
SHOW_NEXT_PIECE = False          # On 11x16 sidebar: show next piece indicator
SHOW_GHOST_PIECE = True          # Subtle dimmed landing shadow
GHOST_ALPHA = 0.1                # Ghost piece brightness fraction
AUTO_RESTART = True              # Automatically reset and restart on game over

CELL_SIZE = 2 if (NUM_COLS >= 20 and NUM_ROWS >= 30) else 1
if CELL_SIZE == 2:
    FIELD_WIDTH = 10                             # Classic 10-wide Tetris (20 LEDs wide)
    FIELD_HEIGHT = NUM_ROWS // 2                 # 15 rows on 21x31, 16 rows on 21x32
    HAS_ACCENT_RAIL = (NUM_COLS > FIELD_WIDTH * CELL_SIZE)
    HAS_TOP_RIM = (NUM_ROWS > FIELD_HEIGHT * CELL_SIZE)
else:
    FIELD_WIDTH = (NUM_COLS - 1) if (SHOW_SIDEBAR and NUM_COLS > 10) else NUM_COLS
    FIELD_HEIGHT = NUM_ROWS
    HAS_ACCENT_RAIL = False
    HAS_TOP_RIM = False

FULL_ROW_MASK = (1 << FIELD_WIDTH) - 1
POPCOUNT_LUT = bytearray(bin(i).count("1") for i in range(1 << FIELD_WIDTH))

# Proportional stack height thresholds for AI heuristics and urgency pacing
AI_WARN_H = int(FIELD_HEIGHT * 0.625)     # 10 on 16-row, 9 on 15-row
AI_CRIT_H = int(FIELD_HEIGHT * 0.8125)    # 13 on 16-row, 12 on 15-row
AI_URGENT_H = int(FIELD_HEIGHT * 0.5625)  # 9 on 16-row, 8 on 15-row

# Spectator Speed Presets with Human-Like Lateral Dynamics
#   "normal": Relaxed human pace (~1.8s per piece)
#   "arcade": Crisp human-like arcade demo (~1.0s per piece, default)
#   "fast":   High-speed blitz (~0.5s per piece)
#   "hyper":  Instant drops benchmark (~0.15s per piece)
SPECTATOR_PRESET = "arcade"

SPEED_CONFIGS = {
    "normal": {"slide_ms": 90, "urgent_slide_ms": 28, "rot_ms": 65, "drop_ms": 50, "lock_ms": 80,  "clear_flash_ms": 70},
    "arcade": {"slide_ms": 75, "urgent_slide_ms": 22, "rot_ms": 45, "drop_ms": 35, "lock_ms": 50,  "clear_flash_ms": 55},
    "fast":   {"slide_ms": 45, "urgent_slide_ms": 15, "rot_ms": 25, "drop_ms": 20, "lock_ms": 30,  "clear_flash_ms": 40},
    "hyper":  {"slide_ms": 10, "urgent_slide_ms": 8,  "rot_ms": 10, "drop_ms": 8,  "lock_ms": 15,  "clear_flash_ms": 30},
}

SCALE_LUT = bytearray(min(255, int(i * BRIGHTNESS)) for i in range(256))

# =============================================================================
# MicroPython Hardware vs Desktop CPython Simulator Detection
# =============================================================================
try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


def get_pixel_index(col, row):
    """Fast lookup: col in 0..NUM_COLS-1 (left->right), row in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[row * NUM_COLS + col]


class MockNeoPixel:
    """Terminal ANSI truecolor simulator matching MicroPython NeoPixel.buf layout."""
    ORDER = (0, 1, 2, 3)

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.last_render_time = 0.0
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        o = index * 3
        self.buf[o] = val[0]
        self.buf[o + 1] = val[1]
        self.buf[o + 2] = val[2]

    def __getitem__(self, index):
        o = index * 3
        return (self.buf[o], self.buf[o + 1], self.buf[o + 2])

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON TETRIS (%s: %dx%d, %s | %dx%d cells @ %dx) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS, CFG["origin"], FIELD_WIDTH, FIELD_HEIGHT, CELL_SIZE)
        ]
        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\033[K\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")

        inv_b = 1.0 / max(0.01, BRIGHTNESS)
        buf = self.buf
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d   |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                bo = IDX_FLAT[row_off + col] * 3
                r, g, b = buf[bo], buf[bo + 1], buf[bo + 2]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                else:
                    cr = min(255, int(r * inv_b))
                    cg = min(255, int(g * inv_b))
                    cb = min(255, int(b * inv_b))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\033[K\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


# Initialize hardware NeoPixel or desktop simulator
if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)

# Detect NeoPixel raw buffer channel offsets (GRB on WS2812 -> R=1, G=0, B=2)
NP_BUF = np.buf
R_OFF = np.ORDER[0]
G_OFF = np.ORDER[1]
B_OFF = np.ORDER[2]


def sleep_ms(ms):
    """Sleep millisecond helper compatible with both runtimes."""
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def ticks_ms():
    """Return monotonic millisecond timestamp."""
    if IS_MICROPYTHON:
        return time.ticks_ms()
    return int(time.time() * 1000.0)


def ticks_diff(t1, t0):
    """Compute difference between millisecond timestamps."""
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    return t1 - t0


def sleep_remaining(start_tick, target_ms):
    """Sleep only the remaining time in a step after rendering + wire write."""
    wait = target_ms - ticks_diff(ticks_ms(), start_tick)
    if wait > 0:
        sleep_ms(wait)


def clear_strip():
    """Turn off all physical LEDs (including sacrificial LEDs)."""
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


# =============================================================================
# High-Speed Flush Kernel (Viper -> Native -> Pure Python)
# =============================================================================
def _flush_buf_py(params, bufs):
    n = params[0]
    r_off = params[1]
    g_off = params[2]
    b_off = params[3]
    src = bufs[0]
    sl = bufs[1]
    idx_b = bufs[2]
    nb = bufs[3]

    p = 0
    s = 0
    while p < n:
        bo = idx_b[p]
        nb[bo + r_off] = sl[src[s]]
        nb[bo + g_off] = sl[src[s + 1]]
        nb[bo + b_off] = sl[src[s + 2]]
        p += 1
        s += 3


def _build_kernel():
    """Compile Xtensa Viper (or Native) flush kernel on MicroPython with self-test."""
    if not IS_MICROPYTHON:
        return _flush_buf_py, "python"

    try:
        import micropython

        @micropython.viper
        def _flush_viper(params_o, bufs):
            par = ptr32(params_o)
            n = int(par[0])
            r_off = int(par[1])
            g_off = int(par[2])
            b_off = int(par[3])
            src = ptr8(bufs[0])
            sl = ptr8(bufs[1])
            idx_b = ptr16(bufs[2])
            nb = ptr8(bufs[3])

            p = 0
            s = 0
            while p < n:
                vr = int(src[s])
                vg = int(src[s + 1])
                vb = int(src[s + 2])
                or_ = int(sl[vr])
                og_ = int(sl[vg])
                ob_ = int(sl[vb])
                bo = int(idx_b[p])
                nb[bo + r_off] = or_
                nb[bo + g_off] = og_
                nb[bo + b_off] = ob_
                p += 1
                s += 3

        tp = array.array("i", [1, 1, 0, 2])
        ts = bytearray([10, 20, 30])
        tsl = bytearray(range(256))
        ti = array.array("H", [0])
        tn = bytearray(3)
        _flush_viper(tp, (ts, tsl, ti, tn))
        if tn[1] == 10 and tn[0] == 20 and tn[2] == 30:
            return _flush_viper, "viper"
    except Exception:
        pass

    try:
        import micropython

        return micropython.native(_flush_buf_py), "native"
    except Exception:
        return _flush_buf_py, "python"


_FLUSH_KERNEL, KERNEL_MODE = _build_kernel()


# =============================================================================
# Tetromino Definitions & Saturated NeoPixel Color Palette
# =============================================================================
PIECE_ROTATIONS = {
    'I': [
        [(0, 0), (1, 0), (2, 0), (3, 0)],
        [(0, 0), (0, 1), (0, 2), (0, 3)],
    ],
    'O': [
        [(0, 0), (1, 0), (0, 1), (1, 1)],
    ],
    'T': [
        [(0, 0), (1, 0), (2, 0), (1, 1)],  # nub pointing up
        [(1, 0), (0, 1), (1, 1), (1, 2)],  # flat right
        [(1, 0), (0, 1), (1, 1), (2, 1)],  # flat top
        [(0, 0), (0, 1), (1, 1), (0, 2)],  # flat left
    ],
    'S': [
        [(0, 0), (1, 0), (1, 1), (2, 1)],
        [(1, 0), (0, 1), (1, 1), (0, 2)],
    ],
    'Z': [
        [(1, 0), (2, 0), (0, 1), (1, 1)],
        [(0, 0), (0, 1), (1, 1), (1, 2)],
    ],
    'J': [
        [(0, 0), (1, 0), (2, 0), (0, 1)],
        [(0, 0), (1, 0), (1, 1), (1, 2)],
        [(2, 0), (0, 1), (1, 1), (2, 1)],
        [(0, 0), (0, 1), (0, 2), (1, 2)],
    ],
    'L': [
        [(0, 0), (1, 0), (2, 0), (2, 1)],
        [(1, 0), (1, 1), (0, 2), (1, 2)],
        [(0, 0), (0, 1), (1, 1), (2, 1)],
        [(0, 0), (1, 0), (0, 1), (0, 2)],
    ],
}

# Precomputed rotation bitmasks and bounds for ultra-fast bitmask AI
ROTATION_META = {}
for _pname, _rots in PIECE_ROTATIONS.items():
    _meta = []
    for _shape in _rots:
        _mdx = max(dx for dx, dy in _shape)
        _mdy = max(dy for dx, dy in _shape)
        _by_row = {}
        for _dx, _dy in _shape:
            _by_row[_dy] = _by_row.get(_dy, 0) | (1 << _dx)
        _pairs = tuple((_dy, _m) for _dy, _m in sorted(_by_row.items()))
        _meta.append((_shape, _mdx, _mdy, _pairs))
    ROTATION_META[_pname] = tuple(_meta)

PIECE_COLORS = {
    'I': (0, 240, 255),    # Cyan
    'O': (255, 220, 0),    # Golden Yellow
    'T': (180, 0, 255),    # Electric Purple
    'S': (0, 255, 50),     # Matrix Neon Green
    'Z': (255, 25, 25),    # Crimson Red
    'J': (0, 80, 255),     # Cobalt Blue
    'L': (255, 120, 0),    # Bright Amber Orange
}

PIECE_NAMES = ('I', 'O', 'T', 'S', 'Z', 'J', 'L')


def _bevel_colors(color):
    """Compute (highlight, base, shadow) RGB triples for crisp 2x2 arcade block bevels."""
    r, g, b = color
    hi = (
        min(255, int(r + (255 - r) * 0.28)),
        min(255, int(g + (255 - g) * 0.28)),
        min(255, int(b + (255 - b) * 0.28)),
    )
    lo = (int(r * 0.52), int(g * 0.52), int(b * 0.52))
    return hi, color, lo


# Precompute bevel triples and ghost colors per piece/RGB so draw_cell does zero float math
BEVEL_CACHE = {}
GHOST_COLORS = {}
for _pn, _pc in PIECE_COLORS.items():
    BEVEL_CACHE[_pc] = _bevel_colors(_pc)
    GHOST_COLORS[_pn] = (
        max(1, int(_pc[0] * GHOST_ALPHA)),
        max(1, int(_pc[1] * GHOST_ALPHA)),
        max(1, int(_pc[2] * GHOST_ALPHA)),
    )


def shuffle_list(lst):
    """In-place Fisher-Yates shuffle compatible with MicroPython and standard Python."""
    for i in range(len(lst) - 1, 0, -1):
        j = random.randint(0, i)
        lst[i], lst[j] = lst[j], lst[i]


# =============================================================================
# 7-Bag Randomizer
# =============================================================================
class TetrisBag:
    """Standard Tetris 7-bag random generator for fair piece distribution."""
    def __init__(self):
        self.bag = []

    def next_piece(self):
        if not self.bag:
            self.bag = list(PIECE_NAMES)
            shuffle_list(self.bag)
        return self.bag.pop()

    def peek_next(self):
        """Peek at the upcoming piece without consuming it."""
        if not self.bag:
            self.bag = list(PIECE_NAMES)
            shuffle_list(self.bag)
        return self.bag[-1]


# =============================================================================
# Autonomous Bitmask Heuristic AI Engine (Dellacherie / Yiyuan Lee Algorithm)
# =============================================================================
def can_place(board, shape, px, py):
    """Return True if shape can be placed at board position (px, py)."""
    for dx, dy in shape:
        x = px + dx
        y = py + dy
        if x < 0 or x >= FIELD_WIDTH or y < 0 or y >= FIELD_HEIGHT:
            return False
        if board[y][x]:
            return False
    return True


def find_drop_y(board, shape, px, start_y=None):
    """Find the lowest resting row for shape at column px."""
    max_dy = max(dy for dx, dy in shape)
    if start_y is None:
        start_y = FIELD_HEIGHT - 1 - max_dy
    if not can_place(board, shape, px, start_y):
        return None
    py = start_y
    while py > 0 and can_place(board, shape, px, py - 1):
        py -= 1
    return py


def get_column_heights(board):
    """Calculate height of each column in board."""
    heights = [0] * FIELD_WIDTH
    for x in range(FIELD_WIDTH):
        for y in range(FIELD_HEIGHT - 1, -1, -1):
            if board[y][x]:
                heights[x] = y + 1
                break
    return heights


def _board_to_masks(board):
    """Pack 2D board occupancy into FIELD_HEIGHT integer bitmasks."""
    masks = [0] * FIELD_HEIGHT
    w = FIELD_WIDTH
    for y in range(FIELD_HEIGHT):
        row = board[y]
        m = 0
        bit = 1
        for x in range(w):
            if row[x]:
                m |= bit
            bit <<= 1
        masks[y] = m
    return masks


# Precomputed clear bonus table for 0..4 cleared lines
_CLEAR_BONUS = (0.0, 0.95, 0.95 * (2.0 ** 1.5), 0.95 * (3.0 ** 1.5), 0.95 * (4.0 ** 1.5))


def _eval_mask_move(row_masks, shifted_pairs, py, col_h):
    """
    Bitmask + popcount-LUT board evaluator: zero 2D board copies, zero nested
    cell scans. Evaluates a candidate placement in ~50 integer ops.
    """
    fh = FIELD_HEIGHT
    fw = FIELD_WIDTH
    full_m = FULL_ROW_MASK
    pop = POPCOUNT_LUT

    # Build compacted post-clear masks in one upward pass
    cleared = 0
    comp = [0] * fh
    dst_y = 0
    n_pairs = len(shifted_pairs)
    for y in range(fh):
        m = row_masks[y]
        # Overlay piece bits if this row overlaps piece span
        if py <= y < py + 4:
            for k in range(n_pairs):
                dy, sm = shifted_pairs[k]
                if py + dy == y:
                    m |= sm
        if m == full_m:
            cleared += 1
        else:
            comp[dst_y] = m
            dst_y += 1

    # Single downward pass computes holes (via popcount LUT) and column heights
    covered = 0
    holes = 0
    unseen = full_m
    for x in range(fw):
        col_h[x] = 0

    for y in range(dst_y - 1, -1, -1):
        m = comp[y]
        if m:
            newly = unseen & m
            if newly:
                unseen ^= newly
                x = 0
                b = newly
                h_val = y + 1
                while b:
                    if b & 1:
                        col_h[x] = h_val
                    b >>= 1
                    x += 1
        covered |= m
        hole_bits = covered & (full_m ^ m)
        if hole_bits:
            holes += pop[hole_bits]

    max_h = 0
    sum_h = 0
    bumpiness = 0
    prev_h = col_h[0]
    sum_h = prev_h
    max_h = prev_h
    for x in range(1, fw):
        h = col_h[x]
        sum_h += h
        if h > max_h:
            max_h = h
        d = prev_h - h
        bumpiness += -d if d < 0 else d
        prev_h = h

    score = (
        -0.51 * sum_h
        + _CLEAR_BONUS[cleared if cleared <= 4 else 4]
        - 4.20 * holes
        - 0.22 * bumpiness
    )
    if max_h > AI_WARN_H:
        score -= (max_h - AI_WARN_H) * 8.0
    if max_h > AI_CRIT_H:
        score -= (max_h - AI_CRIT_H) * 28.0
    return score


def find_best_move(board, piece_name):
    """
    Exhaustively evaluate all legal rotations and column positions using bitmasks,
    returning (best_rot_idx, best_x, best_y, best_shape).
    """
    row_masks = _board_to_masks(board)
    meta_list = ROTATION_META[piece_name]
    fh = FIELD_HEIGHT
    fw = FIELD_WIDTH
    col_h = [0] * fw
    best_score = -1e9
    best_move = None

    for rot_idx in range(len(meta_list)):
        shape, max_dx, max_dy, pairs = meta_list[rot_idx]
        start_y = fh - 1 - max_dy
        for px in range(0, fw - max_dx):
            shifted = [(dy, m << px) for dy, m in pairs]

            # Check spawn placement
            blocked = False
            for dy, sm in shifted:
                if row_masks[start_y + dy] & sm:
                    blocked = True
                    break
            if blocked:
                continue

            # Drop down using bitmask collision check
            py = start_y
            while py > 0:
                ny = py - 1
                hit = False
                for dy, sm in shifted:
                    if row_masks[ny + dy] & sm:
                        hit = True
                        break
                if hit:
                    break
                py = ny

            score = _eval_mask_move(row_masks, shifted, py, col_h)
            if score > best_score:
                best_score = score
                best_move = (rot_idx, px, py, shape)

    return best_move


# =============================================================================
# Graphics Rendering & Flat-Buffer Management
# =============================================================================
_ZERO_BUF = bytearray(NUM_PIXELS * 3)


class MatrixRenderer:
    """Flat-bytearray renderer supporting 1x1 (11x16) and 2x2 shaded (21x31/21x32) layouts."""
    def __init__(self):
        # Store only visible pixels (NUM_PIXELS * 3); sacrificial LEDs are never touched.
        self.raw_buf = bytearray(NUM_PIXELS * 3)
        self._flush_params = array.array("i", [NUM_PIXELS, R_OFF, G_OFF, B_OFF])
        self._flush_bufs = (self.raw_buf, SCALE_LUT, IDX_BUF_U16, NP_BUF)

    def clear(self):
        self.raw_buf[:] = _ZERO_BUF

    def draw_pixel(self, col, row, color):
        """Draw an RGB pixel at logical matrix coordinates (col, row)."""
        if 0 <= col < NUM_COLS and 0 <= row < NUM_ROWS:
            o = (row * NUM_COLS + col) * 3
            buf = self.raw_buf
            buf[o] = color[0]
            buf[o + 1] = color[1]
            buf[o + 2] = color[2]

    def draw_cell(self, cx, cy, color, shaded=True):
        """Draw a logical Tetris board cell (cx, cy) scaled by CELL_SIZE."""
        if cx < 0 or cx >= FIELD_WIDTH or cy < 0 or cy >= FIELD_HEIGHT:
            return
        if CELL_SIZE == 1:
            o = (cy * NUM_COLS + cx) * 3
            buf = self.raw_buf
            buf[o] = color[0]
            buf[o + 1] = color[1]
            buf[o + 2] = color[2]
            return

        bx = cx * 2
        by = cy * 2
        buf = self.raw_buf
        o_bl = (by * NUM_COLS + bx) * 3
        o_br = o_bl + 3
        o_tl = o_bl + NUM_COLS * 3
        o_tr = o_tl + 3

        if shaded and (color[0] or color[1] or color[2]):
            bevel = BEVEL_CACHE.get(color)
            if bevel is None:
                bevel = _bevel_colors(color)
            hi, mid, lo = bevel
            buf[o_tl] = hi[0]
            buf[o_tl + 1] = hi[1]
            buf[o_tl + 2] = hi[2]
            buf[o_tr] = mid[0]
            buf[o_tr + 1] = mid[1]
            buf[o_tr + 2] = mid[2]
            buf[o_bl] = mid[0]
            buf[o_bl + 1] = mid[1]
            buf[o_bl + 2] = mid[2]
            buf[o_br] = lo[0]
            buf[o_br + 1] = lo[1]
            buf[o_br + 2] = lo[2]
        else:
            r, g, b = color
            buf[o_bl] = r
            buf[o_bl + 1] = g
            buf[o_bl + 2] = b
            buf[o_br] = r
            buf[o_br + 1] = g
            buf[o_br + 2] = b
            buf[o_tl] = r
            buf[o_tl + 1] = g
            buf[o_tl + 2] = b
            buf[o_tr] = r
            buf[o_tr + 1] = g
            buf[o_tr + 2] = b

    def flush(self):
        """Scale visible buffer via SCALE_LUT and write directly to NeoPixel.buf."""
        _FLUSH_KERNEL(self._flush_params, self._flush_bufs)
        np.write()

    def render_frame(self, board, active_piece=None, ghost_y=None, next_piece_name=None):
        """Compose full frame: locked blocks, ghost piece, active piece, and HUD rails."""
        self.clear()

        # 1. Render locked blocks on playfield
        for y in range(FIELD_HEIGHT):
            row = board[y]
            for x in range(FIELD_WIDTH):
                color = row[x]
                if color:
                    self.draw_cell(x, y, color, shaded=True)

        # 2. Render ghost landing silhouette
        if active_piece and SHOW_GHOST_PIECE and ghost_y is not None:
            p_name, p_rot, px, py, shape = active_piece
            if ghost_y < py:
                ghost_color = GHOST_COLORS[p_name]
                for dx, dy in shape:
                    self.draw_cell(px + dx, ghost_y + dy, ghost_color, shaded=False)

        # 3. Render active moving piece
        if active_piece:
            p_name, p_rot, px, py, shape = active_piece
            active_color = PIECE_COLORS[p_name]
            for dx, dy in shape:
                self.draw_cell(px + dx, py + dy, active_color, shaded=True)

        # 4. Render HUD sidebar / deluxe cabinet rail
        if CELL_SIZE == 2 and (HAS_ACCENT_RAIL or HAS_TOP_RIM):
            self.render_hires_frame(board, next_piece_name)
        elif SHOW_SIDEBAR and NUM_COLS > FIELD_WIDTH:
            self.render_sidebar(board, next_piece_name)

        self.flush()

    def render_hires_frame(self, board, next_piece_name):
        """Sleek 1px perimeter HUD rail on 21x31 / 21x32 (col 20, plus row 30 on 21x31)."""
        col_h = get_column_heights(board)
        max_h = max(col_h)

        if HAS_ACCENT_RAIL:
            rail_col = NUM_COLS - 1
            next_top = NUM_ROWS - 1
            next_rows = 4
            div_row = next_top - next_rows

            for row in range(NUM_ROWS):
                self.draw_pixel(rail_col, row, (18, 22, 34))

            if next_piece_name:
                nc = PIECE_COLORS[next_piece_name]
                for row in range(div_row + 1, NUM_ROWS):
                    self.draw_pixel(rail_col, row, nc)
                self.draw_pixel(rail_col, div_row, (45, 55, 80))

            gauge_max = div_row
            gauge_px = min(gauge_max, max_h * CELL_SIZE)
            warn_px = AI_WARN_H * CELL_SIZE
            crit_px = AI_CRIT_H * CELL_SIZE
            for row in range(gauge_px):
                if row < warn_px // 2:
                    gc = (0, 175, 45)
                elif row < warn_px:
                    gc = (220, 150, 0)
                elif row < crit_px:
                    gc = (255, 65, 15)
                else:
                    gc = (255, 25, 25)
                self.draw_pixel(rail_col, row, gc)

        if HAS_TOP_RIM:
            top_row = NUM_ROWS - 1
            if max_h >= AI_CRIT_H:
                rim_c = (200, 25, 25)
            elif max_h >= AI_WARN_H:
                rim_c = (120, 75, 15)
            else:
                rim_c = (22, 28, 44)
            for x in range(FIELD_WIDTH * CELL_SIZE):
                self.draw_pixel(x, top_row, rim_c)

    def render_sidebar(self, board, next_piece_name):
        """11x16 Sidebar on Column 10 (when SHOW_SIDEBAR is True)."""
        sidebar_col = FIELD_WIDTH
        gauge_top = NUM_ROWS - 4

        if SHOW_NEXT_PIECE and next_piece_name:
            next_col = PIECE_COLORS[next_piece_name]
            for r in range(gauge_top + 1, NUM_ROWS):
                self.draw_pixel(sidebar_col, r, next_col)
            self.draw_pixel(sidebar_col, gauge_top, (20, 25, 40))
        else:
            for r in range(gauge_top, NUM_ROWS):
                self.draw_pixel(sidebar_col, r, (0, 0, 0))

        col_h = get_column_heights(board)
        max_h = max(col_h)
        gauge_len = min(gauge_top, max_h)

        for row in range(0, gauge_top):
            if row < gauge_len:
                if row <= gauge_top // 3:
                    gauge_color = (0, 180, 40)
                elif row <= (gauge_top * 2) // 3:
                    gauge_color = (220, 150, 0)
                else:
                    gauge_color = (255, 30, 20)
                self.draw_pixel(sidebar_col, row, gauge_color)
            else:
                self.draw_pixel(sidebar_col, row, (0, 0, 0))


# =============================================================================
# Visual Animation Routines
# =============================================================================
def animate_line_clears(renderer, board, cleared_rows, cfg):
    """Celebrate cleared lines with bright white flashes and smooth collapsing animation."""
    flash_time = cfg["clear_flash_ms"]

    for _ in range(2):
        t0 = ticks_ms()
        for y in cleared_rows:
            for x in range(FIELD_WIDTH):
                renderer.draw_cell(x, y, (255, 255, 255), shaded=False)
            if HAS_ACCENT_RAIL:
                for dy in range(CELL_SIZE):
                    renderer.draw_pixel(NUM_COLS - 1, y * CELL_SIZE + dy, (255, 255, 255))
            elif SHOW_SIDEBAR and NUM_COLS > FIELD_WIDTH:
                renderer.draw_pixel(FIELD_WIDTH, y, (255, 255, 255))
        renderer.flush()
        sleep_remaining(t0, flash_time)

        t0 = ticks_ms()
        for y in cleared_rows:
            for x in range(FIELD_WIDTH):
                renderer.draw_cell(x, y, (0, 0, 0), shaded=False)
        renderer.flush()
        sleep_remaining(t0, flash_time // 2)

    if len(cleared_rows) >= 4:
        t0 = ticks_ms()
        for y in range(NUM_ROWS):
            for x in range(NUM_COLS):
                renderer.draw_pixel(x, y, (255, 200, 50))
        renderer.flush()
        sleep_remaining(t0, 80)


def animate_game_over(renderer, board):
    """Dramatic red alert cascade wipe when matrix tops out."""
    print("\n[GAME OVER] Matrix topped out! Running rebirth animation...")
    for _ in range(3):
        t0 = ticks_ms()
        for y in range(NUM_ROWS):
            for x in range(NUM_COLS):
                renderer.draw_pixel(x, y, (255, 20, 20))
        renderer.flush()
        sleep_remaining(t0, 80)

        t0 = ticks_ms()
        renderer.clear()
        renderer.flush()
        sleep_remaining(t0, 50)

    dissolve_ms = max(22, 40 // CELL_SIZE)
    for row in range(NUM_ROWS - 1, -1, -1):
        t0 = ticks_ms()
        for x in range(NUM_COLS):
            renderer.draw_pixel(x, row, (180, 0, 60))
        renderer.flush()
        sleep_remaining(t0, dissolve_ms)

    sleep_ms(200)

    wipe_ms = max(22, 30 // CELL_SIZE)
    for row in range(NUM_ROWS):
        t0 = ticks_ms()
        for x in range(NUM_COLS):
            renderer.draw_pixel(x, row, (0, 0, 0))
        renderer.flush()
        sleep_remaining(t0, wipe_ms)

    sleep_ms(300)


# =============================================================================
# Main Spectator Mode Game Engine
# =============================================================================
def run_spectator_game():
    """
    Main autonomous Tetris gameplay loop.
    Plays continuously in spectator mode with realistic piece motion,
    rotations, lateral slides, and drop animations.
    """
    print("=" * 60)
    print("Lumitron WS2812 Tetris Spectator Mode (%s | kernel=%s)" % (CFG["profile"], KERNEL_MODE))
    print("Hardware: GP%d (%d LEDs total, %dx%d visible, %s)"
          % (PIN_NUM, NUM_LEDS, NUM_COLS, NUM_ROWS, CFG["origin"]))
    print("Board: %dx%d cells @ %dx block scale | Brightness: %s"
          % (FIELD_WIDTH, FIELD_HEIGHT, CELL_SIZE, BRIGHTNESS))
    print("Preset: %s | Auto-Restart: %s" % (SPECTATOR_PRESET.upper(), AUTO_RESTART))
    print("Press Ctrl+C to stop.")
    print("=" * 60)

    clear_strip()
    renderer = MatrixRenderer()
    cfg = SPEED_CONFIGS.get(SPECTATOR_PRESET, SPEED_CONFIGS["arcade"])

    while True:
        board = [[0] * FIELD_WIDTH for _ in range(FIELD_HEIGHT)]
        bag = TetrisBag()

        total_pieces = 0
        total_lines = 0
        total_tetris = 0
        game_active = True

        current_piece_name = bag.next_piece()

        while game_active:
            next_piece_name = bag.peek_next()

            best_move = find_best_move(board, current_piece_name)
            if best_move is None:
                game_active = False
                break

            target_rot_idx, target_x, target_y, target_shape = best_move

            curr_rot_idx = 0
            spawn_shape, max_spawn_dx, max_spawn_dy, _ = ROTATION_META[current_piece_name][0]
            curr_x = (FIELD_WIDTH - (max_spawn_dx + 1)) // 2
            curr_y = FIELD_HEIGHT - 1 - max_spawn_dy

            if not can_place(board, spawn_shape, curr_x, curr_y):
                game_active = False
                break

            curr_shape = spawn_shape
            total_pieces += 1

            col_h = get_column_heights(board)
            max_stack_h = max(col_h)
            vertical_clearance = curr_y - target_y
            is_urgent = (max_stack_h >= AI_URGENT_H) or (vertical_clearance <= 3)

            rot_step_ms = cfg.get("urgent_slide_ms", 22) if is_urgent else cfg.get("rot_ms", 45)
            slide_step_ms = cfg.get("urgent_slide_ms", 22) if is_urgent else cfg.get("slide_ms", 75)

            # Stage 1: Rotate smoothly toward target rotation
            meta_rots = ROTATION_META[current_piece_name]
            num_rotations = len(meta_rots)
            for _ in range(num_rotations):
                if curr_rot_idx == target_rot_idx:
                    break
                t0 = ticks_ms()
                next_rot = (curr_rot_idx + 1) % num_rotations
                next_shape, max_new_dx, max_new_dy, _ = meta_rots[next_rot]

                test_y = min(curr_y, FIELD_HEIGHT - 1 - max_new_dy)
                test_x = min(max(0, curr_x), FIELD_WIDTH - 1 - max_new_dx)

                if can_place(board, next_shape, test_x, test_y):
                    curr_x, curr_y = test_x, test_y
                    curr_rot_idx = next_rot
                    curr_shape = next_shape
                else:
                    curr_rot_idx = target_rot_idx
                    curr_shape, max_t_dx, max_t_dy, _ = meta_rots[target_rot_idx]
                    curr_x = min(max(0, curr_x), FIELD_WIDTH - 1 - max_t_dx)
                    curr_y = min(curr_y, FIELD_HEIGHT - 1 - max_t_dy)

                ghost_y = find_drop_y(board, curr_shape, curr_x, curr_y)
                active_piece = (current_piece_name, curr_rot_idx, curr_x, curr_y, curr_shape)
                renderer.render_frame(board, active_piece, ghost_y, next_piece_name)
                sleep_remaining(t0, rot_step_ms)

            # Stage 2: Slide laterally toward target column
            step = 1 if target_x > curr_x else -1
            slide_count = abs(target_x - curr_x)
            for _ in range(slide_count):
                if can_place(board, curr_shape, curr_x + step, curr_y):
                    t0 = ticks_ms()
                    curr_x += step
                    ghost_y = find_drop_y(board, curr_shape, curr_x, curr_y)
                    active_piece = (current_piece_name, curr_rot_idx, curr_x, curr_y, curr_shape)
                    renderer.render_frame(board, active_piece, ghost_y, next_piece_name)
                    sleep_remaining(t0, slide_step_ms)
                else:
                    break

            if not is_urgent and slide_count > 0:
                sleep_ms(35)

            # Stage 3: Smooth descent down to target resting row
            while curr_y > 0 and can_place(board, curr_shape, curr_x, curr_y - 1):
                t0 = ticks_ms()
                curr_y -= 1
                ghost_y = curr_y
                active_piece = (current_piece_name, curr_rot_idx, curr_x, curr_y, curr_shape)
                renderer.render_frame(board, active_piece, ghost_y, next_piece_name)
                sleep_remaining(t0, cfg["drop_ms"])

            # Stage 4: Lock piece into playfield & lock highlight
            t0 = ticks_ms()
            piece_color = PIECE_COLORS[current_piece_name]
            for dx, dy in curr_shape:
                if 0 <= curr_y + dy < FIELD_HEIGHT and 0 <= curr_x + dx < FIELD_WIDTH:
                    board[curr_y + dy][curr_x + dx] = piece_color

            active_piece = (current_piece_name, curr_rot_idx, curr_x, curr_y, curr_shape)
            renderer.render_frame(board, active_piece, None, next_piece_name)
            sleep_remaining(t0, cfg["lock_ms"])

            # Stage 5: Detect & clear complete horizontal lines
            cleared_rows = [y for y in range(FIELD_HEIGHT) if all(board[y])]
            num_cleared = len(cleared_rows)

            if num_cleared > 0:
                total_lines += num_cleared
                if num_cleared == 4:
                    total_tetris += 1
                print("[CLEAR] +%d lines (Total: %d | Tetrises: %d | Pieces: %d)"
                      % (num_cleared, total_lines, total_tetris, total_pieces))

                animate_line_clears(renderer, board, cleared_rows, cfg)

                new_board = [board[y] for y in range(FIELD_HEIGHT) if y not in cleared_rows]
                for _ in range(num_cleared):
                    new_board.append([0] * FIELD_WIDTH)
                board = new_board

                renderer.render_frame(board, None, None, next_piece_name)

            current_piece_name = bag.next_piece()

        print("-" * 50)
        print("Round Ended! Pieces: %d | Lines Cleared: %d | Tetrises: %d"
              % (total_pieces, total_lines, total_tetris))
        print("-" * 50)

        animate_game_over(renderer, board)

        if not AUTO_RESTART:
            print("AUTO_RESTART is False. Exiting.")
            break


def main():
    try:
        run_spectator_game()
    except KeyboardInterrupt:
        print("\nStopping Tetris spectator mode. Clearing matrix...")
        clear_strip()
        print("Matrix cleared. Goodbye!")


if __name__ == "__main__":
    main()
