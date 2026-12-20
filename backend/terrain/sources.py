"""Terrain data sources for the elevation profile.

Each source knows where it has data (covers) and how to return heights for a
list of (lat, lon) points (sample_layers). The picker in profile.py tries them
in priority order. Points a source has no data for (None) are filled by the
next source, so one link can mix sources where needed.

Priority today:
  swisstopo      Switzerland lidar, 0.5 m surface + ground
  usgs_3dep      USA lidar ground (1 m where flown) + GEM-15 buildings/trees on top
  gem15          Google GEM-15, 15 m surface (DSM) + bare ground (DTM), 2022-2024 imagery
  copernicus     Copernicus GLO-30 surface model (DSM), 30 m, worldwide, fills GEM-15 gaps
  open_elevation Open-Elevation API (mostly SRTM), the old default, last resort

More European national lidar (UK, Netherlands, Norway, Finland) can be added the same way.
"""

import atexit
import json
import math
import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import requests

try:
    import rasterio
    import rasterio.transform
    import rasterio.windows
    from rasterio.errors import RasterioIOError
    from rasterio.warp import transform as warp_transform
except ImportError:  # the app still runs with Open-Elevation only
    rasterio = None
    RasterioIOError = Exception
    warp_transform = None


class SourceError(Exception):
    """Raised when a source cannot be used at all (network down, not installed)."""


def _missing_file(exc):
    """True if the error means the tile simply does not exist."""
    text = str(exc).lower()
    return ("404" in text or "no such file" in text or "does not exist" in text
            or "not recognized as" in text)


def _clean(value, nodata):
    v = float(value)
    if math.isnan(v) or (nodata is not None and not math.isnan(nodata) and v == nodata):
        return None
    return v


class TerrainSource:
    id = "base"
    name = "Base source"
    resolution_m = 30.0
    surface = "DSM"          # DSM includes buildings and trees, DTM is bare ground
    has_ground = False       # True if the source also gives bare ground (DTM)
    max_points = 1500
    attribution = None

    def covers(self, lat, lon):
        return True

    def sample(self, points):
        """points: list of (lat, lon). Returns surface heights, None = no data."""
        raise NotImplementedError

    def sample_layers(self, points):
        """Returns {"surface": [...], "ground": [...] or None}."""
        return {"surface": self.sample(points), "ground": None}

    def describe(self):
        out = {
            "id": self.id,
            "name": self.name,
            "resolution_m": self.resolution_m,
            "surface": self.surface,
            "has_ground": self.has_ground,
        }
        if self.attribution:
            out["attribution"] = self.attribution
        return out


class _CogTileSource(TerrainSource):
    """Shared code for sources stored as one Cloud Optimized GeoTIFF per
    1 x 1 degree cell. Only the small blocks under the link are read."""

    GDAL_ENV = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "1",
        "VSI_CACHE": "TRUE",
        "VSI_CACHE_SIZE": "50000000",
        "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
        "GDAL_HTTP_MULTIPLEX": "YES",
        "GDAL_HTTP_VERSION": "2",
    }

    def __init__(self, max_open=16):
        # Hosts like PythonAnywhere (free plan) only allow web access through
        # a proxy. requests picks it up by itself; GDAL needs to be told.
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") \
            or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
        self.GDAL_ENV = dict(self.GDAL_ENV)
        if proxy and "GDAL_HTTP_PROXY" not in os.environ:
            self.GDAL_ENV["GDAL_HTTP_PROXY"] = proxy.split("://", 1)[-1].rstrip("/")
        self._open = OrderedDict()
        self._missing = set()
        self._max_open = max_open
        self._lock = threading.Lock()
        atexit.register(self.close)

    def close(self):
        """Close open tiles so Python exits cleanly."""
        with self._lock:
            while self._open:
                _, ds = self._open.popitem()
                try:
                    ds.close()
                except Exception:
                    pass

    @staticmethod
    def _gdal_path(path):
        if path.startswith("http://") or path.startswith("https://"):
            return "/vsicurl/" + path
        return path

    def _dataset(self, path):
        """Open (and keep open) a tile. Returns None if the tile does not exist.
        Raises SourceError if the server cannot be reached."""
        with self._lock:
            if path in self._open:
                self._open.move_to_end(path)
                return self._open[path]
            if path in self._missing:
                return None
        try:
            with rasterio.Env(**self.GDAL_ENV):
                ds = rasterio.open(self._gdal_path(path))
        except RasterioIOError as exc:
            if _missing_file(exc):
                with self._lock:
                    self._missing.add(path)
                return None
            raise SourceError(f"{self.id} could not open {path}: {exc}") from exc
        with self._lock:
            self._open[path] = ds
            while len(self._open) > self._max_open:
                _, old = self._open.popitem(last=False)
                old.close()
        return ds

    def _read(self, ds, points):
        """Values at (lat, lon) points from an open dataset, None = no data."""
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        if ds.crs and ds.crs.to_epsg() != 4326:
            xs, ys = warp_transform("EPSG:4326", ds.crs, lons, lats)
        else:
            xs, ys = lons, lats
        try:
            with rasterio.Env(**self.GDAL_ENV):
                return self._read_window(ds, xs, ys)
        except SourceError:
            raise
        except Exception as exc:  # network drop in the middle of a read
            raise SourceError(f"{self.id} read failed: {exc}") from exc

    # Biggest block read in one go (pixels). Bigger links fall back to per point.
    MAX_WINDOW_PIXELS = 16_000_000

    def _read_window(self, ds, xs, ys):
        """Read one rectangle of pixels around all points, then pick values.
        Far fewer web requests than asking for every point separately."""
        rows, cols = rasterio.transform.rowcol(ds.transform, xs, ys)
        rows = [int(r) for r in rows]
        cols = [int(c) for c in cols]
        inside = [0 <= r < ds.height and 0 <= c < ds.width for r, c in zip(rows, cols)]
        if not any(inside):
            return [None] * len(rows)
        r0 = min(r for r, ok in zip(rows, inside) if ok)
        r1 = max(r for r, ok in zip(rows, inside) if ok)
        c0 = min(c for c, ok in zip(cols, inside) if ok)
        c1 = max(c for c, ok in zip(cols, inside) if ok)
        h, w = r1 - r0 + 1, c1 - c0 + 1
        if h * w > self.MAX_WINDOW_PIXELS:
            values = list(ds.sample(list(zip(xs, ys)), indexes=1))
            return [_clean(v[0], ds.nodata) for v in values]
        window = rasterio.windows.Window(c0, r0, w, h)
        block = ds.read(1, window=window)
        out = []
        for r, c, ok in zip(rows, cols, inside):
            out.append(_clean(block[r - r0, c - c0], ds.nodata) if ok else None)
        return out


class GEM15Source(_CogTileSource):
    """Google GEM-15: 15 m surface model (DSM, includes buildings and trees)
    and bare-ground model (DTM), from sub-meter stereo imagery of 2022-2024.
    CC BY 4.0. Each 1 x 1 degree cell is in its own UTM zone.
    No data over water, snow, ice and in Russia, China, Mongolia."""

    id = "gem15"
    name = "Google GEM-15"
    resolution_m = 15.0
    surface = "DSM"
    has_ground = True
    max_points = 1500
    attribution = "GEM-15 elevation data produced by Google (CC BY 4.0)"

    DEFAULT_URL = (
        "https://storage.googleapis.com/climate-and-sustainability/gem-15/"
        "{group}/{cell}/{layer}/zall/mosaic.tif"
    )

    def __init__(self, url_template=None, max_open=16):
        super().__init__(max_open)
        self.url_template = url_template or os.environ.get(
            "TERRAIN_GEM15_URL", self.DEFAULT_URL
        )

    def covers(self, lat, lon):
        return -61 <= lat < 84

    @staticmethod
    def _fmt(v, positive_prefix):
        return f"m{abs(v)}" if v < 0 else f"{positive_prefix}{v}"

    @classmethod
    def cell_ids(cls, lat, lon):
        """(group, cell) for a point, e.g. Islamabad -> ('p30_p70', 'w73s33')."""
        lat_i = math.floor(lat)
        lon_i = math.floor(lon)
        cell = f"w{cls._fmt(lon_i, '')}s{cls._fmt(lat_i, '')}"
        group = (f"{cls._fmt(math.floor(lat_i / 10) * 10, 'p')}_"
                 f"{cls._fmt(math.floor(lon_i / 10) * 10, 'p')}")
        return group, cell

    def _tile_path(self, lat, lon, layer):
        group, cell = self.cell_ids(lat, lon)
        return self.url_template.format(group=group, cell=cell, layer=layer)

    def sample_layers(self, points):
        if rasterio is None:
            raise SourceError("rasterio is not installed")
        by_cell = {}
        for i, (lat, lon) in enumerate(points):
            by_cell.setdefault(self.cell_ids(lat, lon), []).append(i)

        surface = [None] * len(points)
        ground = [None] * len(points)

        def layer(lat, lon, name, sub):
            ds = self._dataset(self._tile_path(lat, lon, name))
            return None if ds is None else self._read(ds, sub)

        for idxs in by_cell.values():
            lat, lon = points[idxs[0]]
            sub = [points[i] for i in idxs]
            # Surface and ground are separate files: fetch both at the same time.
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_s = pool.submit(layer, lat, lon, "dsm", sub)
                f_g = pool.submit(layer, lat, lon, "dtm", sub)
                s_vals, g_vals = f_s.result(), f_g.result()
            if s_vals is None:
                continue  # no GEM-15 cell here (e.g. Russia, China, open sea)
            if g_vals is None:
                g_vals = [None] * len(sub)
            for i, s, g in zip(idxs, s_vals, g_vals):
                surface[i] = s
                ground[i] = g
        return {"surface": surface, "ground": ground}

    def sample(self, points):
        return self.sample_layers(points)["surface"]


class USGS3DEPSource(TerrainSource):
    """USA: USGS 3DEP lidar bare ground (1 m where flown, otherwise 3 to 30 m),
    asked point by point from the national 3DEP elevation service.
    3DEP is bare ground only, so buildings and trees are added on top from
    Google GEM-15 (its surface minus its ground at the same points)."""

    id = "usgs_3dep"
    name = "USGS 3DEP lidar ground + GEM-15 buildings/trees"
    resolution_m = 1.0
    surface = "DSM"
    has_ground = True
    max_points = 2000
    attribution = ("Ground: USGS 3D Elevation Program (public domain). "
                   "Buildings/trees: GEM-15 by Google (CC BY 4.0)")
    URL = os.environ.get(
        "TERRAIN_3DEP_URL",
        "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/getSamples",
    )
    BATCH = 1000

    def __init__(self, clutter_source=None, post=None):
        self.clutter = clutter_source
        self._post = post or requests.post

    def covers(self, lat, lon):
        # Lower 48, Alaska, Hawaii, Puerto Rico (the service says NoData elsewhere)
        return (17.5 <= lat <= 72 and -180 <= lon <= -64) or (51 <= lat <= 72 and 172 <= lon <= 180)

    def _ground(self, points):
        out = [None] * len(points)
        best_res = None
        for start in range(0, len(points), self.BATCH):
            batch = points[start:start + self.BATCH]
            geometry = {"points": [[lo, la] for la, lo in batch], "spatialReference": {"wkid": 4326}}
            data = {
                "geometry": json.dumps(geometry),
                "geometryType": "esriGeometryMultipoint",
                "returnFirstValueOnly": "true",
                "interpolation": "RSP_BilinearInterpolation",
                "f": "json",
            }
            try:
                r = self._post(self.URL, data=data, timeout=30)
                r.raise_for_status()
                body = r.json()
            except Exception as exc:
                raise SourceError(f"3DEP request failed: {exc}") from exc
            if "error" in body:
                raise SourceError(f"3DEP error: {body['error']}")
            for smp in body.get("samples", []):
                k = smp.get("locationId")
                try:
                    v = float(smp.get("value"))
                except (TypeError, ValueError):
                    continue  # "NoData" outside 3DEP coverage
                if k is None or not (0 <= k < len(batch)) or math.isnan(v) or v < -1000:
                    continue
                out[start + k] = v
                res = smp.get("resolution")
                if isinstance(res, (int, float)):
                    best_res = res if best_res is None else min(best_res, res)
        return out, best_res

    def sample_layers(self, points):
        ground, res = self._ground(points)
        surface = list(ground)
        idx = [i for i, g in enumerate(ground) if g is not None]
        if self.clutter is not None and idx:
            try:
                c = self.clutter.sample_layers([points[i] for i in idx])
            except SourceError:
                c = None
            if c is not None:
                for i, cs, cg in zip(idx, c["surface"], c["ground"] or [None] * len(idx)):
                    if cs is not None and cg is not None:
                        surface[i] = ground[i] + max(0.0, cs - cg)
        out = {"surface": surface, "ground": ground}
        if res is not None:
            out["resolution_m"] = float(res)
        return out

    def sample(self, points):
        return self.sample_layers(points)["surface"]


class SwissLidarSource(_CogTileSource):
    """Switzerland: swisstopo lidar at 0.5 m, surface (swissSURFACE3D raster,
    includes buildings and trees) and ground (swissALTI3D). 1 km tiles in
    Swiss LV95 (EPSG:2056), found through swisstopo's public STAC search."""

    id = "swisstopo"
    name = "swisstopo lidar (swissSURFACE3D + swissALTI3D)"
    resolution_m = 0.5
    surface = "DSM"
    has_ground = True
    max_points = 2000
    attribution = "Elevation: Federal Office of Topography swisstopo"
    STAC = os.environ.get("TERRAIN_SWISS_STAC", "https://data.geo.admin.ch/api/stac/v0.9")
    COLLECTIONS = {"dsm": "ch.swisstopo.swisssurface3d-raster", "dtm": "ch.swisstopo.swissalti3d"}

    def __init__(self, find_tiles=None, max_open=48):
        super().__init__(max_open)
        self._find = find_tiles or self._stac_tiles

    def covers(self, lat, lon):
        return 45.8 <= lat <= 47.85 and 5.9 <= lon <= 10.5

    def _stac_tiles(self, layer, bbox):
        """{(east_km, north_km): href} for the newest 0.5 m tile in a lon/lat bbox."""
        url = f"{self.STAC}/collections/{self.COLLECTIONS[layer]}/items"
        params = {"bbox": ",".join(f"{v:.6f}" for v in bbox), "limit": 100}
        found = {}
        for _ in range(20):  # pages
            try:
                r = requests.get(url, params=params, timeout=20)
                r.raise_for_status()
                body = r.json()
            except Exception as exc:
                raise SourceError(f"swisstopo search failed: {exc}") from exc
            for f in body.get("features", []):
                parts = f["id"].split("_")  # e.g. swissalti3d_2019_2683-1247
                year, key = int(parts[1]), tuple(int(x) for x in parts[2].split("-"))
                for a in f.get("assets", {}).values():
                    href = a.get("href", "")
                    if href.endswith(".tif") and "_0.5_" in href:
                        if key not in found or found[key][0] < year:
                            found[key] = (year, href)
            nxt = next((l for l in body.get("links", []) if l.get("rel") == "next"), None)
            if not nxt:
                break
            url, params = nxt["href"], None
        return {k: v[1] for k, v in found.items()}

    def sample_layers(self, points):
        if rasterio is None:
            raise SourceError("rasterio is not installed")
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        es, ns = warp_transform("EPSG:4326", "EPSG:2056", lons, lats)
        keys = [(int(e // 1000), int(n // 1000)) for e, n in zip(es, ns)]
        bbox = (min(lons) - 0.002, min(lats) - 0.002, max(lons) + 0.002, max(lats) + 0.002)
        tiles = {layer: self._find(layer, bbox) for layer in ("dsm", "dtm")}

        by_key = {}
        for i, k in enumerate(keys):
            by_key.setdefault(k, []).append(i)

        def read(layer, key, idxs):
            href = tiles[layer].get(key)
            if not href:
                return None
            ds = self._dataset(href)
            return None if ds is None else self._read(ds, [points[i] for i in idxs])

        surface = [None] * len(points)
        ground = [None] * len(points)
        jobs = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for key, idxs in by_key.items():
                jobs.append((idxs, pool.submit(read, "dsm", key, idxs), pool.submit(read, "dtm", key, idxs)))
            for idxs, f_s, f_g in jobs:
                s_vals, g_vals = f_s.result(), f_g.result()
                if s_vals is None:
                    continue
                g_vals = g_vals or [None] * len(idxs)
                for i, s, g in zip(idxs, s_vals, g_vals):
                    surface[i] = s
                    ground[i] = g
        return {"surface": surface, "ground": ground}

    def sample(self, points):
        return self.sample_layers(points)["surface"]


class CopernicusSource(_CogTileSource):
    """Copernicus GLO-30 DSM read straight from the free Cloud Optimized
    GeoTIFFs on AWS Open Data."""

    id = "copernicus"
    name = "Copernicus GLO-30"
    resolution_m = 30.0
    surface = "DSM"
    max_points = 1500

    DEFAULT_URL = (
        "https://copernicus-dem-30m.s3.amazonaws.com/"
        "{name}/{name}.tif"
    )

    def __init__(self, url_template=None, max_open=16):
        super().__init__(max_open)
        # The template can point at a local folder for tests or a mirror.
        self.url_template = url_template or os.environ.get(
            "TERRAIN_COPERNICUS_URL", self.DEFAULT_URL
        )

    @staticmethod
    def tile_name(lat, lon):
        lat_i = math.floor(lat)
        lon_i = math.floor(lon)
        ns = "N" if lat_i >= 0 else "S"
        ew = "E" if lon_i >= 0 else "W"
        return (
            f"Copernicus_DSM_COG_10_{ns}{abs(lat_i):02d}_00_"
            f"{ew}{abs(lon_i):03d}_00_DEM"
        )

    def sample(self, points):
        if rasterio is None:
            raise SourceError("rasterio is not installed")

        by_tile = {}
        for i, (lat, lon) in enumerate(points):
            by_tile.setdefault(self.tile_name(lat, lon), []).append(i)

        heights = [None] * len(points)
        found_any = False
        for name, idxs in by_tile.items():
            ds = self._dataset(self.url_template.format(name=name))
            if ds is None:
                # No tile means open sea in Copernicus GLO-30.
                for i in idxs:
                    heights[i] = 0.0
                continue
            found_any = True
            for i, v in zip(idxs, self._read(ds, [points[i] for i in idxs])):
                heights[i] = v
        if not found_any:
            # Whole link over sea, or a wrong address. Let the picker decide.
            raise SourceError("No Copernicus tiles found for this link")
        return heights


class OpenElevationSource(TerrainSource):
    """The old default: public Open-Elevation API (mostly SRTM, about 2000)."""

    id = "open_elevation"
    name = "Open-Elevation (SRTM)"
    resolution_m = 90.0
    surface = "DSM"
    max_points = 200
    URL = os.environ.get(
        "TERRAIN_OPEN_ELEVATION_URL", "https://api.open-elevation.com/api/v1/lookup"
    )

    def sample(self, points):
        heights = []
        for start in range(0, len(points), 100):
            batch = points[start:start + 100]
            body = {"locations": [{"latitude": la, "longitude": lo} for la, lo in batch]}
            try:
                r = requests.post(self.URL, json=body, timeout=20)
                r.raise_for_status()
                results = r.json()["results"]
            except Exception as exc:
                raise SourceError(f"Open-Elevation failed: {exc}") from exc
            heights.extend(float(x.get("elevation") or 0.0) for x in results)
        if len(heights) != len(points):
            raise SourceError("Open-Elevation returned the wrong number of points")
        return heights


def default_sources():
    """Sources in priority order, best first. National lidar only answers
    inside its own country; everywhere else GEM-15 is first."""
    gem = GEM15Source()
    return [
        SwissLidarSource(),
        USGS3DEPSource(clutter_source=gem),
        gem,
        CopernicusSource(),
        OpenElevationSource(),
    ]
