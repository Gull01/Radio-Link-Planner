"""Tests for the terrain profile module, using small local GeoTIFF tiles that
mimic Copernicus GLO-30 naming, so no network is needed.

Run from the backend folder:  python -m pytest -q
"""

import math
import os
import sys

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from terrain import profile as prof  # noqa: E402
from terrain.sources import (  # noqa: E402
    CopernicusSource,
    SourceError,
    TerrainSource,
)

PX = 360  # pixels per degree in the test tiles (about 300 m)


def height_fn(lat, lon):
    """A smooth, known surface: easy to check samples against."""
    return 100.0 * lat + 10.0 * lon


def make_tile(folder, lat0, lon0):
    name = CopernicusSource.tile_name(lat0 + 0.5, lon0 + 0.5)
    os.makedirs(os.path.join(folder, name), exist_ok=True)
    path = os.path.join(folder, name, name + ".tif")
    # Pixel centres, north at the top like the real tiles.
    rows = lat0 + 1 - (np.arange(PX) + 0.5) / PX
    cols = lon0 + (np.arange(PX) + 0.5) / PX
    grid = height_fn(rows[:, None], cols[None, :]).astype("float32")
    with rasterio.open(
        path, "w", driver="GTiff", width=PX, height=PX, count=1,
        dtype="float32", crs="EPSG:4326", nodata=-32767.0,
        transform=from_origin(lon0, lat0 + 1, 1.0 / PX, 1.0 / PX),
        tiled=True, blockxsize=256, blockysize=256,
    ) as ds:
        ds.write(grid, 1)
    return path


@pytest.fixture()
def tiles(tmp_path):
    folder = str(tmp_path)
    make_tile(folder, 33, 73)
    make_tile(folder, 33, 74)
    template = os.path.join(folder, "{name}", "{name}.tif")
    return template


class FakeSource(TerrainSource):
    id = "fake"
    name = "Fake flat source"
    resolution_m = 90.0
    max_points = 50

    def sample(self, points):
        return [7.0] * len(points)


def test_tile_names():
    assert CopernicusSource.tile_name(33.6, 73.1) == "Copernicus_DSM_COG_10_N33_00_E073_00_DEM"
    assert CopernicusSource.tile_name(-0.2, -0.3) == "Copernicus_DSM_COG_10_S01_00_W001_00_DEM"
    assert CopernicusSource.tile_name(51.5, -122.4) == "Copernicus_DSM_COG_10_N51_00_W123_00_DEM"


def test_profile_reads_copernicus_across_tiles(tiles):
    prof.set_sources([CopernicusSource(url_template=tiles), FakeSource()])
    # About 19 km link that crosses from the E073 tile into the E074 tile.
    out = prof.build_profile(33.60, 73.90, 33.62, 74.10)
    assert out["source"]["id"] == "copernicus"
    assert out["fallback_used"] is False
    # Sampling follows the 30 m data spacing, not the old fixed 20 points.
    assert out["count"] > 500
    assert abs(out["spacing_m"] - 30) < 1
    assert out["points"][0]["distance"] == 0
    assert abs(out["points"][-1]["distance"] - out["distance_km"]) < 1e-9
    for p in out["points"]:
        assert abs(p["elevation"] - height_fn(p["lat"], p["lon"])) < 0.5


def test_long_links_are_capped(tiles):
    prof.set_sources([CopernicusSource(url_template=tiles)])
    out = prof.build_profile(33.05, 73.05, 33.95, 74.95)  # about 200 km
    assert out["count"] == CopernicusSource.max_points + 1


def test_sea_tile_gives_zero(tiles):
    prof.set_sources([CopernicusSource(url_template=tiles)])
    # From land (E074 tile) east into E075, which has no tile (sea).
    out = prof.build_profile(33.5, 74.9, 33.5, 75.1)
    assert out["points"][0]["elevation"] > 0
    assert out["points"][-1]["elevation"] == 0


def test_falls_back_when_copernicus_unreachable(tmp_path):
    missing = os.path.join(str(tmp_path), "nothing", "{name}.tif")
    prof.set_sources([CopernicusSource(url_template=missing), FakeSource()])
    out = prof.build_profile(33.6, 73.0, 33.7, 73.1)
    assert out["source"]["id"] == "fake"
    assert out["fallback_used"] is True
    assert out["errors"] and out["errors"][0].startswith("copernicus")


def test_all_sources_fail(tmp_path):
    missing = os.path.join(str(tmp_path), "nothing", "{name}.tif")
    prof.set_sources([CopernicusSource(url_template=missing)])
    with pytest.raises(SourceError):
        prof.build_profile(33.6, 73.0, 33.7, 73.1)


def test_great_circle_endpoints():
    pts = prof.great_circle_points(40.0, -74.0, 51.5, -0.1, 10)
    assert pts[0] == pytest.approx((40.0, -74.0), abs=1e-9)
    assert pts[-1] == pytest.approx((51.5, -0.1), abs=1e-9)
    assert len(pts) == 11


def test_api_endpoints(tiles, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    import app as app_module  # noqa: E402

    prof.set_sources([CopernicusSource(url_template=tiles), FakeSource()])
    client = app_module.app.test_client()

    r = client.get("/api/profile?lat1=33.6&lon1=73.2&lat2=33.65&lon2=73.3")
    assert r.status_code == 200
    body = r.get_json()
    assert body["source"]["name"] == "Copernicus GLO-30"
    assert len(body["points"]) == body["count"]

    r = client.get("/api/elevation?lat=33.5&lon=73.5")
    assert r.status_code == 200
    assert abs(r.get_json()["elevation"] - height_fn(33.5, 73.5)) < 0.5

    r = client.get("/api/profile?lat1=33.6&lon1=73.2&lat2=95&lon2=73.3")
    assert r.status_code == 400
