"""
demo_clock.py -- Big, calm, low-power clock scene (night / USB-power scene).

Hours over minutes in the large 7x10 font on 21-column panels (4x5 on 11x16),
warm dim color, a slowly breathing 2-dot colon. Uses very little current, so it
is the natural scene for the USB power budget and for night schedules.

Time: RTC via lumitron_time (timezone + US DST). Standalone it connects WiFi and
syncs NTP first (instant when the coordinator already did); until the time is
valid it shows dashes.

Params (ctx.params): brightness (0.05), color [r, g, b] (warm amber),
format "12h" | "24h".
"""

import math

import lumitron_font
import lumitron_net
import lumitron_run
import lumitron_time

TITLE = "CLOCK"
BRIGHTNESS = 0.05      # ~0.2 A of LED current on 21x31: fits the USB budget
FRAME_MS = 50          # 20 FPS is plenty for a breathing colon
COLOR = (255, 170, 90)
HIDE_OVERLAYS = ("clock",)  # the coordinator hides the small clock overlay during this scene


async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    color = tuple(ctx.param("color", COLOR))
    use_12h = ctx.param("format", "12h") != "24h"
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    big = cols >= 20
    font = lumitron_font.FONT_7x10 if big else lumitron_font.FONT_4x5
    fh = lumitron_font.font_height(font)
    gap = 3 if big else 2
    block_h = fh * 2 + gap
    top = (rows + block_h) // 2 - 1          # y of the hours' top row
    mins_top = top - fh - gap

    if not lumitron_time.time_valid() and not ctx.coordinated:
        # Standalone only: under the coordinator, WiFi/NTP belong to it (shows dashes until synced)
        net = lumitron_net.Net()
        if await net.connect(ctx):
            await net.sync_time()

    last_key = None
    t0 = ctx.now_ms()
    while True:
        if lumitron_time.time_valid():
            t = lumitron_time.local_time()
            hh, mm, _ = lumitron_time.hhmm(t, use_12h)
        else:
            hh, mm = "--", "--"
        key = (hh, mm)
        if key != last_key:
            last_key = key
            for i in range(len(fb)):
                fb[i] = 0
            for text, y in ((hh, top), (mm, mins_top)):
                w = lumitron_font.text_width(font, text)
                lumitron_font.draw_text(fb, cols, rows, (cols - w) // 2, y, text, color, font)
            ctx.status("%s:%s" % (hh, mm))

        # Breathing colon: two dots centred in the gap between hours and minutes
        ph = (lumitron_run.ticks_diff(ctx.now_ms(), t0) % 4000) / 4000.0
        k = 0.35 + 0.65 * (0.5 - 0.5 * math.cos(ph * 6.2832))
        cy = mins_top + gap // 2 + 1
        for cx in (cols // 2 - 1, cols // 2 + 1) if big else (cols // 2,):
            o = (cy * cols + cx) * 3
            fb[o] = int(color[0] * k)
            fb[o + 1] = int(color[1] * k)
            fb[o + 2] = int(color[2] * k)
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
