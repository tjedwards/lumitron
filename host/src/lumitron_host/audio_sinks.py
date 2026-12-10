"""Audio sink view shared by every platform: merges live sinks with config.toml's quick list and labels."""

from __future__ import annotations

from typing import Any

from .config import AudioConfig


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
