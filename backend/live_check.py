"""Live check of the terrain module against the real data servers.

Run from the backend folder:  python live_check.py
Needs internet. Prints which source was used for a few test links and the
tallest buildings or trees found on each.
"""

import os
import time

os.environ.setdefault("DATABASE_URL", "sqlite://")

from terrain.profile import build_profile  # noqa: E402

LINKS = [
    # name, lat1, lon1, lat2, lon2, expected main source
    ("Islamabad, Blue Area to F-7 (city)", 33.7100, 73.0600, 33.7215, 73.0480, "gem15"),
    ("Islamabad, Margalla Hills", 33.70, 73.02, 33.75, 73.10, "gem15"),
    ("Denver downtown, USA (USGS 3DEP lidar ground)", 39.7392, -104.9903, 39.7530, -105.0000, "usgs_3dep"),
    ("London, City to Canary Wharf, UK", 51.5130, -0.0890, 51.5050, -0.0200, "gem15"),
    ("Zurich centre, Switzerland (swisstopo lidar)", 47.3700, 8.5400, 47.3780, 8.5250, "swisstopo"),
    ("Zurich long link, Switzerland (swisstopo lidar)", 47.37, 8.54, 47.40, 8.40, "swisstopo"),
    ("Beijing, China (no GEM-15, should use Copernicus)", 39.90, 116.38, 39.95, 116.45, "copernicus"),
]

print("==== Live terrain check ====")
ok = 0
for name, la1, lo1, la2, lo2, expected in LINKS:
    t0 = time.time()
    try:
        out = build_profile(la1, lo1, la2, lo2)
    except Exception as exc:
        print(f"{name}: FAILED ({exc})")
        continue
    secs = time.time() - t0
    els = [p["elevation"] for p in out["points"]]
    obs = out["obstacles"]
    tallest = (f"tallest buildings/trees {obs['tallest_m']:.0f} m at {obs['tallest_at_km']:.2f} km, "
               f"{obs['share_of_path'] * 100:.0f}% of path covered"
               if out["has_ground"] else "no ground layer")
    print(
        f"{name}:\n   source={out['source']['name']} ({out['source']['resolution_m']} m) | used={out['sources_used']} | "
        f"{out['count']} points every {out['spacing_m']} m | {out['distance_km']:.2f} km | "
        f"surface {min(els):.0f} to {max(els):.0f} m | {tallest} | {secs:.1f} s"
    )
    if out["has_ground"]:
        a, b = out["points"][0], out["points"][-1]
        print(f"   tower bases on ground: A {a['elevation']:.1f} m, B {b['elevation']:.1f} m")
    if out["errors"]:
        print("   notes:", "; ".join(out["errors"])[:300])
    if out["source"]["id"] == expected:
        ok += 1
    else:
        print(f"   NOTE: expected {expected}")

# Same thing through the real Flask endpoint
import app as app_module  # noqa: E402

client = app_module.app.test_client()
r = client.get("/api/profile?lat1=33.7100&lon1=73.0600&lat2=33.7215&lon2=73.0480")
body = r.get_json()
print(f"API /api/profile: HTTP {r.status_code}, source={body.get('source', {}).get('name')}, "
      f"points={body.get('count')}, has_ground={body.get('has_ground')}")
r = client.get("/api/elevation?lat=33.7380&lon=73.0750")
print(f"API /api/elevation (Margalla Hills): HTTP {r.status_code}, {r.get_json()}")

print(f"RESULT: {ok} of {len(LINKS)} links used the expected source")
