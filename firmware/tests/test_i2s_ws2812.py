"""
test_i2s_ws2812.py -- Hardware prototype for non-blocking I2S DMA WS2812 output on ESP32-S3.

Tests on the live panel (`mpremote run firmware/tests/test_i2s_ws2812.py`):
  1. Allocates machine.I2S(0, TX, 32-bit STEREO, 50 kHz -> 3.2 MHz = 800 kHz WS2812 @ 4 bits/bit)
     using GP1 for SD and two unused GPIOs for SCK/WS.
  2. Builds a 256-entry uint32 LUT and @micropython.viper encoder (1 word store per GRB byte).
  3. Measures viper encode time, async i2s.write() launch latency, DMA completion time via
     i2s.irq(), CPU overlap while DMA is in flight, and esp32.HEAP_EXEC / HEAP_DATA impact.
  4. Displays a short dim RGB sweep + clean black latch to verify LED timing & idle-low state.

Nothing is written to flash. Reset the board afterwards to return to the coordinator.
"""

from array import array
import gc
import time

import devices
import esp32
import machine
import micropython


def _free_pins(used):
    # Safe ESP32-S3 GPIOs not touching USB (19,20), flash/PSRAM (26..37), strapping (0,3,45,46),
    # or LED/status/sense pins.
    out = []
    for p in (15, 16, 17, 18, 14, 13, 12, 11, 10, 9, 8, 7):
        if p not in used:
            out.append(p)
            if len(out) == 2:
                return out[0], out[1]
    raise RuntimeError("no spare GPIO pins for I2S SCK/WS")


def _build_lut32():
    # 4 I2S bits per WS2812 bit @ ~2.94-3.0 MHz (rate=46000, ~333 ns/bit):
    #   0 -> 0b1000 (~333 ns H, ~1000 ns L)
    #   1 -> 0b1100 (~667 ns H, ~667 ns L)  -- wide margin on both T1H and T1L
    pair = (0x88, 0x8C, 0xC8, 0xCC)
    lut = array("I", [0] * 256)
    for v in range(256):
        lut[v] = (
            (pair[(v >> 6) & 3] << 24)
            | (pair[(v >> 4) & 3] << 16)
            | (pair[(v >> 2) & 3] << 8)
            | pair[v & 3]
        )
    return lut


@micropython.viper
def _encode_viper(src_o, dst_o, lut_o, n: int):
    src = ptr8(src_o)    # noqa: F821
    dst = ptr32(dst_o)   # noqa: F821
    lut = ptr32(lut_o)   # noqa: F821
    i = 0
    while i < n:
        dst[i + 48] = lut[int(src[i])]
        i += 1


def _exec_largest():
    regs = esp32.idf_heap_info(esp32.HEAP_EXEC)
    return max(r[2] for r in regs) if regs else 0


def _data_info():
    regs = esp32.idf_heap_info(esp32.HEAP_DATA)
    return [(r[0] // 1024, r[1] // 1024, r[2] // 1024) for r in regs]


def main():
    machine.freq(240000000)
    cfg = devices.get_device_config()
    pin_sd = cfg["pin"]
    num_leds = cfg["num_leds"]
    nbytes = num_leds * 3
    used = {0, 19, 20, pin_sd}
    st = cfg.get("status_led")
    if isinstance(st, dict) and st.get("pin") is not None:
        used.add(st["pin"])
    pw = cfg.get("power")
    if isinstance(pw, dict) and pw.get("sense_pin") is not None:
        used.add(pw["sense_pin"])
    pin_sck, pin_ws = _free_pins(used)

    gc.collect()
    print("=== I2S WS2812 Hardware Prototype ===")
    print("Panel: %s (%d LEDs, %d bytes) SD=GP%d SCK=GP%d WS=GP%d"
          % (cfg["profile"], num_leds, nbytes, pin_sd, pin_sck, pin_ws))
    print("Before I2S: gc_free=%d KB exec_largest=%d KB data=%s"
          % (gc.mem_free() // 1024, _exec_largest() // 1024, _data_info()))

    lut = _build_lut32()
    idx_flat = devices.build_index_table(cfg)
    cols, rows = cfg["cols"], cfg["rows"]
    # 48 leading zero words (~520 us reset latch BEFORE LED 0) + nbytes + pad + 128 trailing zeros (~1.4 ms)
    pad = nbytes & 1
    words = 48 + nbytes + pad + 128
    dma_buf = array("I", [0] * words)
    dma_mv = memoryview(dma_buf)
    grb = bytearray(nbytes)

    # Self-test viper encoder
    grb[0] = 0xA5
    grb[1] = 0x00
    grb[2] = 0xFF
    _encode_viper(grb, dma_buf, lut, 3)
    assert dma_buf[48] == lut[0xA5] and dma_buf[49] == lut[0x00] and dma_buf[50] == lut[0xFF], "viper mismatch"
    grb[0] = grb[1] = grb[2] = 0

    done = [True]
    irq_ts = [0]

    def _on_done(_i2s):
        irq_ts[0] = time.ticks_us()
        done[0] = True

    i2s = machine.I2S(
        0,
        sck=machine.Pin(pin_sck),
        ws=machine.Pin(pin_ws),
        sd=machine.Pin(pin_sd),
        mode=machine.I2S.TX,
        bits=32,
        format=machine.I2S.STEREO,
        rate=46000,
        ibuf=12000,
    )
    i2s.irq(_on_done)

    def send_and_wait(label):
        t0 = time.ticks_us()
        _encode_viper(grb, dma_buf, lut, nbytes)
        t1 = time.ticks_us()
        done[0] = False
        nwritten = i2s.write(dma_mv)
        t2 = time.ticks_us()
        while not done[0]:
            time.sleep_us(200)
        t3 = time.ticks_us()
        print("  %-8s: encode=%d us | launch=%d us (ret=%s) | dma_irq=%d us | total=%d us"
              % (label, time.ticks_diff(t1, t0), time.ticks_diff(t2, t1), nwritten,
                 time.ticks_diff(irq_ts[0], t1), time.ticks_diff(t3, t0)))

    gc.collect()
    print("After I2S(ibuf=12000, rate=46000, lead=48): gc_free=%d KB exec_largest=%d KB"
          % (gc.mem_free() // 1024, _exec_largest() // 1024))

    # 1. Split screen: top half RED, bottom half GREEN (catches any idle DMA ring wrap!)
    for i in range(nbytes):
        grb[i] = 0
    for y in range(rows):
        g, r, b = (0, 14, 0) if y >= rows // 2 else (14, 0, 0)
        for x in range(cols):
            o = idx_flat[y * cols + x] * 3
            grb[o], grb[o + 1], grb[o + 2] = g, r, b
    send_and_wait("RED/GRN")
    time.sleep_ms(1200)

    # 2. Solid BLUE -> Solid WHITE (exact transition that glitched before)
    for name, (g, r, b) in (("BLUE", (0, 0, 14)), ("WHITE", (10, 10, 10))):
        for i in range(nbytes):
            grb[i] = 0
        for p in idx_flat:
            o = p * 3
            grb[o], grb[o + 1], grb[o + 2] = g, r, b
        send_and_wait(name)
        time.sleep_ms(1200)

    # 3. 80-frame smooth animated horizontal bar (~2 s @ ~40 FPS) to test continuous streaming DMA
    print("Streaming 80 animated frames...")
    t_start = time.ticks_ms()
    wait_sum = 0
    for f in range(80):
        # Render next frame while previous DMA is in flight
        bar = f % rows
        for i in range(nbytes):
            grb[i] = 0
        for x in range(cols):
            for dy in (-1, 0, 1):
                yy = (bar + dy) % rows
                o = idx_flat[yy * cols + x] * 3
                grb[o] = 16 if dy == 0 else 4
                grb[o + 1] = 16 if dy == 0 else 4
                grb[o + 2] = 24 if dy == 0 else 8
        tw0 = time.ticks_us()
        while not done[0]:
            time.sleep_us(100)
        wait_sum += time.ticks_diff(time.ticks_us(), tw0)
        _encode_viper(grb, dma_buf, lut, nbytes)
        done[0] = False
        i2s.write(dma_mv)
    while not done[0]:
        time.sleep_us(100)
    el = time.ticks_diff(time.ticks_ms(), t_start)
    print("80 frames in %d ms -> %.1f FPS (avg %.1f ms/frame, avg wait %.1f ms)"
          % (el, 80000.0 / el, el / 80.0, wait_sum / 80000.0))

    # 4. Clean OFF
    for i in range(nbytes):
        grb[i] = 0
    send_and_wait("OFF")
    time.sleep_ms(300)

    i2s.deinit()
    gc.collect()
    print("After deinit: gc_free=%d KB exec_largest=%d KB"
          % (gc.mem_free() // 1024, _exec_largest() // 1024))


if __name__ == "__main__":
    main()
