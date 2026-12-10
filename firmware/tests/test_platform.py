"""
test_platform.py -- Read-only platform report for the coordinator plan (Phase 0).

Run on the ESP32 (e.g. MicroPico "Run current file", or `mpremote run test_platform.py`).
Prints:
  1. Firmware build, CPU frequency, GC heap size, and whether PSRAM (SPIRAM) is in use.
  2. With CHECK_KERNELS = True: imports each demo that builds viper/native kernels
     (without running its main loop) and prints which backend it actually selected.
     A demo that hard-panics the board stops the report right after its
     "importing ..." line, which identifies the culprit.

Nothing is written to flash. The panel may show a frame or stay dark while this runs;
reset the board afterwards to return to main.py.
"""

import gc
import sys

CHECK_KERNELS = True

# (module, name of the backend global it sets at import time)
KERNEL_DEMOS = (
    ("demo_time", "KERNEL_BACKEND"),
    ("demo_mouse", "KERNEL_BACKEND"),
    ("demo_scan", "KERNEL_BACKEND"),
    ("demo_screenshot", "KERNEL_BACKEND"),
    ("demo_skycolor", "KERNEL_BACKEND"),
    ("demo_spin", "KERNEL_MODE"),
    ("demo_spinlines", "KERNEL_MODE"),
    ("demo_stripes", "KERNEL_MODE"),
    ("demo_tetris", "KERNEL_MODE"),
    ("demo_zigzag", "KERNEL_MODE"),
)


def report_platform():
    import os

    print("=== Platform ===")
    try:
        print("uname:", os.uname())
    except Exception as e:
        print("uname: n/a (%s)" % e)
    try:
        import machine

        print("cpu MHz:", machine.freq() // 1000000)
    except Exception:
        pass

    gc.collect()
    free = gc.mem_free()
    used = gc.mem_alloc()
    print("GC heap: total %d KB, free %d KB, used %d KB" % ((free + used) // 1024, free // 1024, used // 1024))

    try:
        import esp32

        regions = esp32.idf_heap_info(esp32.HEAP_DATA)
        total = 0
        for i, (size, rfree, largest, min_free) in enumerate(regions):
            total += size
            print("  IDF data region %d: size %d KB, free %d KB, largest block %d KB" % (i, size // 1024, rfree // 1024, largest // 1024))
        print("IDF data heap total: %d KB" % (total // 1024))
    except Exception as e:
        print("esp32.idf_heap_info: n/a (%s)" % e)

    # The GC heap is ~2 MB when MicroPython uses PSRAM; ~150-350 KB when it does not.
    if free + used > 1024 * 1024:
        print("PSRAM: IN USE (GC heap > 1 MB)")
    else:
        print("PSRAM: NOT in use (GC heap is internal SRAM only)")

    try:  # LittleFS size, for LITTLEFS_BYTES in tools/bundle.py
        st = os.statvfs("/")
        print("LittleFS: block %d B, total %d KB (%d B), free %d KB" % (
            st[0], st[0] * st[2] // 1024, st[0] * st[2], st[0] * st[3] // 1024))
    except Exception as e:
        print("statvfs: n/a (%s)" % e)

    try:
        import micropython

        micropython.mem_info()
    except Exception:
        pass


def report_kernels():
    print("\n=== Kernel backends (viper / native / python) ===")
    for mod_name, attr in KERNEL_DEMOS:
        print("importing %s ..." % mod_name)
        gc.collect()
        before = gc.mem_free()
        try:
            mod = __import__(mod_name)
            backend = getattr(mod, attr, "?")
            print("  %s -> %s (import used %d KB)" % (mod_name, backend, (before - gc.mem_free()) // 1024))
        except MemoryError:
            print("  %s -> MemoryError on import" % mod_name)
        except Exception as e:
            print("  %s -> import failed: %r" % (mod_name, e))
        mod = None
        for name in list(sys.modules):
            if name == mod_name or name.startswith("lumitron_"):
                del sys.modules[name]
        gc.collect()
        print("  free after unload: %d KB" % (gc.mem_free() // 1024))


if __name__ == "__main__":
    if sys.implementation.name != "micropython":
        print("test_platform.py reports on the ESP32; run it on the board.")
        sys.exit(0)
    report_platform()
    if CHECK_KERNELS and sys.implementation.name == "micropython":
        report_kernels()
    print("\nDone. Reset the board to return to main.py.")
