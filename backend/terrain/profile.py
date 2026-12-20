"""Builds a terrain profile between two towers using the best source available."""

import math
from functools import lru_cache

from .sources import SourceError, default_sources

EARTH_RADIUS_KM = 6371.0088

_SOURCES = None


def get_sources():
    global _SOURCES
    if _SOURCES is None:
        _SOURCES = default_sources()
    return _SOURCES


def set_sources(sources):
    """Used by tests to swap in local sources."""
    global _SOURCES
    _SOURCES = sources
    _cached_profile.cache_clear()


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def great_circle_points(lat1, lon1, lat2, lon2, n_intervals):
    """n_intervals + 1 evenly spaced points on the great circle from A to B."""
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    d = 2 * math.asin(min(1.0, math.sqrt(
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin((l2 - l1) / 2) ** 2
    )))
    pts = []
    for i in range(n_intervals + 1):
        f = i / n_intervals
        if d < 1e-12:
            pts.append((lat1, lon1))
            continue
        a = math.sin((1 - f) * d) / math.sin(d)
        b = math.sin(f * d) / math.sin(d)
        x = a * math.cos(p1) * math.cos(l1) + b * math.cos(p2) * math.cos(l2)
        y = a * math.cos(p1) * math.sin(l1) + b * math.cos(p2) * math.sin(l2)
        z = a * math.sin(p1) + b * math.sin(p2)
        pts.append((math.degrees(math.atan2(z, math.hypot(x, y))),
                    math.degrees(math.atan2(y, x))))
    return pts


def _pick_order(lat1, lon1, lat2, lon2, preferred=None):
    """Sources that cover both towers and the midpoint, best first."""
    mid = great_circle_points(lat1, lon1, lat2, lon2, 2)[1]
    usable = [s for s in get_sources()
              if s.covers(lat1, lon1) and s.covers(lat2, lon2) and s.covers(*mid)]
    if preferred:
        usable.sort(key=lambda s: 0 if s.id == preferred else 1)
    return usable


def build_profile(lat1, lon1, lat2, lon2, preferred=None):
    # Round so tiny map jitter still hits the cache (about 1 cm).
    key = tuple(round(v, 7) for v in (lat1, lon1, lat2, lon2))
    return _cached_profile(*key, preferred)


@lru_cache(maxsize=512)
def _cached_profile(lat1, lon1, lat2, lon2, preferred):
    total_km = haversine_km(lat1, lon1, lat2, lon2)
    errors = []
    for i, source in enumerate(_pick_order(lat1, lon1, lat2, lon2, preferred)):
        # Sample at the data's own spacing, capped so long links stay fast.
        total_m = total_km * 1000.0
        n = max(2, math.ceil(total_m / source.resolution_m))
        n = min(n, source.max_points)
        pts = great_circle_points(lat1, lon1, lat2, lon2, n)
        try:
            heights = source.sample(pts)
        except SourceError as exc:
            errors.append(f"{source.id}: {exc}")
            continue
        return {
            "points": [
                {
                    "distance": total_km * k / n,
                    "elevation": round(h, 2),
                    "lat": la,
                    "lon": lo,
                }
                for k, ((la, lo), h) in enumerate(zip(pts, heights))
            ],
            "source": source.describe(),
            "spacing_m": round(total_m / n, 2),
            "count": len(pts),
            "distance_km": total_km,
            "fallback_used": i > 0,
            "errors": errors,
        }
    raise SourceError("All terrain sources failed: " + "; ".join(errors))


def point_elevation(lat, lon):
    errors = []
    for source in get_sources():
        if not source.covers(lat, lon):
            continue
        try:
            return {"elevation": round(source.sample([(lat, lon)])[0], 2),
                    "source": source.describe()}
        except SourceError as exc:
            errors.append(f"{source.id}: {exc}")
    raise SourceError("All terrain sources failed: " + "; ".join(errors))
