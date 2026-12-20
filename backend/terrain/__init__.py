"""Terrain profiles from the best elevation data available for each link."""

from flask import Blueprint, jsonify, request

from .profile import build_profile, point_elevation
from .sources import SourceError

terrain_bp = Blueprint("terrain", __name__)


def _coord(name, lo, hi):
    raw = request.args.get(name)
    if raw is None:
        raise ValueError(f"Missing {name}")
    value = float(raw)
    if not (lo <= value <= hi):
        raise ValueError(f"{name} out of range")
    return value


@terrain_bp.route("/api/profile", methods=["GET"])
def profile_route():
    """Terrain profile between two towers.
    Query: lat1, lon1, lat2, lon2, optional source (e.g. copernicus)."""
    try:
        lat1 = _coord("lat1", -90, 90)
        lon1 = _coord("lon1", -180, 180)
        lat2 = _coord("lat2", -90, 90)
        lon2 = _coord("lon2", -180, 180)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        result = build_profile(lat1, lon1, lat2, lon2, request.args.get("source"))
    except SourceError as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify(result)


@terrain_bp.route("/api/elevation", methods=["GET"])
def elevation_route():
    """Ground height at one point. Query: lat, lon."""
    try:
        lat = _coord("lat", -90, 90)
        lon = _coord("lon", -180, 180)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        return jsonify(point_elevation(lat, lon))
    except SourceError as exc:
        return jsonify({"error": str(exc)}), 502
