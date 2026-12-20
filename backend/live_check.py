"""Live check of the terrain module against the real Copernicus servers.

Run from the backend folder:  python live_check.py
Needs internet. Prints which source was used for a few test links.
"""

import os
import time

os.environ.setdefault("DATABASE_URL", "sqlite://")

from terrain.profile import build_profile  # noqa: E402

LINKS = [
    ("Islamabad, Margalla Hills", 33.70, 73.02, 33.75, 73.10),
    ("Denver, Colorado, USA", 39.74, -104.99, 39.70, -105.20),
    ("Kent, UK", 51.28, 1.08, 51.32, 0.95),
    ("Zurich, Switzerland", 47.37, 8.54, 47.40, 8.40),
]

print("==== Live terrain check ====")
ok = 0
for name, la1, lo1, la2, lo2 in LINKS:
    t0 = time.time()
    try:
        out = build_profile(la1, lo1, la2, lo2)
    except Exception as exc:
        print(f"{name}: FAILED ({exc})")
        continue
    secs = time.time() - t0
    els = [p["elevation"] for p in out["points"]]
    print(
        f"{name}: source={out['source']['name']} | points={out['count']} | "
        f"every {out['spacing_m']} m | {out['distance_km']:.2f} km | "
        f"ground {min(els):.0f} to {max(els):.0f} m | "
        f"fallback={out['fallback_used']} | {secs:.1f} s"
    )
    if out["errors"]:
        print("   notes:", "; ".join(out["errors"]))
    if out["source"]["id"] == "copernicus":
        ok += 1

# Same thing through the real Flask endpoint
import app as app_module  # noqa: E402

client = app_module.app.test_client()
r = client.get("/api/profile?lat1=33.70&lon1=73.02&lat2=33.75&lon2=73.10")
body = r.get_json()
print(f"API /api/profile: HTTP {r.status_code}, source={body.get('source', {}).get('name')}, points={body.get('count')}")
r = client.get("/api/elevation?lat=33.7380&lon=73.0750")
print(f"API /api/elevation (Margalla Hills): HTTP {r.status_code}, {r.get_json()}")

print(f"RESULT: {ok} of {len(LINKS)} links used Copernicus GLO-30")
