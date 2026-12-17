"""Recent mirror-capture store: up to 5 panel-sized RGB PNGs in ``<data_dir>/recent/``.

No per-device data (device id, IP, token, screen geometry) is ever stored here: only panel
dimensions, timestamps, source, surprise/revealed flags, and 1x RGB PNG files.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any

from . import imagefile as img
from . import oslayer

logger = logging.getLogger("lumitron_host.recent")

MAX_KEEP = 5
INDEX_VERSION = 1
VALID_SOURCES = frozenset({"click", "save-now", "loaded"})
_ID_RE = re.compile(r"^r-\d{8}-\d{6}-[0-9a-f]{4}$")
_ITEM_KEYS = ("id", "w", "h", "created", "source", "surprise", "revealed")


def clamp_keep(n: Any, default: int = MAX_KEEP) -> int:
    try:
        v = int(n)
    except (TypeError, ValueError):
        return default
    return max(0, min(MAX_KEEP, v))


def is_valid_id(item_id: Any) -> bool:
    return isinstance(item_id, str) and bool(_ID_RE.fullmatch(item_id))


def default_save_dir() -> Path:
    """Default folder for Save / Sendable dialogs (Pictures/Lumitron), created if needed."""
    p = Path.home() / "Pictures" / "Lumitron"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        p = Path.home()
    return p


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(data)
            f.flush()
        os.replace(tmp, dest)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


class RecentStore:
    """Thread-safe recent capture store backed by ``<data_dir>/recent/recent.json``."""

    def __init__(self, data_dir: Path | None = None, keep: int = MAX_KEEP):
        base = data_dir if data_dir is not None else oslayer.current().paths.data_dir
        self.dir = base / "recent"
        self.index_path = self.dir / "recent.json"
        self._lock = threading.Lock()
        self._keep = clamp_keep(keep)
        self._items: list[dict[str, Any]] = []
        self._loaded = False

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(self.dir, 0o700)
            except OSError:
                pass

    def _png_path(self, item_id: str) -> Path:
        return self.dir / f"{item_id}.png"

    def _save_locked(self) -> None:
        self._ensure_dir()
        doc = {
            "version": INDEX_VERSION,
            "keep": self._keep,
            "items": [{k: it[k] for k in _ITEM_KEYS} for it in self._items],
        }
        _atomic_write_bytes(self.index_path, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))

    def _prune_files_locked(self) -> None:
        keep_names = {f"{it['id']}.png" for it in self._items}
        try:
            entries = list(self.dir.iterdir())
        except OSError:
            return
        for p in entries:
            if p.name.endswith(".png") and p.name not in keep_names:
                try:
                    p.unlink()
                except OSError:
                    pass

    def _rebuild_locked(self) -> None:
        """Rebuild index from existing PNG files when recent.json is missing or corrupt."""
        if self.index_path.exists():
            try:
                os.replace(self.index_path, self.dir / "recent.json.bad")
            except OSError:
                pass
        candidates: list[tuple[int, str, Path]] = []
        try:
            for p in self.dir.iterdir():
                if not p.name.endswith(".png") or not p.is_file():
                    continue
                stem = p.stem
                if not is_valid_id(stem):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                candidates.append((st.st_mtime_ns, stem, p))
        except OSError:
            pass
        candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
        items: list[dict[str, Any]] = []
        for mtime_ns, stem, p in candidates:
            if len(items) >= MAX_KEEP:
                break
            try:
                dec = img.read_png_file(p)
            except img.ImageFileError:
                continue
            if not (1 <= dec.w <= img.MAX_DIM and 1 <= dec.h <= img.MAX_DIM):
                continue
            dt = datetime.datetime.fromtimestamp(mtime_ns / 1e9, tz=datetime.timezone.utc).astimezone()
            items.append({
                "id": stem,
                "w": dec.w,
                "h": dec.h,
                "created": dt.isoformat(timespec="seconds"),
                "source": "loaded",
                "surprise": False,
                "revealed": True,
            })
        self._items = items
        self._prune_files_locked()
        if self.dir.exists():
            self._save_locked()

    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.index_path.exists():
            if self.dir.exists():
                self._rebuild_locked()
            return
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != INDEX_VERSION or not isinstance(raw.get("items"), list):
                raise ValueError("bad recent.json schema")
            # Enforce hard cap of 5 only; never delete existing captures just because keep was lowered
            cleaned: list[dict[str, Any]] = []
            seen: set[str] = set()
            dirty = raw.get("keep") != self._keep
            for entry in raw["items"]:
                if not isinstance(entry, dict):
                    dirty = True
                    continue
                iid = entry.get("id")
                if not is_valid_id(iid) or iid in seen:
                    dirty = True
                    continue
                if not self._png_path(iid).is_file():
                    dirty = True
                    continue
                w, h = entry.get("w"), entry.get("h")
                if not (isinstance(w, int) and isinstance(h, int) and 1 <= w <= img.MAX_DIM and 1 <= h <= img.MAX_DIM):
                    dirty = True
                    continue
                source = entry.get("source")
                if source not in VALID_SOURCES:
                    source = "loaded"
                    dirty = True
                created = entry.get("created")
                if not isinstance(created, str) or not created:
                    created = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                    dirty = True
                surprise = bool(entry.get("surprise", False))
                revealed = bool(entry.get("revealed", True))
                if len(cleaned) >= MAX_KEEP:
                    dirty = True
                    continue
                seen.add(iid)
                cleaned.append({
                    "id": iid,
                    "w": w,
                    "h": h,
                    "created": created,
                    "source": source,
                    "surprise": surprise,
                    "revealed": revealed,
                })
            self._items = cleaned
            self._prune_files_locked()
            if dirty:
                self._save_locked()
        except Exception as e:
            logger.warning("Rebuilding unreadable %s: %s", self.index_path, e)
            self._rebuild_locked()

    def _new_id_locked(self, now: datetime.datetime) -> str:
        stamp = now.strftime("%Y%m%d-%H%M%S")
        existing = {it["id"] for it in self._items}
        for _ in range(32):
            iid = f"r-{stamp}-{secrets.token_hex(2)}"
            if iid not in existing and not self._png_path(iid).exists():
                return iid
        return f"r-{stamp}-{secrets.token_hex(2)}"

    def set_keep(self, keep: int) -> int:
        new_keep = clamp_keep(keep)
        with self._lock:
            self._load_locked()
            self._keep = new_keep
            if self.dir.exists() or self._items:
                self._save_locked()
            return self._keep

    def add(
        self,
        w: int,
        h: int,
        rgb: bytes,
        *,
        source: str,
        surprise: bool = False,
        revealed: bool = True,
    ) -> dict[str, Any]:
        if source not in VALID_SOURCES:
            raise ValueError(f"invalid recent source {source!r}")
        png = img.write_png(w, h, rgb)
        with self._lock:
            self._load_locked()
            self._ensure_dir()
            prev_len = len(self._items)
            now = datetime.datetime.now().astimezone()
            iid = self._new_id_locked(now)
            _atomic_write_bytes(self._png_path(iid), png)
            item = {
                "id": iid,
                "w": int(w),
                "h": int(h),
                "created": now.isoformat(timespec="seconds"),
                "source": source,
                "surprise": bool(surprise),
                "revealed": bool(revealed),
            }
            self._items.insert(0, item)
            # Never shrink below existing count when already exceeding keep; always enforce hard cap 5
            limit = min(MAX_KEEP, max(self._keep, prev_len, 1))
            if len(self._items) > limit:
                self._items = self._items[:limit]
            self._prune_files_locked()
            self._save_locked()
            return self._public_item(item)

    def _public_item(self, item: dict[str, Any]) -> dict[str, Any]:
        out = {k: item[k] for k in _ITEM_KEYS}
        if out["revealed"]:
            out["url"] = self._png_path(out["id"]).resolve().as_uri()
        return out

    def list_items(self) -> list[dict[str, Any]]:
        with self._lock:
            self._load_locked()
            return [self._public_item(it) for it in self._items]

    def list_view(self, save_dir: Path | None = None) -> dict[str, Any]:
        sdir = save_dir if save_dir is not None else default_save_dir()
        with self._lock:
            self._load_locked()
            return {
                "keep": self._keep,
                "default_save_url": sdir.resolve().as_uri(),
                "items": [self._public_item(it) for it in self._items],
            }

    def get_rgb(self, item_id: str) -> tuple[dict[str, Any], bytes] | None:
        if not is_valid_id(item_id):
            return None
        with self._lock:
            self._load_locked()
            item = next((it for it in self._items if it["id"] == item_id), None)
            if item is None:
                return None
            path = self._png_path(item_id)
            try:
                dec = img.read_png_file(path)
            except img.ImageFileError:
                return None
            return dict(item), dec.rgb

    def find_matching(self, w: int, h: int, rgb: bytes) -> dict[str, Any] | None:
        """Return the existing public item if an identical (w, h, rgb) frame is already stored."""
        with self._lock:
            self._load_locked()
            for it in self._items:
                if it["w"] != w or it["h"] != h:
                    continue
                try:
                    dec = img.read_png_file(self._png_path(it["id"]))
                except img.ImageFileError:
                    continue
                if dec.rgb == rgb:
                    return self._public_item(it)
            return None

    def mark_revealed(self, item_id: str) -> bool:
        if not is_valid_id(item_id):
            return False
        with self._lock:
            self._load_locked()
            for it in self._items:
                if it["id"] == item_id:
                    if not it["revealed"]:
                        it["revealed"] = True
                        self._save_locked()
                    return True
            return False

    def remove(self, item_id: str) -> bool:
        if not is_valid_id(item_id):
            return False
        with self._lock:
            self._load_locked()
            before = len(self._items)
            self._items = [it for it in self._items if it["id"] != item_id]
            if len(self._items) == before:
                return False
            try:
                self._png_path(item_id).unlink()
            except OSError:
                pass
            self._save_locked()
            return True
