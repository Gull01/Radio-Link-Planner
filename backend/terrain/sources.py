"""Terrain data sources for the elevation profile.

Each source knows where it has data (covers) and how to return heights for a
list of (lat, lon) points (sample). The picker in profile.py tries them in
priority order and falls back to the next one if a source fails.

Sources today:
  copernicus     Copernicus GLO-30 surface model (DSM), 30 m, worldwide
  open_elevation Open-Elevation API (mostly SRTM), the old default, last resort

Planned next: USGS 3DEP lidar for the USA and national lidar for Europe.
"""

import atexit
import math
import os
import threading
from collections import OrderedDict

import requests

try:
    import rasterio
    from rasterio.errors import RasterioIOError
except ImportError:  # the app still runs with Open-Elevation only
    rasterio = None
    RasterioIOError = Exception


class SourceError(Exception):
    """Raised when a source cannot return heights for the requested points."""


class TerrainSource:
    id = "base"
    name = "Base source"
    resolution_m = 30.0
    surface = "DSM"          # DSM includes buildings and trees, DTM is bare ground
    max_points = 1500

    def covers(self, lat, lon):
        return True

    def sample(self, points):
        """points: list of (lat, lon). Returns list of heights in metres."""
        raise NotImplementedError

    def describe(self):
        return {
            "id": self.id,
            "name": self.name,
            "resolution_m": self.resolution_m,
            "surface": self.surface,
        }


class CopernicusSource(TerrainSource):
    """Copernicus GLO-30 DSM read straight from the free Cloud Optimized
    GeoTIFFs on AWS Open Data. Only the small blocks under the link are read,
    never whole tiles."""

    id = "copernicus"
    name = "Copernicus GLO-30"
    resolution_m = 30.0
    surface = "DSM"
    max_points = 1500

    DEFAULT_URL = (
        "https://copernicus-dem-30m.s3.amazonaws.com/"
        "{name}/{name}.tif"
    )

    GDAL_ENV = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "1",
        "VSI_CACHE": "TRUE",
        "VSI_CACHE_SIZE": "50000000",
    }

    def __init__(self, url_template=None, max_open=16):
        # The template can point at a local folder for tests or a mirror.
        self.url_template = url_template or os.environ.get(
            "TERRAIN_COPERNICUS_URL", self.DEFAULT_URL
        )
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
    def tile_name(lat, lon):
        lat_i = math.floor(lat)
        lon_i = math.floor(lon)
        ns = "N" if lat_i >= 0 else "S"
        ew = "E" if lon_i >= 0 else "W"
        return (
            f"Copernicus_DSM_COG_10_{ns}{abs(lat_i):02d}_00_"
            f"{ew}{abs(lon_i):03d}_00_DEM"
        )

    def _path(self, name):
        path = self.url_template.format(name=name)
        if path.startswith("http://") or path.startswith("https://"):
            return "/vsicurl/" + path
        return path

    def _dataset(self, name):
        with self._lock:
            if name in self._open:
                self._open.move_to_end(name)
                return self._open[name]
            if name in self._missing:
                return None
        try:
            with rasterio.Env(**self.GDAL_ENV):
                ds = rasterio.open(self._path(name))
        except RasterioIOError:
            # No tile means open sea in Copernicus GLO-30.
            with self._lock:
                self._missing.add(name)
            return None
        with self._lock:
            self._open[name] = ds
            while len(self._open) > self._max_open:
                _, old = self._open.popitem(last=False)
                old.close()
        return ds

    def sample(self, points):
        if rasterio is None:
            raise SourceError("rasterio is not installed")

        by_tile = {}
        for i, (lat, lon) in enumerate(points):
            by_tile.setdefault(self.tile_name(lat, lon), []).append(i)

        heights = [0.0] * len(points)
        found_any = False
        for name, idxs in by_tile.items():
            ds = self._dataset(name)
            if ds is None:
                continue  # sea, height stays 0
            found_any = True
            coords = [(points[i][1], points[i][0]) for i in idxs]  # (x=lon, y=lat)
            nodata = ds.nodata
            try:
                with rasterio.Env(**self.GDAL_ENV):
                    values = list(ds.sample(coords, indexes=1))
            except Exception as exc:  # network drop in the middle of a read
                raise SourceError(f"Copernicus read failed: {exc}") from exc
            for i, v in zip(idxs, values):
                h = float(v[0])
                if nodata is not None and h == nodata:
                    h = 0.0
                heights[i] = h

        if not found_any:
            # Either the whole link is over sea or the server could not be
            # reached. Let the picker try the next source to be safe.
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
    """Sources in priority order. Higher resolution sources go first once
    they are added (3DEP for the USA, national lidar for Europe)."""
    return [CopernicusSource(), OpenElevationSource()]
