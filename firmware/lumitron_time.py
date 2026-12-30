"""
lumitron_time.py -- Local wall-clock time from the RTC (set by NTP) with timezone + US DST.

Settings come from device.json "tz" (devices.local_settings; legacy fallback:
local_secrets.py TIMEZONE_OFFSET_HOURS, USE_US_DST). On desktop Python the OS local time is used as-is.

Fix vs demo_time.py: the DST hour is applied to the UTC seconds *before* the
tuple is built (localtime(utc + (tz + dst) * 3600)), so 23:xx standard time
during DST rolls over to 00:xx of the next day with the correct date and
weekday, instead of showing hour 24 on the old date.
"""

import time

try:
    import machine  # noqa: F401
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

import devices

_S = devices.local_settings()
TIMEZONE_OFFSET_HOURS = _S["tz_hours"]
USE_US_DST = _S["us_dst"]
del _S

# RTC years before this mean "never synced" (MicroPython boots at 2000-01-01)
MIN_VALID_YEAR = 2024


def is_us_dst(std_t):
    """
    True if local standard time tuple std_t = (Y, M, D, h, m, s, wd, yd) falls inside
    US Daylight Saving Time (2nd Sunday in March at 2:00 AM standard through 1st Sunday
    in November at 1:00 AM standard / 2:00 AM DST).
    """
    mo = std_t[1]
    if mo < 3 or mo > 11:
        return False
    if 3 < mo < 11:
        return True
    d = std_t[2]
    h = std_t[3]
    wd = std_t[6]  # 0=Mon .. 6=Sun (same in MicroPython and CPython)
    wd1 = (wd - (d - 1)) % 7
    first_sun = 1 + (6 - wd1) % 7
    if mo == 3:
        second_sun = first_sun + 7
        if d > second_sun:
            return True
        if d < second_sun:
            return False
        return h >= 2
    if d < first_sun:
        return True
    if d > first_sun:
        return False
    return h < 1


_VALID = False


def time_valid():
    """False until the RTC has been set (by NTP) on the board."""
    global _VALID
    if not IS_MICROPYTHON:
        return True
    if _VALID:
        return True
    if time.gmtime()[0] >= MIN_VALID_YEAR:
        _VALID = True
        return True
    return False


def local_time(tz_hours=None, use_dst=None):
    """(Y, M, D, h, m, s, wd, yd, dst_active) in local time."""
    if not IS_MICROPYTHON:
        t = time.localtime()
        return (t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7], bool(t[8] > 0))
    tz = TIMEZONE_OFFSET_HOURS if tz_hours is None else tz_hours
    dst_on = USE_US_DST if use_dst is None else use_dst
    utc = time.time()
    s = utc + int(tz * 3600)
    std = time.localtime(s if s > 0 else 0)  # before NTP the RTC sits near the epoch
    dst = 1 if (dst_on and is_us_dst(std)) else 0
    if dst:
        s = utc + int((tz + dst) * 3600)
        t = time.localtime(s if s > 0 else 0)
    else:
        t = std
    return (t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7], bool(dst))


def hhmm(t, use_12h=True, leading_zero=False):
    """('H' or 'HH', 'MM', is_pm) for a local_time() tuple."""
    h = t[3]
    is_pm = h >= 12
    if use_12h:
        h = h % 12
        if h == 0:
            h = 12
    hs = ("%02d" % h) if (leading_zero or not use_12h) else str(h)
    return hs, "%02d" % t[4], is_pm
