"""
Lumitron -- Live Screen Mirror
demo_screenshot.py: Displays a region of the desktop streamed over UDP (async scene).

Pairs with the "screen selector" in the PC companion (host/): pick a rectangle on the
desktop (wheel = size, Alt+wheel = smooth size, Shift+wheel = sampler), then
left-click for a still capture or right-click for a live stream. The desktop
does all capture and resampling; this scene only receives sRGB rows into
ctx.fb, and the shared output stage (lumitron_out) applies the hardware-tuned LED
tone curve (gamma 2.2, velvet blacks, shadow lift + hue guard) under the
current limiter, re-scaling every frame from full brightness because images
change abruptly. The last image is held indefinitely.

Screen Protocol v1 (UDP port 5006):
  Discovery:  desktop -> panel  b"BPING\\n"
              panel -> desktop  b"BPONG S <cols> <rows> <boot_id>\\n"
              (boot_id changes on every reboot -- and every time the coordinator
              starts this scene -- so the desktop re-sends the image)
  Row band:   b"F" seq flags y0 n  + n * cols * 3 bytes of sRGB (R, G, B)
              - y0 = first image row (0 = TOP row), n = row count
              - flags bit0 END  -> last band of this frame, display now
              - flags bit1 FULL -> band belongs to a full-frame refresh
              Bands are <= ~1.4 KB so they never IP-fragment; only changed rows
              are sent, and nothing at all is sent while the image is static.
  Each poll drains the whole socket queue and displays once, so when presenting
  is slower than the stream the panel skips to the newest frame instead of
  falling behind; a lost END band only delays a frame instead of stalling it.

Event driven: the scene presents only when a frame completes, or when the
coordinator's fade/dim or an overlay needs a refresh -- otherwise it just polls
the socket every few ms.

Runs standalone (`mpremote run demo_screenshot.py`, `python3 demo_screenshot.py`)
or as a coordinator scene. Needs WiFi (lumitron_net; instant if the coordinator is
already connected). `test_screen_sender.py [host] [bars|sweep|clock|still] [secs]`
exercises the protocol without the daemon.

Environment (desktop): LUMITRON_PROFILE, LUMITRON_BRIGHTNESS,
LUMITRON_RAIL (usb = preview the low budget).
"""

import os
import random
import socket

import lumitron_net
import lumitron_run
from lumitron_run import ticks_diff, ticks_ms

TITLE = "SCREEN MIRROR"
BRIGHTNESS = 0.22        # peak for screen white (255) after the LED gamma curve
FRAME_MS = 40            # only used for stats; presentation is event driven
UDP_PORT = 5006
IDLE_FRAME_MS = 60       # breathing "waiting" outline cadence until the first frame
POLL_SLEEP_MS = 3        # socket poll interval while holding an image
REFRESH_MS = 40          # re-present cadence while a fade or overlay needs it

FLAG_END = 1
FLAG_FULL = 2
MAX_DRAIN = 64           # datagrams per poll at most (a 64x64 full frame is ~9 bands)

if hasattr(os, "environ"):
    _env_b = os.environ.get("LUMITRON_BRIGHTNESS")
    if _env_b is not None:
        try:
            BRIGHTNESS = max(0.01, min(0.98, float(_env_b)))
        except ValueError:
            pass


class ScreenReceiver:
    """Non-blocking UDP receiver writing image bands straight into ctx.fb
    (wire row 0 = top; ctx.fb row 0 = bottom, so rows are flipped on the way in)."""

    def __init__(self, cols, rows, fb, port=UDP_PORT):
        self.cols = cols
        self.rows = rows
        self.rb = cols * 3
        self.fb = fb
        self.port = int(port)
        self.boot_id = random.getrandbits(16)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        sock.bind(("0.0.0.0", self.port))
        sock.setblocking(False)
        self.sock = sock
        self.pong = ("BPONG S %d %d %d\n" % (cols, rows, self.boot_id)).encode()
        self.bands = 0
        self.frames = 0
        self.bad = 0
        self.last_seq = -1
        print("[screen] Listening on UDP :%d (%dx%d, boot %d)" % (self.port, cols, rows, self.boot_id))

    def poll(self):
        """Drain queued datagrams into fb. Returns (got_band, saw_end). Never blocks."""
        sock = self.sock
        rows = self.rows
        rb = self.rb
        fb = self.fb
        got = False
        end = False
        drained = 0
        while drained < MAX_DRAIN:  # a flood never starves presenting
            try:
                data, addr = sock.recvfrom(1536)
            except OSError:
                break
            drained += 1
            n_data = len(data)
            if n_data < 5:
                continue
            tag = data[0]
            if tag == 70:  # ord('F')
                y0 = data[3]
                n = data[4]
                if n == 0 or y0 + n > rows or n_data != 5 + n * rb:
                    self.bad += 1
                    continue
                mv = memoryview(data)
                src = 5
                for r in range(y0, y0 + n):
                    dst = (rows - 1 - r) * rb
                    fb[dst:dst + rb] = mv[src:src + rb]
                    src += rb
                self.bands += 1
                self.last_seq = data[1]
                got = True
                if data[2] & FLAG_END:
                    end = True
                    self.frames += 1
                    # Keep draining: when presenting is slower than the stream, the newer frames
                    # already queued overwrite this one in fb and only the newest is shown. Stopping
                    # here left them queued, so the panel fell further behind every frame.
            elif tag == 66 and data.startswith(b"BPING"):  # ord('B')
                try:
                    sock.sendto(self.pong, addr)
                except OSError:
                    pass
        return got, end

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def draw_waiting(fb, cols, rows, t_ms, wifi_failed):
    """Dim breathing cyan monitor outline (until the first frame arrives)."""
    for i in range(len(fb)):
        fb[i] = 0
    ph = (t_ms // 12) % 200
    lvl = ph if ph < 100 else 200 - ph
    v = 40 + lvl

    def put(x, y_img, g, b):
        o = ((rows - 1 - y_img) * cols + x) * 3  # image rows count from the top
        fb[o + 1] = g
        fb[o + 2] = b

    x0 = cols // 5
    x1 = cols - 1 - x0
    y0 = rows // 3
    y1 = y0 + max(3, (x1 - x0) * 2 // 3)
    for x in range(x0, x1 + 1):
        put(x, y0, v, v)
        put(x, y1, v, v)
    for y in range(y0, y1 + 1):
        put(x0, y, v, v)
        put(x1, y, v, v)
    cx = cols // 2
    for y in range(y1 + 1, min(rows, y1 + 3)):  # little monitor stand
        put(cx, y, v // 2, v // 2)
    if wifi_failed:
        o = ((rows - 1) * cols + cols - 1) * 3  # top-right pixel
        fb[o] = 255
        fb[o + 1] = 0
        fb[o + 2] = 0


async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    out = ctx.out
    out.hue_guard = True
    out.acl_per_frame = True
    cols = ctx.cols
    rows = ctx.rows

    net = lumitron_net.Net()
    if ctx.coordinated:
        wifi_ok = net.is_connected()  # the coordinator owns WiFi (and keeps reconnecting)
        if wifi_ok and not net.ip and lumitron_net.IS_MICROPYTHON:
            net.ip = net.wlan.ifconfig()[0]
    else:
        wifi_ok = await net.connect(ctx)
    receiver = ScreenReceiver(cols, rows, ctx.fb, ctx.param("port", UDP_PORT))
    get_img = getattr(ctx, "get_image", None)
    last_img_seq = 0
    have_image = False
    dirty = False
    last_idle = ticks_ms() - IDLE_FRAME_MS
    last_present = ticks_ms()
    rb = cols * 3
    try:
        while True:
            now = ticks_ms()
            if get_img is not None:
                img = get_img()
                if img is not None and img[1] != last_img_seq:
                    raw, last_img_seq = img
                    mv = memoryview(raw)
                    fb = ctx.fb
                    src = 0
                    for r in range(rows):
                        dst = (rows - 1 - r) * rb
                        fb[dst:dst + rb] = mv[src:src + rb]
                        src += rb
                    have_image = True
                    dirty = True
            got, end = receiver.poll()
            if got:
                have_image = True
                dirty = True

            # Display on END, or once the queue is drained (covers a lost END band)
            if dirty and (end or not got):
                dirty = False
                ctx.status("UDP :%d (%s) | frames %d | bands %d | bad %d | seq %d"
                           % (receiver.port, net.ip or "-", receiver.frames, receiver.bands,
                              receiver.bad, receiver.last_seq))
                await ctx.present(pace=False)
                last_present = now
            elif not have_image and ticks_diff(now, last_idle) >= IDLE_FRAME_MS:
                last_idle = now
                draw_waiting(ctx.fb, cols, rows, now, not wifi_ok)
                ctx.status("waiting for the host screen selector on UDP :%d" % receiver.port)
                await ctx.present(pace=False)
                last_present = now
            elif have_image and ticks_diff(now, last_present) >= REFRESH_MS and ctx.needs_refresh():
                await ctx.present(pace=False)  # coordinator fade / dim / overlay
                last_present = now

            if not got:
                if not have_image:
                    wait_ms = IDLE_FRAME_MS - ticks_diff(ticks_ms(), last_idle)
                elif ctx.needs_refresh():
                    wait_ms = REFRESH_MS - ticks_diff(ticks_ms(), last_present)
                else:
                    wait_ms = REFRESH_MS
                if wait_ms < 5:
                    wait_ms = 5
                await lumitron_run.wait_readable(receiver.sock, wait_ms)
    finally:
        receiver.close()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
