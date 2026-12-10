"""
Lumitron -- Shared WiFi Scan Startup & Non-Blocking UDP Mouse Receiver

Reusable helper for interactive MicroPython + Desktop scripts:
  1. connect_wifi(): Connects to WiFi from local_secrets.py while playing
     the top-row cyan scanning beam animation (matching demo_time.py),
     flashing green on connect or showing a red upper-right dot on failure.
  2. MouseReceiver: Non-blocking UDP listener for coalesced mouse packets
     streamed from the PC companion in host/ (format: "M dx dy wheel buttons clicks\\n").

Upload lumitron_mouse.py to ESP32 flash alongside devices.py and local_secrets.py.
"""

import socket
import time

try:
    import machine
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

try:
    import local_secrets
    WIFI_SSID = getattr(local_secrets, "WIFI_SSID", "")
    WIFI_PASS = getattr(local_secrets, "WIFI_PASS", "")
except ImportError:
    WIFI_SSID = ""
    WIFI_PASS = ""

DEFAULT_UDP_PORT = 5005

BTN_LEFT = 1 << 0
BTN_RIGHT = 1 << 1
BTN_MIDDLE = 1 << 2
BTN_SIDE = 1 << 3
BTN_EXTRA = 1 << 4


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def _clear_buf(np):
    nb = np.buf
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


def connect_wifi(
    np,
    idx_buf_u16,
    num_cols,
    num_rows,
    scale_lut,
    r_off=1,
    g_off=0,
    b_off=2,
    max_steps=None,
):
    """
    Connect to configured WiFi on MicroPython while displaying a cyan scanning
    beam along the top row (matching demo_time.py).

    Returns (connected: bool, ip_str: str).
    On desktop Python, skips WiFi and returns (True, "127.0.0.1").
    """
    if not IS_MICROPYTHON:
        return True, "127.0.0.1"

    if not WIFI_SSID:
        print("[lumitron_mouse] WIFI_SSID not set in local_secrets.py")
        return False, ""

    is_high_res = (num_cols >= 20 and num_rows >= 28)
    top_row = num_rows - 1
    upper_right_x = num_cols - 1
    trail_span = 4 if is_high_res else 2
    step_delay_ms = 30 if is_high_res else 45
    if max_steps is None:
        max_steps = 260 if is_high_res else 180

    nb = np.buf

    try:
        import network

        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)

        if not wlan.isconnected():
            print("[lumitron_mouse] Connecting to WiFi: %s..." % WIFI_SSID)
            wlan.connect(WIFI_SSID, WIFI_PASS)

            scan_pos = 0
            scan_dir = 1
            step = 0
            row_off = top_row * num_cols

            while not wlan.isconnected() and step < max_steps:
                for i in range(len(nb)):
                    nb[i] = 0

                for x in range(num_cols):
                    dist = abs(x - scan_pos)
                    if dist == 0:
                        r, g, b = 80, 240, 255
                    elif dist <= trail_span:
                        fade = 1.0 - (dist / float(trail_span + 1))
                        fade2 = fade * fade
                        r = int(20 * fade2)
                        g = int(160 * fade2)
                        b = int(235 * fade2)
                    else:
                        continue

                    bo = idx_buf_u16[row_off + x]
                    nb[bo + r_off] = scale_lut[r]
                    nb[bo + g_off] = scale_lut[g]
                    nb[bo + b_off] = scale_lut[b]

                np.write()
                _sleep_ms(step_delay_ms)

                scan_pos += scan_dir
                if scan_pos >= num_cols - 1:
                    scan_pos = num_cols - 1
                    scan_dir = -1
                elif scan_pos <= 0:
                    scan_pos = 0
                    scan_dir = 1

                step += 1

        if wlan.isconnected():
            # Disable WiFi modem power-save for crisp low-latency UDP reception
            pm_ok = False
            try:
                pm_none = getattr(network.WLAN, "PM_NONE", 0)
                wlan.config(pm=pm_none)
                pm_ok = True
            except Exception as pm_err:
                print("[lumitron_mouse] wlan PM_NONE warning: %s" % pm_err)

            ip_str = wlan.ifconfig()[0]
            print("[lumitron_mouse] WiFi connected: %s (pm_none=%s)" % (ip_str, pm_ok))

            row_off = top_row * num_cols
            g_ok = scale_lut[220]
            for i in range(len(nb)):
                nb[i] = 0
            for x in range(num_cols):
                bo = idx_buf_u16[row_off + x]
                nb[bo + r_off] = 0
                nb[bo + g_off] = g_ok
                nb[bo + b_off] = 0
            np.write()
            _sleep_ms(250)
            _clear_buf(np)
            return True, ip_str

        print("[lumitron_mouse] WiFi connection timed out.")
        _clear_buf(np)
        bo = idx_buf_u16[top_row * num_cols + upper_right_x]
        nb[bo + r_off] = scale_lut[255]
        np.write()
        return False, ""

    except Exception as e:
        print("[lumitron_mouse] WiFi error: %s" % e)
        _clear_buf(np)
        bo = idx_buf_u16[top_row * num_cols + upper_right_x]
        nb[bo + r_off] = scale_lut[255]
        np.write()
        return False, ""


class MouseReceiver:
    """
    Non-blocking UDP mouse event receiver.

    Expects compact ASCII datagrams: "M dx dy wheel buttons clicks\\n"
    where:
      - dx: relative horizontal counts (+right, -left)
      - dy: relative vertical counts (+down, -up)
      - wheel: vertical scroll clicks (+up, -down)
      - buttons: bitmask of currently held buttons (1=L, 2=R, 4=M, 8=Side, 16=Extra)
      - clicks: bitmask of buttons pressed since previous packet
    """

    def __init__(self, port=DEFAULT_UDP_PORT):
        self.port = int(port)
        self.sock = None
        self.buttons = 0
        self.packets_received = 0
        self._open()

    def _open(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        sock.bind(("0.0.0.0", self.port))
        sock.setblocking(False)
        self.sock = sock
        print("[lumitron_mouse] Listening for mouse UDP on port %d" % self.port)

    def poll(self):
        """
        Drain all queued UDP datagrams without blocking.

        Returns (dx, dy, wheel, buttons, clicks, packet_count).
        """
        sock = self.sock
        if sock is None:
            return 0, 0, 0, self.buttons, 0, 0

        total_dx = 0
        total_dy = 0
        total_wheel = 0
        total_clicks = 0
        buttons = self.buttons
        count = 0

        while True:
            try:
                data, addr = sock.recvfrom(64)
            except OSError:
                break

            if not data:
                continue

            if data[0] == 66 and data.startswith(b"BPING"):  # ord('B')
                try:
                    sock.sendto(b"BPONG\n", addr)
                except OSError:
                    pass
                continue

            if data[0] != 77:  # ord('M')
                continue

            try:
                parts = data.split()
                if len(parts) >= 6:
                    total_dx += int(parts[1])
                    total_dy += int(parts[2])
                    total_wheel += int(parts[3])
                    buttons = int(parts[4])
                    total_clicks |= int(parts[5])
                    count += 1
            except Exception:
                continue

        if count:
            self.buttons = buttons
            self.packets_received += count

        return total_dx, total_dy, total_wheel, buttons, total_clicks, count

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
