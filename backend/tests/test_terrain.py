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


# ---------------- Google GEM-15 (surface + ground, UTM tiles) ----------------

from rasterio.warp import transform as warp_transform  # noqa: E402

from terrain.sources import GEM15Source  # noqa: E402

BUILDING = dict(lat=(33.605, 33.615), lon=(73.244, 73.256), height=20.0)
LAKE_LON = (73.270, 73.290)


def make_gem_tiles(folder):
    """One GEM-15 cell (w73s33, UTM 43N) with a DSM and DTM layer.
    Ground follows height_fn, a 20 m building sits on the link, and a
    'lake' strip has no data so Copernicus must fill it."""
    res = 200.0
    x0, y1 = 300000.0, 3780000.0
    width, height = 600, 700
    xs = x0 + (np.arange(width) + 0.5) * res
    ys = y1 - (np.arange(height) + 0.5) * res
    gx, gy = np.meshgrid(xs, ys)
    lon, lat = warp_transform("EPSG:32643", "EPSG:4326", gx.ravel().tolist(), gy.ravel().tolist())
    lat = np.array(lat).reshape(gx.shape)
    lon = np.array(lon).reshape(gx.shape)
    dtm = height_fn(lat, lon).astype("float32")
    dsm = dtm.copy()
    bld = ((lat >= BUILDING["lat"][0]) & (lat <= BUILDING["lat"][1])
           & (lon >= BUILDING["lon"][0]) & (lon <= BUILDING["lon"][1]))
    dsm[bld] += BUILDING["height"]
    lake = (lon >= LAKE_LON[0]) & (lon <= LAKE_LON[1])
    dsm[lake] = np.nan
    dtm[lake] = np.nan
    group, cell = GEM15Source.cell_ids(33.5, 73.5)
    for layer, grid in (("dsm", dsm), ("dtm", dtm)):
        d = os.path.join(folder, group, cell, layer, "zall")
        os.makedirs(d, exist_ok=True)
        with rasterio.open(
            os.path.join(d, "mosaic.tif"), "w", driver="GTiff", width=width, height=height,
            count=1, dtype="float32", crs="EPSG:32643", nodata=float("nan"),
            transform=from_origin(x0, y1, res, res), tiled=True, blockxsize=256, blockysize=256,
        ) as ds:
            ds.write(grid, 1)
    return os.path.join(folder, "{group}", "{cell}", "{layer}", "zall", "mosaic.tif")


@pytest.fixture()
def gem(tmp_path):
    return make_gem_tiles(str(tmp_path / "gem"))


def test_gem_cell_ids():
    assert GEM15Source.cell_ids(33.7, 73.05) == ("p30_p70", "w73s33")
    assert GEM15Source.cell_ids(-0.5, -90.5) == ("m10_m100", "wm91sm1")
    assert GEM15Source.cell_ids(45.8, 6.9) == ("p40_p0", "w6s45")


def test_gem_profile_shows_buildings(gem, tiles):
    prof.set_sources([GEM15Source(url_template=gem), CopernicusSource(url_template=tiles), FakeSource()])
    out = prof.build_profile(33.610, 73.200, 33.610, 73.265)
    assert out["source"]["id"] == "gem15"
    assert out["has_ground"] is True
    assert abs(out["spacing_m"] - 15) < 1
    # The 20 m building is found and reported.
    assert 18 <= out["obstacles"]["tallest_m"] <= 21
    blocked = [p for p in out["points"] if p.get("obstacle", 0) > 10]
    assert blocked
    for p in blocked:
        assert BUILDING["lon"][0] - 0.003 <= p["lon"] <= BUILDING["lon"][1] + 0.003
    # Away from the building, surface follows the ground.
    for p in out["points"]:
        assert abs(p["ground"] - height_fn(p["lat"], p["lon"])) < 0.6
    # Towers stand on the ground.
    assert out["points"][0]["elevation"] == out["points"][0]["ground"]
    assert out["points"][-1]["elevation"] == out["points"][-1]["ground"]


def test_gem_gap_filled_by_copernicus(gem, tiles):
    prof.set_sources([GEM15Source(url_template=gem), CopernicusSource(url_template=tiles), FakeSource()])
    out = prof.build_profile(33.62, 73.255, 33.62, 73.300)  # crosses the lake strip
    assert set(out["sources_used"]) == {"gem15", "copernicus"}
    assert out["fallback_used"] is True
    lake_pts = [p for p in out["points"] if LAKE_LON[0] + 0.001 < p["lon"] < LAKE_LON[1] - 0.001]
    assert lake_pts
    for p in lake_pts:
        assert "ground" not in p  # filled by Copernicus, which has no bare ground layer
        assert abs(p["elevation"] - height_fn(p["lat"], p["lon"])) < 0.6


def test_gem_missing_cell_uses_copernicus(tmp_path, tiles):
    empty = os.path.join(str(tmp_path), "nogem", "{group}", "{cell}", "{layer}", "zall", "mosaic.tif")
    prof.set_sources([GEM15Source(url_template=empty), CopernicusSource(url_template=tiles)])
    out = prof.build_profile(33.60, 73.20, 33.62, 73.30)
    assert out["source"]["id"] == "copernicus"
    assert out["has_ground"] is False


def test_point_elevation_gives_ground(gem, tiles):
    prof.set_sources([GEM15Source(url_template=gem), CopernicusSource(url_template=tiles)])
    out = prof.point_elevation(33.610, 73.250)  # on the building
    assert out["source"]["id"] == "gem15"
    assert abs(out["elevation"] - height_fn(33.610, 73.250)) < 0.6
    assert out["surface"] - out["ground"] > 15


def test_small_gaps_are_bridged_not_refetched():
    src, other = object(), object()
    surface = [10.0, None, None, 16.0, None, 20.0] + [None] * 7 + [30.0]
    ground = [8.0, None, None, 14.0, None, 18.0] + [None] * 7 + [28.0]
    used = [src, None, None, src, None, src] + [None] * 7 + [src]
    prof._bridge_small_gaps(surface, ground, used, src)
    assert surface[1:3] == pytest.approx([12.0, 14.0])
    assert ground[4] == pytest.approx(16.0)
    # A long gap (7 points) is left for the next data source.
    assert all(v is None for v in surface[6:13])
    assert other is not src


# ---------------- National lidar: USGS 3DEP (USA) and swisstopo ----------------

import json as _json  # noqa: E402

from terrain.sources import SwissLidarSource, USGS3DEPSource  # noqa: E402


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def fake_3dep_post(url, data=None, timeout=None):
    """Answers like the 3DEP getSamples service: ground = height_fn, 1 m,
    'NoData' for points east of -100 (pretend they are outside coverage)."""
    pts = _json.loads(data["geometry"])["points"]
    samples = []
    for k, (lon, lat) in enumerate(pts):
        value = "NoData" if lon > -100 else str(height_fn(lat, lon))
        samples.append({"locationId": k, "value": value, "resolution": 1})
    return FakeResponse({"samples": samples})


def test_3dep_profile_uses_lidar_ground():
    prof.set_sources([USGS3DEPSource(post=fake_3dep_post), FakeSource()])
    out = prof.build_profile(39.7392, -104.9903, 39.7530, -105.0000)  # Denver, about 1.7 km
    assert out["source"]["id"] == "usgs_3dep"
    assert out["source"]["resolution_m"] == 1.0
    assert out["spacing_m"] < 1.5  # every metre or so on a short link
    for p in out["points"]:
        assert abs(p["ground"] - height_fn(p["lat"], p["lon"])) < 0.01  # rounded to cm


def test_3dep_nodata_is_filled_by_next_source():
    prof.set_sources([USGS3DEPSource(post=fake_3dep_post), FakeSource()])
    out = prof.build_profile(40.0, -100.05, 40.0, -99.95)  # half the link has no 3DEP
    assert set(out["sources_used"]) == {"usgs_3dep", "fake"}


def test_3dep_adds_gem_buildings_on_lidar_ground(gem):
    # Call the source directly with Pakistan points so the local GEM tile applies.
    def post(url, data=None, timeout=None):
        pts = _json.loads(data["geometry"])["points"]
        return FakeResponse({"samples": [
            {"locationId": k, "value": str(height_fn(la, lo) + 0.5), "resolution": 1}
            for k, (lo, la) in enumerate(pts)]})

    src = USGS3DEPSource(clutter_source=GEM15Source(url_template=gem), post=post)
    on_building = (33.610, 73.250)
    open_ground = (33.610, 73.220)
    out = src.sample_layers([on_building, open_ground])
    g = out["ground"]
    assert abs(out["surface"][0] - g[0] - BUILDING["height"]) < 1.0  # building added on top
    assert abs(out["surface"][1] - g[1]) < 1.0                        # nothing on open ground
    assert out["resolution_m"] == 1.0


def make_swiss_tiles(folder):
    """Two 1 km swisstopo-like tiles (EPSG:2056, 5 m pixels for speed):
    ground = height_fn, surface = ground + 10 m 'forest' in the east tile."""
    paths = {}
    os.makedirs(folder, exist_ok=True)
    for (ekm, nkm) in ((2683, 1247), (2684, 1247)):
        res, size = 5.0, 200
        x0, y1 = ekm * 1000.0, (nkm + 1) * 1000.0
        xs = x0 + (np.arange(size) + 0.5) * res
        ys = y1 - (np.arange(size) + 0.5) * res
        gx, gy = np.meshgrid(xs, ys)
        lon, lat = warp_transform("EPSG:2056", "EPSG:4326", gx.ravel().tolist(), gy.ravel().tolist())
        ground = height_fn(np.array(lat), np.array(lon)).reshape(gx.shape).astype("float32")
        surface = ground + (10.0 if ekm == 2684 else 0.0)
        for layer, grid in (("dsm", surface), ("dtm", ground)):
            path = os.path.join(folder, f"{layer}_{ekm}-{nkm}.tif")
            with rasterio.open(path, "w", driver="GTiff", width=size, height=size, count=1,
                               dtype="float32", crs="EPSG:2056", nodata=-9999.0,
                               transform=from_origin(x0, y1, res, res)) as ds:
                ds.write(grid, 1)
            paths.setdefault(layer, {})[(ekm, nkm)] = path
    return paths


def test_swiss_lidar_surface_and_ground(tmp_path):
    paths = make_swiss_tiles(str(tmp_path / "swiss"))
    src = SwissLidarSource(find_tiles=lambda layer, bbox: paths[layer])
    # A point in each tile (LV95 2683.5/1247.5 and 2684.5/1247.5) and one outside.
    lon, lat = warp_transform("EPSG:2056", "EPSG:4326",
                              [2683500.0, 2684500.0, 2690500.0], [1247500.0, 1247500.0, 1247500.0])
    pts = list(zip(lat, lon))
    out = src.sample_layers(pts)
    assert abs(out["surface"][0] - out["ground"][0]) < 0.01           # open ground
    assert abs(out["surface"][1] - out["ground"][1] - 10.0) < 0.01    # 10 m forest
    assert abs(out["ground"][0] - height_fn(*pts[0])) < 0.5
    assert out["surface"][2] is None                                  # no tile there


def test_swiss_profile_reports_forest(tmp_path, tiles):
    paths = make_swiss_tiles(str(tmp_path / "swiss"))
    prof.set_sources([SwissLidarSource(find_tiles=lambda layer, bbox: paths[layer]), FakeSource()])
    lon, lat = warp_transform("EPSG:2056", "EPSG:4326", [2683100.0, 2684900.0], [1247500.0, 1247500.0])
    out = prof.build_profile(lat[0], lon[0], lat[1], lon[1])
    assert out["source"]["id"] == "swisstopo"
    assert out["spacing_m"] < 1.0
    assert 9.5 <= out["obstacles"]["tallest_m"] <= 10.5
