"""Minimal EDID 1.x parser: just the identity fields monitor selection and profile matching need.

Pitfalls handled:
- Bytes 8-9 pack the 3-letter PNP id big-endian, 5 bits per letter, 1 = "A"; 0 or >26 is invalid.
- Product code (bytes 10-11) and the 32-bit serial (12-15) are little-endian.
- Display descriptors (4 x 18 bytes from 54) carry the name (0xFC) and serial string (0xFF); the text is at most 13
  bytes, terminated by 0x0A and padded with 0x20. Many monitors leave the binary serial 0 and only fill 0xFF,
  others do the opposite; some repeat a dummy (0x01010101). The serial string wins when present.
- Checksum errors are tolerated (cheap KVMs and some Windows registry copies break it); we only need identity.
"""

from __future__ import annotations

from dataclasses import dataclass

EDID_HEADER = bytes((0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00))
_DUMMY_SERIALS = {0, 0x01010101, 0xFFFFFFFF}


class EDIDError(ValueError):
    pass


@dataclass(frozen=True)
class EDIDIdentity:
    manufacturer: str
    product_code: int
    model: str
    serial: str


def pnp_id(hi: int, lo: int) -> str:
    word = (hi << 8) | lo
    letters = [(word >> shift) & 0x1F for shift in (10, 5, 0)]
    if any(not 1 <= v <= 26 for v in letters):
        return ""
    return "".join(chr(ord("A") - 1 + v) for v in letters)


def _descriptor_text(block: bytes) -> str:
    text = block[5:18].split(b"\x0a", 1)[0].split(b"\x00", 1)[0]  # junk after the terminator is common
    return text.decode("cp437", errors="replace").strip()


def parse_edid(data: bytes) -> EDIDIdentity:
    if len(data) < 128:
        raise EDIDError(f"EDID too short ({len(data)} bytes)")
    if data[:8] != EDID_HEADER:
        raise EDIDError("EDID header missing")
    manufacturer = pnp_id(data[8], data[9])
    product_code = data[10] | (data[11] << 8)
    binary_serial = int.from_bytes(data[12:16], "little")
    model = serial = ""
    for off in (54, 72, 90, 108):
        block = data[off : off + 18]
        if block[0:3] != b"\x00\x00\x00":  # a detailed timing descriptor, not a text one
            continue
        tag = block[3]
        if tag == 0xFC and not model:
            model = _descriptor_text(block)
        elif tag == 0xFF and not serial:
            serial = _descriptor_text(block)
    if not serial and binary_serial not in _DUMMY_SERIALS:
        serial = str(binary_serial)
    return EDIDIdentity(manufacturer=manufacturer, product_code=product_code, model=model, serial=serial)


def mask_serial(serial: str) -> str:
    """For logs and `lumitron displays`: enough to tell two units apart, not enough to identify one."""
    s = serial.strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "*" * len(s)
    return "*" * (len(s) - 3) + s[-3:]
