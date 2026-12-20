"""Builds a terrain profile between two towers using the best source available.

For each point the best source with data wins. Gaps (for example water or a
country GEM-15 does not cover) are filled by the next source, so a link always
gets a full profile.

When the winning source also has bare ground (GEM-15 DTM), every point gets:
  elevation  surface height used for line of sight (ground + buildings/trees)
  ground     bare ground height
  obstacle   buildings or trees above the ground (elevation - ground)
"""

import math
from collections import Counter
from functools import lru_cache

from .sources import SourceError, default_sources

EARTH_RADIUS_KM = 6371.0088
# Below this, surface minus ground is treated as noise, not an obstacle.
OBSTACLE_MIN_M = 2.0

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
    """Sources that cover at least one tower or the midpoint, best first."""
    mid = great_circle_points(lat1, lon1, lat2, lon2, 2)[1]
    usable = [s for s in get_sources()
              if s.covers(lat1, lon1) or s.covers(lat2, lon2) or s.covers(*mid)]
    if preferred:
        usable.sort(key=lambda s: 0 if s.id == preferred else 1)
    return usable


def _fill(pts, order):
    """Fill surface/ground for every point, best source first."""
    n = len(pts)
    surface = [None] * n
    ground = [None] * n
    used_by = [None] * n
    errors = []
    res_seen = {}
    for source in order:
        todo = [i for i in range(n) if surface[i] is None]
        if not todo:
            break
        todo = [i for i in todo if source.covers(*pts[i])]
        if not todo:
            continue
        try:
            layers = source.sample_layers([pts[i] for i in todo])
        except SourceError as exc:
            errors.append(f"{source.id}: {exc}")
            continue
        if layers.get("resolution_m"):
            res_seen[source.id] = layers["resolution_m"]
        g_list = layers.get("ground") or [None] * len(todo)
        for i, s, g in zip(todo, layers["surface"], g_list):
            if s is None:
                continue
            surface[i] = s
            used_by[i] = source
            ground[i] = g
        # Tiny holes (a few points) are bridged from their neighbours instead of
        # opening another data source over the internet just for them.
        _bridge_small_gaps(surface, ground, used_by, source)
    return surface, ground, used_by, errors, res_seen


SMALL_GAP_POINTS = 5


def _bridge_small_gaps(surface, ground, used_by, source):
    n = len(surface)
    i = 0
    while i < n:
        if surface[i] is not None:
            i += 1
            continue
        j = i
        while j < n and surface[j] is None:
            j += 1
        left, right = i - 1, j
        if (j - i) <= SMALL_GAP_POINTS and left >= 0 and right < n \
                and used_by[left] is source and used_by[right] is source:
            for k in range(i, j):
                f = (k - left) / (right - left)
                surface[k] = surface[left] + f * (surface[right] - surface[left])
                if ground[left] is not None and ground[right] is not None:
                    ground[k] = ground[left] + f * (ground[right] - ground[left])
                used_by[k] = source
        i = j


def build_profile(lat1, lon1, lat2, lon2, preferred=None):
    # Round so tiny map jitter still hits the cache (about 1 cm).
    key = tuple(round(v, 7) for v in (lat1, lon1, lat2, lon2))
    return _cached_profile(*key, preferred)


@lru_cache(maxsize=512)
def _cached_profile(lat1, lon1, lat2, lon2, preferred):
    total_km = haversine_km(lat1, lon1, lat2, lon2)
    order = _pick_order(lat1, lon1, lat2, lon2, preferred)
    if not order:
        raise SourceError("No terrain source covers this link")

    # Sample at the best source's own spacing, capped so long links stay fast.
    best = order[0]
    total_m = total_km * 1000.0
    n = max(2, math.ceil(total_m / best.resolution_m))
    n = min(n, best.max_points)
    pts = great_circle_points(lat1, lon1, lat2, lon2, n)

    surface, ground, used_by, errors, res_seen = _fill(pts, order)
    missing = sum(1 for s in surface if s is None)
    if missing == len(pts):
        raise SourceError("All terrain sources failed: " + "; ".join(errors))
    if missing:
        errors.append(f"{missing} points had no data in any source and were set to 0")

    counts = Counter(s.id for s in used_by if s is not None)
    main_id = counts.most_common(1)[0][0]
    main = next(s for s in order if s.id == main_id)

    points = []
    for k, (la, lo) in enumerate(pts):
        s = surface[k] if surface[k] is not None else 0.0
        p = {"distance": total_km * k / n, "elevation": round(s, 2), "lat": la, "lon": lo}
        g = ground[k]
        if g is not None:
            p["ground"] = round(g, 2)
            p["obstacle"] = round(max(0.0, s - g), 2) if s - g >= OBSTACLE_MIN_M else 0.0
        points.append(p)

    # Towers stand on the ground, not on the trees or roofs around them.
    # Add any roof height to the tower height in the app instead.
    for p in (points[0], points[-1]):
        if "ground" in p:
            p["elevation"] = p["ground"]
            p["obstacle"] = 0.0

    with_obstacles = [p for p in points if p.get("obstacle", 0) > 0]
    tallest = max(with_obstacles, key=lambda p: p["obstacle"], default=None)

    return {
        "points": points,
        "source": {**main.describe(), **({"resolution_m": res_seen[main.id]} if main.id in res_seen else {})},
        "sources_used": dict(counts),
        "spacing_m": round(total_m / n, 2),
        "count": len(pts),
        "distance_km": total_km,
        "fallback_used": main.id != order[0].id or len(counts) > 1,
        "has_ground": any("ground" in p for p in points),
        "obstacles": {
            "share_of_path": round(len(with_obstacles) / len(points), 3),
            "tallest_m": tallest["obstacle"] if tallest else 0.0,
            "tallest_at_km": round(tallest["distance"], 3) if tallest else None,
        },
        "errors": errors,
    }


def point_elevation(lat, lon):
    """Ground height at a point (for placing a tower), plus the surface height."""
    surface, ground, used_by, errors, _ = _fill([(lat, lon)], get_sources())
    if surface[0] is None:
        raise SourceError("All terrain sources failed: " + "; ".join(errors))
    out = {
        "elevation": round(ground[0] if ground[0] is not None else surface[0], 2),
        "surface": round(surface[0], 2),
        "source": used_by[0].describe(),
    }
    if ground[0] is not None:
        out["ground"] = round(ground[0], 2)
    return out
