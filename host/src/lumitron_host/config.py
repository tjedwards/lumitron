"""Configuration management for the Lumitron PC companion."""

from __future__ import annotations

import json
import logging
import math
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import oslayer

logger = logging.getLogger("lumitron_host.config")

CONFIG_DIR = oslayer.current().paths.config_dir  # Linux: ~/.config/lumitron (unchanged)
DEFAULT_CONFIG_PATH = CONFIG_DIR / "config.toml"
DEFAULT_CLIENT_KEY_PATH = CONFIG_DIR / "client_key.json"


@dataclass
class TVConfig:
    ip: str = ""  # set in config.toml; empty = no TV configured
    mac: str = ""
    pc_input: str = ""  # e.g. "HDMI_1" (auto-populated during `lumitron pair`)
    use_ssl: bool = True
    connect_timeout_s: float = 4.0
    wol_broadcast: str = "255.255.255.255"

    @property
    def configured(self) -> bool:
        """True once [tv] ip is set; without it every TV feature is skipped."""
        return bool(self.ip.strip())


@dataclass
class DisplayConfig:
    # "auto" = "lg_webos" when [tv] ip is set, else "none" (panel-only). Explicit: "lg_webos" | "ddcci" | "none".
    backend: str = "auto"
    # DDC/CI backend: profile name/path override, and which monitor to drive (selector, see displays/ddcci.py).
    profile: str = ""
    monitor: str = ""
    # DDC/CI brightness writer: "auto" (leave it to KDE PowerDevil on Plasma, drive it elsewhere), "on", "off".
    ddc_brightness: str = "auto"


@dataclass
class PowerConfig:
    wake_on_boot: bool = True
    switch_input_on_wake: bool = True
    power_off_on_suspend: bool = True
    power_off_on_shutdown: bool = True
    input_aware: bool = True
    # Idle & lock behavior (Panel Screen-Off keeps HDMI link alive!)
    screen_off_on_lock: bool = True
    lock_screen_off_delay_s: float = 5.0
    idle_screen_off_s: int = 300  # 5 minutes; set 0 to disable idle blanking
    idle_poll_interval_s: float = 2.0
    # Mark user as away for automatic panel updates after N minutes of inactivity (0 = lock only)
    away_idle_minutes: int = 10
    # Wake TV via Wake-on-LAN on mouse motion when the TV is off (e.g. turned off manually)
    wake_on_pointer_when_off: bool = True
    pointer_wake_grace_s: float = 5.0


CORNER_POSITIONS = ("bottom-left", "bottom-right", "top-left", "top-right")
CORNER_NONE = "none"  # the UI's "None": no hot corner at all, stored as [corner] enabled = false


def _corner_text(value: object) -> str:
    return str(value or "").strip().lower().replace("_", "-").replace(" ", "-")


def corner_position(value: object) -> str:
    """A ``[corner] position`` value, normalised; anything else is the default (bottom-left)."""
    text = _corner_text(value)
    return text if text in CORNER_POSITIONS else CORNER_POSITIONS[0]


def corner_choice(value: object) -> str | None:
    """A corner picked in the UI: one of ``CORNER_POSITIONS`` or ``"none"`` (also "off" / "disabled");
    None if it is neither."""
    text = _corner_text(value)
    if text in CORNER_POSITIONS:
        return text
    if text in (CORNER_NONE, "off", "disabled"):
        return CORNER_NONE
    return None


@dataclass
class CornerConfig:
    enabled: bool = True
    # "dim" = kscreen-doctor dim + keep awake
    # "screen_off" = TV OLED panel completely off + keep PC awake
    action: str = "dim"
    show_popup: bool = True
    park_delay_ms: int = 400
    # Brightness while parked, absolute 0-100 on KDE's brightness scale (not a factor of it)
    dim_percent: int = 30
    # After a corner-click standby: pointer activity within this window is ignored as
    # accidental; after it, any movement (or leaving the corner) wakes the TV again.
    standby_wake_grace_s: float = 1.0
    corner_width_px: int = 4
    corner_height_px: int = 4
    # Which screen corner parks (and where the HUD opens): bottom-left | bottom-right | top-left | top-right.
    # On Windows 11 the centred taskbar's Widgets button sits bottom-left and opens on hover.
    # Off (enabled = false) there is no corner to park in, so no dim/keep-awake and no HUD; position is kept
    # for when it is turned back on. The Settings tab's "None" sets enabled = false.
    position: str = "bottom-left"
    http_port: int = 49152
    inhibit_sleep: bool = True
    inhibit_screensaver: bool = True
    inhibit_systemd: bool = True

    @property
    def choice(self) -> str:
        """The Settings tab's corner value: the position when enabled, else ``"none"``."""
        return self.position if self.enabled else CORNER_NONE

    def set_choice(self, choice: str) -> bool:
        """Apply a ``corner_choice()`` value; True if anything changed."""
        if choice == CORNER_NONE:
            changed, self.enabled = self.enabled, False
            return changed
        changed = (not self.enabled) or self.position != choice
        self.enabled, self.position = True, choice
        return changed


@dataclass
class AudioConfig:
    # Ordered list of PipeWire sink names displayed in the compact HUD popup
    quick_sinks: list[str] = field(default_factory=list)
    # User-defined short names keyed by PipeWire sink name
    sink_labels: dict[str, str] = field(default_factory=dict)


@dataclass
class MouseConfig:
    # Stream coalesced mouse deltas + clicks over unicast UDP for Lumitron ESP32 panels
    # target_host = "auto" auto-discovers listening panels on the LAN for low-latency unicast
    enabled: bool = False
    target_host: str = "auto"
    udp_port: int = 5005
    hz: int = 60
    send_localhost: bool = True


@dataclass
class ScreenConfig:
    # Mirror a selected desktop rectangle onto Lumitron panels (demo_screenshot.py, UDP 5006)
    enabled: bool = True
    target_host: str = "auto"
    udp_port: int = 5006
    fps: int = 30
    send_localhost: bool = True
    # Hide the corner HUD as soon as the selector opens (it would otherwise sit over the screen)
    dismiss_hud_on_select: bool = True
    # Unload KWin's "Dim Inactive" effect while the selector is open (restored on close)
    undim_while_selecting: bool = True
    # Default sampler: "linear" (Smooth), "detail" (DPID), "sharp", "pixel" (pixel art),
    # "outline" (pixel art that keeps dark outlines when zoomed out)
    sampler: str = "linear"
    # Contrast steps about mid-grey, -8..+8 (Ctrl+wheel in the selector; saved on commit)
    contrast: int = 0
    # Save every still capture (left-click in the selector) to the recent list
    save_on_click: bool = False
    # Number of recent captures kept on disk (0..5)
    recent_keep: int = 5
    # Interpreter with PyGObject (Gst/GstVideo) + numpy for the capture worker
    python: str = "/usr/bin/python3"


@dataclass
class UpdatesConfig:
    # Check the GitHub feed daily for a newer PC app (Windows installs it, Linux shows the command)
    check_host: bool = True
    # PC app update channel: "stable" or "beta" (the panel's channel lives in its device.json)
    channel: str = "stable"


@dataclass
class TelemetryConfig:
    # Stream aggregate system stats (CPU, temp, net, mem) over UDP 5009 while the `lava` scene runs
    enabled: bool = True
    hz: float = 2.0


@dataclass
class AudioLinkConfig:
    # Stream audio spectrum/onset features over UDP 5010 while the `aurora` scene runs
    enabled: bool = True
    hz: int = 30


@dataclass
class MarqueeConfig:
    # Fetch live weather/alerts/news and stream over UDP 5011 while the `marquee` scene runs
    enabled: bool = True


@dataclass
class AppConfig:
    tv: TVConfig = field(default_factory=TVConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    power: PowerConfig = field(default_factory=PowerConfig)
    corner: CornerConfig = field(default_factory=CornerConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    mouse: MouseConfig = field(default_factory=MouseConfig)
    screen: ScreenConfig = field(default_factory=ScreenConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    audio_link: AudioLinkConfig = field(default_factory=AudioLinkConfig)
    marquee: MarqueeConfig = field(default_factory=MarqueeConfig)
    config_path: Path = DEFAULT_CONFIG_PATH
    client_key_path: Path = DEFAULT_CLIENT_KEY_PATH

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
        cfg = cls(config_path=path)
        if not path.exists():
            if oslayer.current().name == "windows":
                # First run on Windows: no hot corner until the user picks one in Settings (a corner that dims
                # the whole screen surprises a new user, and Windows 11's Widgets button sits bottom-left)
                cfg.corner.enabled = False
            cfg.save()
            return cfg

        try:
            with open(path, "rb") as f:
                raw = tomllib.load(f)
        except Exception as e:
            logger.warning("Failed to parse %s: %s (using defaults)", path, e)
            return cfg

        if isinstance(raw.get("tv"), dict):
            t = raw["tv"]
            cfg.tv = TVConfig(
                ip=str(t.get("ip", cfg.tv.ip)),
                mac=str(t.get("mac", cfg.tv.mac)),
                pc_input=str(t.get("pc_input", cfg.tv.pc_input)),
                use_ssl=bool(t.get("use_ssl", cfg.tv.use_ssl)),
                connect_timeout_s=float(t.get("connect_timeout_s", cfg.tv.connect_timeout_s)),
                wol_broadcast=str(t.get("wol_broadcast", cfg.tv.wol_broadcast)),
            )

        if isinstance(raw.get("display"), dict):
            dsp = raw["display"]
            cfg.display = DisplayConfig(
                backend=str(dsp.get("backend", cfg.display.backend)).strip().lower() or "auto",
                profile=str(dsp.get("profile", cfg.display.profile)).strip(),
                monitor=str(dsp.get("monitor", cfg.display.monitor)).strip(),
                ddc_brightness=str(dsp.get("ddc_brightness", cfg.display.ddc_brightness)).strip().lower() or "auto",
            )

        if isinstance(raw.get("power"), dict):
            p = raw["power"]
            cfg.power = PowerConfig(
                wake_on_boot=bool(p.get("wake_on_boot", cfg.power.wake_on_boot)),
                switch_input_on_wake=bool(p.get("switch_input_on_wake", cfg.power.switch_input_on_wake)),
                power_off_on_suspend=bool(p.get("power_off_on_suspend", cfg.power.power_off_on_suspend)),
                power_off_on_shutdown=bool(p.get("power_off_on_shutdown", cfg.power.power_off_on_shutdown)),
                input_aware=bool(p.get("input_aware", cfg.power.input_aware)),
                screen_off_on_lock=bool(p.get("screen_off_on_lock", cfg.power.screen_off_on_lock)),
                lock_screen_off_delay_s=float(p.get("lock_screen_off_delay_s", cfg.power.lock_screen_off_delay_s)),
                idle_screen_off_s=int(p.get("idle_screen_off_s", cfg.power.idle_screen_off_s)),
                idle_poll_interval_s=float(p.get("idle_poll_interval_s", cfg.power.idle_poll_interval_s)),
                away_idle_minutes=max(0, int(p.get("away_idle_minutes", cfg.power.away_idle_minutes))),
                wake_on_pointer_when_off=bool(
                    p.get("wake_on_pointer_when_off", cfg.power.wake_on_pointer_when_off)
                ),
                pointer_wake_grace_s=float(p.get("pointer_wake_grace_s", cfg.power.pointer_wake_grace_s)),
            )

        if isinstance(raw.get("corner"), dict):
            c = raw["corner"]
            # Hand-written `position = "none"` (or "off") means the same as enabled = false
            pos_none = corner_choice(c.get("position")) == CORNER_NONE
            cfg.corner = CornerConfig(
                enabled=bool(c.get("enabled", cfg.corner.enabled)) and not pos_none,
                action=str(c.get("action", cfg.corner.action)),
                show_popup=bool(c.get("show_popup", cfg.corner.show_popup)),
                park_delay_ms=int(c.get("park_delay_ms", cfg.corner.park_delay_ms)),
                dim_percent=int(c.get("dim_percent", cfg.corner.dim_percent)),
                standby_wake_grace_s=float(c.get("standby_wake_grace_s", cfg.corner.standby_wake_grace_s)),
                corner_width_px=int(c.get("corner_width_px", cfg.corner.corner_width_px)),
                corner_height_px=int(c.get("corner_height_px", cfg.corner.corner_height_px)),
                position=corner_position(c.get("position", cfg.corner.position)),
                http_port=int(c.get("http_port", cfg.corner.http_port)),
                inhibit_sleep=bool(c.get("inhibit_sleep", cfg.corner.inhibit_sleep)),
                inhibit_screensaver=bool(c.get("inhibit_screensaver", cfg.corner.inhibit_screensaver)),
                inhibit_systemd=bool(c.get("inhibit_systemd", cfg.corner.inhibit_systemd)),
            )

        if isinstance(raw.get("audio"), dict):
            a = raw["audio"]
            raw_quick = a.get("quick_sinks", [])
            quick_sinks = (
                [str(s).strip() for s in raw_quick if isinstance(s, str) and s.strip()]
                if isinstance(raw_quick, list)
                else []
            )
            raw_labels = a.get("sink_labels", {})
            sink_labels = (
                {
                    str(k).strip(): str(v).strip()
                    for k, v in raw_labels.items()
                    if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
                }
                if isinstance(raw_labels, dict)
                else {}
            )
            cfg.audio = AudioConfig(
                quick_sinks=quick_sinks,
                sink_labels=sink_labels,
            )

        if isinstance(raw.get("mouse"), dict):
            m = raw["mouse"]
            cfg.mouse = MouseConfig(
                enabled=bool(m.get("enabled", cfg.mouse.enabled)),
                target_host=str(m.get("target_host", cfg.mouse.target_host)),
                udp_port=int(m.get("udp_port", cfg.mouse.udp_port)),
                hz=max(5, min(120, int(m.get("hz", cfg.mouse.hz)))),
                send_localhost=bool(m.get("send_localhost", cfg.mouse.send_localhost)),
            )

        if isinstance(raw.get("updates"), dict):
            u = raw["updates"]
            ch = str(u.get("channel", cfg.updates.channel)).strip().lower()
            cfg.updates = UpdatesConfig(
                check_host=bool(u.get("check_host", cfg.updates.check_host)),
                channel=ch if ch in ("stable", "beta") else "stable",
            )

        if isinstance(raw.get("screen"), dict):
            sc = raw["screen"]
            sampler = str(sc.get("sampler", cfg.screen.sampler))
            cfg.screen = ScreenConfig(
                enabled=bool(sc.get("enabled", cfg.screen.enabled)),
                target_host=str(sc.get("target_host", cfg.screen.target_host)),
                udp_port=int(sc.get("udp_port", cfg.screen.udp_port)),
                fps=max(5, min(60, int(sc.get("fps", cfg.screen.fps)))),
                send_localhost=bool(sc.get("send_localhost", cfg.screen.send_localhost)),
                dismiss_hud_on_select=bool(sc.get("dismiss_hud_on_select", cfg.screen.dismiss_hud_on_select)),
                undim_while_selecting=bool(sc.get("undim_while_selecting", cfg.screen.undim_while_selecting)),
                sampler=sampler if sampler in ("linear", "detail", "sharp", "pixel", "outline") else "linear",
                contrast=max(-8, min(8, int(sc.get("contrast", cfg.screen.contrast)))),
                save_on_click=bool(sc.get("save_on_click", cfg.screen.save_on_click)),
                recent_keep=max(0, min(5, int(sc.get("recent_keep", cfg.screen.recent_keep)))),
                python=str(sc.get("python", cfg.screen.python)),
            )

        if isinstance(raw.get("telemetry"), dict):
            tel = raw["telemetry"]
            raw_hz = tel.get("hz", cfg.telemetry.hz)
            try:
                parsed_hz = float(raw_hz)
            except (TypeError, ValueError):
                parsed_hz = cfg.telemetry.hz
            if not math.isfinite(parsed_hz):
                parsed_hz = cfg.telemetry.hz
            cfg.telemetry = TelemetryConfig(
                enabled=bool(tel.get("enabled", cfg.telemetry.enabled)),
                hz=max(0.5, min(5.0, parsed_hz)),
            )

        if isinstance(raw.get("audio_link"), dict):
            al = raw["audio_link"]
            raw_hz = al.get("hz", cfg.audio_link.hz)
            try:
                parsed_hz = float(raw_hz)
            except (TypeError, ValueError):
                parsed_hz = float(cfg.audio_link.hz)
            if not math.isfinite(parsed_hz):
                parsed_hz = float(cfg.audio_link.hz)
            cfg.audio_link = AudioLinkConfig(
                enabled=bool(al.get("enabled", cfg.audio_link.enabled)),
                hz=max(5, min(40, round(parsed_hz))),
            )

        if isinstance(raw.get("marquee"), dict):
            mq = raw["marquee"]
            cfg.marquee = MarqueeConfig(
                enabled=bool(mq.get("enabled", cfg.marquee.enabled)),
            )

        return cfg

    def render_toml(self) -> str:
        def b(val: bool) -> str:
            return "true" if val else "false"

        if self.audio.quick_sinks:
            quick_lines = "\n".join(f"    {json.dumps(s)}," for s in self.audio.quick_sinks)
            quick_sinks_toml = f"[\n{quick_lines}\n]"
        else:
            quick_sinks_toml = "[]"

        label_entries = [
            f"{json.dumps(k)} = {json.dumps(v.strip())}"
            for k, v in sorted(self.audio.sink_labels.items())
            if k.strip() and v.strip()
        ]
        labels_section = ("\n[audio.sink_labels]\n" + "\n".join(label_entries) + "\n") if label_entries else ""

        return f"""# Lumitron PC companion config

[tv]
ip = "{self.tv.ip}"
mac = "{self.tv.mac}"
# PC HDMI input (e.g. "HDMI_1", "HDMI_2"). Auto-detected when you run `lumitron pair`.
pc_input = "{self.tv.pc_input}"
use_ssl = {b(self.tv.use_ssl)}
connect_timeout_s = {self.tv.connect_timeout_s}
wol_broadcast = "{self.tv.wol_broadcast}"

[display]
# "auto" (LG webOS when [tv] ip is set, otherwise none), "lg_webos", "ddcci" (DDC/CI monitor), or "none" (panel only)
backend = {json.dumps(self.display.backend)}
# DDC/CI only. profile: shipped profile name or path to a .toml ("" = match by EDID).
# monitor: "" (auto), a model name/glob, or "model=..., serial=..., connector=..." (`lumitron displays` lists them)
profile = {json.dumps(self.display.profile)}
monitor = {json.dumps(self.display.monitor)}
# "auto" (KDE PowerDevil keeps DDC brightness on Plasma; lumitron drives it elsewhere), "on", or "off"
ddc_brightness = {json.dumps(self.display.ddc_brightness)}

[power]
# Wake TV via Wake-on-LAN on login / resume from suspend
wake_on_boot = {b(self.power.wake_on_boot)}
# Ensure TV switches back to pc_input when waking
switch_input_on_wake = {b(self.power.switch_input_on_wake)}
# Put TV into full standby on PC suspend / shutdown (lets LG run OLED pixel cleaning)
power_off_on_suspend = {b(self.power.power_off_on_suspend)}
power_off_on_shutdown = {b(self.power.power_off_on_shutdown)}
# Only turn off / blank TV if it is currently showing pc_input
input_aware = {b(self.power.input_aware)}
# Turn off OLED panel (keeping HDMI link intact) when KDE screen locks
screen_off_on_lock = {b(self.power.screen_off_on_lock)}
lock_screen_off_delay_s = {self.power.lock_screen_off_delay_s}
# Turn off OLED panel after N seconds of desktop inactivity (0 = disabled)
idle_screen_off_s = {self.power.idle_screen_off_s}
idle_poll_interval_s = {self.power.idle_poll_interval_s}
# Mark user as away for automatic panel updates after N minutes of desktop inactivity (0 = screen lock only)
away_idle_minutes = {self.power.away_idle_minutes}
# Wake TV via Wake-on-LAN on mouse movement when the TV is off (including manual power-off / lock screen)
wake_on_pointer_when_off = {b(self.power.wake_on_pointer_when_off)}
pointer_wake_grace_s = {self.power.pointer_wake_grace_s}

[corner]
# Corner keep-awake & dim (park the pointer in the corner)
# false = no hot corner at all: no park, no dim, no HUD (Settings > Corner > None). The tray icon still opens
# the manager. `position` below is kept for when it is turned back on.
enabled = {b(self.corner.enabled)}
# "dim" = KDE compositor dimming + keep PC awake (suppresses TV idle blanking too)
# "screen_off" = TV OLED panel completely off + keep PC awake
action = "{self.corner.action}"
# Show minimalist dark-mode HUD pill in that corner when parked
show_popup = {b(self.corner.show_popup)}
park_delay_ms = {self.corner.park_delay_ms}
# Brightness while parked: absolute 0-100 on KDE's brightness scale (HUD left handle)
dim_percent = {self.corner.dim_percent}
# After corner-click TV standby: ignore pointer activity this long, then any movement wakes the TV
standby_wake_grace_s = {self.corner.standby_wake_grace_s}
corner_width_px = {self.corner.corner_width_px}
corner_height_px = {self.corner.corner_height_px}
# bottom-left | bottom-right | top-left | top-right ("none" is read as enabled = false)
position = "{self.corner.position}"
http_port = {self.corner.http_port}
inhibit_sleep = {b(self.corner.inhibit_sleep)}
inhibit_screensaver = {b(self.corner.inhibit_screensaver)}
inhibit_systemd = {b(self.corner.inhibit_systemd)}

[audio]
# PipeWire audio output sinks displayed in the compact HUD popup for quick switching
quick_sinks = {quick_sinks_toml}
{labels_section}
[mouse]
# Stream coalesced mouse motion & clicks over UDP to Lumitron ESP32 panels
enabled = {b(self.mouse.enabled)}
target_host = "{self.mouse.target_host}"
udp_port = {self.mouse.udp_port}
hz = {self.mouse.hz}
send_localhost = {b(self.mouse.send_localhost)}

[screen]
# Mirror a selected desktop rectangle onto Lumitron panels (demo_screenshot.py)
enabled = {b(self.screen.enabled)}
target_host = "{self.screen.target_host}"
udp_port = {self.screen.udp_port}
fps = {self.screen.fps}
send_localhost = {b(self.screen.send_localhost)}
# Hide the corner HUD as soon as the selector opens
dismiss_hud_on_select = {b(self.screen.dismiss_hud_on_select)}
# Temporarily unload KWin's "Dim Inactive" effect while the selector is open
undim_while_selecting = {b(self.screen.undim_while_selecting)}
# "linear" (Smooth), "detail" (DPID, photos/text), "sharp", "pixel" (pixel art), "outline" (pixel art + outlines)
sampler = "{self.screen.sampler}"
# Contrast steps about mid-grey, -8..+8 (Ctrl+wheel in the selector, or `lumitron screen contrast +1`)
contrast = {self.screen.contrast}
# Save every still capture (left-click in the selector) to the recent list
save_on_click = {b(self.screen.save_on_click)}
# Number of recent captures kept on disk (0..5)
recent_keep = {max(0, min(5, int(self.screen.recent_keep)))}
# Interpreter with PyGObject (Gst/GstVideo) + numpy for the capture worker
python = "{self.screen.python}"

[updates]
# Check daily for a newer PC app (Windows installs it on "Update now"; Linux shows the command to run)
check_host = {b(self.updates.check_host)}
# PC app update channel: "stable" or "beta" (the panel's own channel is set in its device.json)
channel = {json.dumps(self.updates.channel)}

[telemetry]
# Stream aggregate system stats (CPU, temperature, network, RAM) over UDP 5009 while the `lava` scene runs
enabled = {b(self.telemetry.enabled)}
hz = {self.telemetry.hz}

[audio_link]
# Stream audio spectrum/onset features over UDP 5010 while the `aurora` scene runs
enabled = {b(self.audio_link.enabled)}
hz = {self.audio_link.hz}

[marquee]
# Fetch live weather/alerts/news and stream over UDP 5011 while the `marquee` scene runs
enabled = {b(self.marquee.enabled)}
"""

    def save(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(self.render_toml(), encoding="utf-8")
        logger.info("Saved configuration to %s", self.config_path)
