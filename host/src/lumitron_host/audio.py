"""PipeWire / PulseAudio audio output (sink) discovery and quick-switching via pactl."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .config import AudioConfig

logger = logging.getLogger("lumitron_host.audio")

_NOISY_SUFFIXES = (
    " Analog Stereo",
    " Digital Stereo",
    " Stereo",
)


def derive_default_label(sink: dict[str, Any]) -> str:
    """Return a clean short fallback name for a PipeWire sink."""
    props = sink.get("properties")
    if isinstance(props, dict):
        nick = props.get("node.nick")
        if isinstance(nick, str) and nick.strip():
            return nick.strip()

    desc = str(sink.get("description") or "").strip()
    if desc:
        for suffix in _NOISY_SUFFIXES:
            if desc.endswith(suffix) and len(desc) > len(suffix):
                desc = desc[: -len(suffix)].strip()
                break
        if len(desc) > 22:
            desc = desc[:21].rstrip() + "…"
        return desc

    name = str(sink.get("name") or "").strip()
    return name[:22] if name else "Audio"


class AudioManager:
    """Async PipeWire/PulseAudio sink lister and switcher backed by pactl."""

    async def _run_pactl(self, *args: str) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "pactl",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        return (
            proc.returncode or 0,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )

    async def list_sinks(self) -> tuple[list[dict[str, Any]], str]:
        """Return (sinks, default_sink_name) from PipeWire via pactl."""
        try:
            sinks_res, default_res = await asyncio.gather(
                self._run_pactl("-f", "json", "list", "sinks"),
                self._run_pactl("get-default-sink"),
            )
        except FileNotFoundError:
            logger.debug("pactl not installed; audio sink switching unavailable")
            return [], ""
        except Exception as e:
            logger.debug("Failed querying PipeWire sinks: %s", e)
            return [], ""

        rc_sinks, out_sinks, err_sinks = sinks_res
        rc_def, out_def, _ = default_res
        default_sink = out_def.strip() if rc_def == 0 else ""

        if rc_sinks != 0:
            logger.debug("pactl list sinks failed (%d): %s", rc_sinks, err_sinks.strip())
            return [], default_sink

        try:
            raw_sinks = json.loads(out_sinks)
        except Exception as e:
            logger.debug("Failed parsing pactl sink JSON: %s", e)
            return [], default_sink

        if not isinstance(raw_sinks, list):
            return [], default_sink

        sinks: list[dict[str, Any]] = []
        for item in raw_sinks:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            description = str(item.get("description") or name).strip()
            sinks.append(
                {
                    "name": name,
                    "description": description,
                    "default_label": derive_default_label(item),
                    "active": name == default_sink,
                    "muted": bool(item.get("mute", False)),
                }
            )
        return sinks, default_sink

    async def set_default_sink(self, sink_name: str, unmute_all: bool = True) -> None:
        """Switch PipeWire default sink, move active playback streams, and clear mute."""
        target = sink_name.strip()
        if not target:
            raise ValueError("Missing sink name")

        rc, _, err = await self._run_pactl("set-default-sink", target)
        if rc != 0:
            raise RuntimeError(err.strip() or f"pactl set-default-sink failed (rc={rc})")

        # Best-effort move of active playback streams so currently playing audio switches immediately
        try:
            rc_in, out_in, _ = await self._run_pactl("list", "short", "sink-inputs")
            if rc_in == 0 and out_in.strip():
                input_ids = [
                    line.split("\t", 1)[0].strip()
                    for line in out_in.splitlines()
                    if line.strip() and line.split("\t", 1)[0].strip().isdigit()
                ]
                if input_ids:
                    await asyncio.gather(
                        *(self._run_pactl("move-sink-input", sid, target) for sid in input_ids),
                        return_exceptions=True,
                    )
        except Exception as e:
            logger.debug("Moving sink-inputs to %s failed (non-fatal): %s", target, e)

        if unmute_all:
            await self.set_all_sinks_mute(False)

        logger.info("Switched default audio output to %s", target)

    async def set_all_sinks_mute(self, muted: bool) -> None:
        """Apply mute state uniformly across all PipeWire sinks (no per-output mute memory)."""
        arg = "1" if muted else "0"
        sinks, _ = await self.list_sinks()
        targets = [str(s["name"]) for s in sinks if s.get("name")] or ["@DEFAULT_SINK@"]
        results = await asyncio.gather(
            *(self._run_pactl("set-sink-mute", t, arg) for t in targets),
            return_exceptions=True,
        )
        for t, res in zip(targets, results):
            if isinstance(res, Exception):
                logger.warning("Failed setting mute=%s on %s: %s", arg, t, res)
            elif res[0] != 0:
                logger.warning("pactl set-sink-mute %s %s failed: %s", t, arg, res[2].strip())
        logger.info("Set global audio mute -> %s (%d sinks)", arg, len(targets))


def merge_sinks_with_config(
    sinks: list[dict[str, Any]],
    default_sink: str,
    audio_cfg: AudioConfig,
) -> dict[str, Any]:
    """Combine live PipeWire sinks with persisted quick-selection & custom short labels."""
    quick_set = set(audio_cfg.quick_sinks)
    by_name: dict[str, dict[str, Any]] = {}
    enriched: list[dict[str, Any]] = []

    for sink in sinks:
        name = str(sink["name"])
        default_label = str(sink.get("default_label") or name)
        custom_label = audio_cfg.sink_labels.get(name, "").strip()
        entry = {
            "name": name,
            "description": str(sink.get("description") or name),
            "default_label": default_label,
            "custom_label": custom_label,
            "label": custom_label or default_label,
            "selected": name in quick_set,
            "active": bool(sink.get("active", name == default_sink)),
            "muted": bool(sink.get("muted", False)),
        }
        enriched.append(entry)
        by_name[name] = entry

    # Quick-switch list preserves the order in audio_cfg.quick_sinks for currently available sinks
    quick_sinks = [by_name[name] for name in audio_cfg.quick_sinks if name in by_name]
    default_muted = bool(by_name.get(default_sink, {}).get("muted", False))

    return {
        "default_sink": default_sink,
        "default_muted": default_muted,
        "sinks": enriched,
        "quick_sinks": quick_sinks,
    }
