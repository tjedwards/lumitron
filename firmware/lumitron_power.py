"""
lumitron_power.py -- Power rail state and the LED current budget.

The panel is fed either from the PC's main +5V rail (Molex, several amps) or,
on the final circuit, falls back to USB 5V when the PC sleeps (a few hundred mA).
Every frame's LED current must fit the budget of the rail we are on *now*.

Rail state comes from, in priority order:
  1. A sense pin on the main +5V rail (device config "power": {"sense_pin": N}),
     with hysteresis: main must read present for MAIN_CONFIRM_MS before the
     budget is raised; a drop lowers it immediately. On the board a falling-edge
     pin IRQ catches the drop between frames and calls on_drop (Output.emergency_fit
     re-sends the LEDs already lit, scaled into the USB budget) instead of waiting
     for the scene's next frame. Circuit: Schottky diode-OR of Molex and USB 5V,
     Molex 5V -> 10k -> pin -> 15k -> GND (~3.0 V when Molex is present).
  2. Events from the PC daemon (set_rail("usb", "pc") before suspend,
     set_rail("main", "pc") on resume) -- early warning, before the rail switches.
  3. The device default ("rail_default"), "usb" when unset so a board missing its
     power settings never overdraws a USB port (2026-12-17 brownout). Boards on
     their own supply with no sense pin set "main" explicitly.

Device config (optional, in devices.DEVICES[id]["power"] or the profile):
  rail_default   "main" | "usb"        (default "usb")
  sense_pin      GPIO number or None   (default None)
  main_total_ma  total 5V budget on main (default 2500, matches MAX_CURRENT_MA)
  usb_total_ma   total 5V budget on USB  (default 900, USB 3 port)
  usb_esp_ma     ESP32 + WiFi draw counted against USB (default 120)

Desktop: LUMITRON_RAIL=usb previews the USB budget.
"""

import os

try:
    import machine
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

try:
    from time import ticks_ms, ticks_diff
except ImportError:
    import time as _t

    def ticks_ms():
        return int(_t.time() * 1000)

    def ticks_diff(a, b):
        return a - b

RAIL_MAIN = "main"
RAIL_USB = "usb"

LED_QUIESCENT_MA = 0.6     # per LED, all channels off
MAIN_CONFIRM_MS = 1000     # main rail must be present this long before the budget rises
FLAP_MS = 5000             # a drop this soon after the sense pin confirmed main = a flap
CONFIRM_MAX_MS = 300000    # each flap multiplies the confirm time by 4, up to this
STABLE_MS = 60000          # main held this long after a confirm resets the confirm time
MIN_LED_BUDGET_MA = 0.0


class Power:
    def __init__(self, cfg):
        p = cfg.get("power") or {}
        self.num_leds = cfg["num_leds"]
        self.main_total_ma = float(p.get("main_total_ma", 2500))
        self.usb_total_ma = float(p.get("usb_total_ma", 900))
        self.usb_esp_ma = float(p.get("usb_esp_ma", 120))
        # No rail_default: fail safe on the USB budget (a board without its power settings must never
        # draw main-rail current from a USB port). Main comes from the sense pin, the PC's resume event,
        # or an explicit "rail_default": "main" for boards on their own supply.
        default = p.get("rail_default", RAIL_USB)
        if not IS_MICROPYTHON and hasattr(os, "environ"):
            default = os.environ.get("LUMITRON_RAIL", default)
        self.rail = RAIL_USB if default == RAIL_USB else RAIL_MAIN
        self.source = "default"
        self.changes = 0
        self._pin = None
        self._main_since = None
        self._hold_usb = False   # PC said "usb" while the main rail still reads present
        self.on_drop = None      # callback() right after the main rail drops (fast current protection)
        self.drops = 0           # main -> USB drops seen by the sense pin
        self.flaps = 0           # drops right after a main confirm (sense not trustworthy)
        self.confirm_ms = MAIN_CONFIRM_MS
        self._main_at = None     # ticks when the sense pin last confirmed main
        pin_no = p.get("sense_pin")
        if IS_MICROPYTHON and pin_no is not None:
            try:
                # No internal pull: the divider's 15k already holds the pin low without Molex,
                # and a pull-down in parallel would eat into the ~3.0 V high level.
                self._pin = machine.Pin(pin_no, machine.Pin.IN)
                self.poll()
                self._pin.irq(trigger=machine.Pin.IRQ_FALLING, handler=self._on_fall)
            except Exception as e:
                print("[power] sense pin %s unavailable: %s" % (pin_no, e))
                self._pin = None

    @property
    def quiescent_ma(self):
        return self.num_leds * LED_QUIESCENT_MA

    def total_ma(self):
        return self.main_total_ma if self.rail == RAIL_MAIN else self.usb_total_ma

    def led_budget_ma(self):
        """Current available for lit LED channels on this frame (excludes quiescent draw)."""
        total = self.total_ma() - self.quiescent_ma
        if self.rail == RAIL_USB:
            total -= self.usb_esp_ma
        return total if total > MIN_LED_BUDGET_MA else MIN_LED_BUDGET_MA

    def set_rail(self, rail, source="pc"):
        if rail not in (RAIL_MAIN, RAIL_USB):
            return False
        if rail == RAIL_MAIN and self._pin is not None and not self._pin.value():
            return False  # the sense pin is authoritative: main is not actually present
        if source != "sense":
            # An early "usb" warning from the PC must stick until the rail really drops
            # (or the PC says "main" again); the sense pin must not undo it next frame.
            self._hold_usb = rail == RAIL_USB
        if rail != self.rail:
            self.rail = rail
            self.changes += 1
            print("[power] rail -> %s (%s), LED budget %d mA" % (rail, source, self.led_budget_ma()))
        self.source = source
        return True

    def _on_fall(self, _pin):
        """Sense pin IRQ (soft: runs between bytecodes, may allocate): main +5V dropped."""
        self.drop()

    def drop(self):
        """The main rail is gone: switch to the USB budget now and run on_drop. A bounce
        costs nothing worse than poll() re-confirming main for MAIN_CONFIRM_MS."""
        self._main_since = None
        self._hold_usb = False  # the switch happened; a later rise re-confirms main
        if self.rail == RAIL_USB:
            return
        at = self._main_at
        self._main_at = None
        if at is not None and ticks_diff(ticks_ms(), at) < FLAP_MS:
            # The pin read high while main was absent (e.g. USB back-feeding the sense node
            # until the extra LED load sagged it): trust it far less next time.
            self.flaps += 1
            c = self.confirm_ms * 4
            self.confirm_ms = CONFIRM_MAX_MS if c > CONFIRM_MAX_MS else c
            print("[power] sense flapped (%d): main must now hold %d s" % (self.flaps, self.confirm_ms // 1000))
        self.drops += 1
        self.set_rail(RAIL_USB, "sense")
        cb = self.on_drop
        if cb is not None:
            try:
                cb()
            except Exception as e:  # protection must never raise into the IRQ/scene
                print("[power] on_drop error: %s" % e)

    def poll(self):
        """Read the sense pin (if any). Call once per frame; cheap."""
        pin = self._pin
        if pin is None:
            return self.rail
        if pin.value():
            now = ticks_ms()
            if self._main_since is None:
                self._main_since = now
            if (self.rail != RAIL_MAIN and not self._hold_usb
                    and ticks_diff(now, self._main_since) >= self.confirm_ms):
                self.set_rail(RAIL_MAIN, "sense")
                self._main_at = now
            elif (self._main_at is not None and self.confirm_ms != MAIN_CONFIRM_MS
                    and ticks_diff(now, self._main_at) >= STABLE_MS):
                self.confirm_ms = MAIN_CONFIRM_MS  # main held: the flap is forgiven
        else:
            self.drop()
        return self.rail
