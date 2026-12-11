"""Map layers and point attributes from the frozen Seoul model and its source data."""

from collections import defaultdict
from functools import lru_cache
import tomllib

import numpy as np
import rasterio
from rasterio.features import shapes
from rasterio.warp import reproject, transform, transform_geom

from .. import data, drainage
from .config import DESIGN_RAIN_MM_H, SURFACE_CLASSES, SURFACE_ORDER
from .dashboard import read_json
from .twin import png, tile_affine

LAND_COLORS = ((137, 132, 126), (92, 84, 81), (191, 157, 111), (208, 186, 117),
               (155, 185, 115), (60, 115, 79), (103, 157, 156), (93, 148, 186), (177, 177, 177))
DRAIN_BINS = (0, 20, 40, 60, 80)
DRAIN_COLORS = ((224, 223, 209), (206, 220, 226), (155, 188, 209), (84, 142, 176), (36, 92, 134))
RASTERS = {"terrain": "ground_dem_2p5m.tif", "roads": "road_mask_2p5m.tif", "land": "surface_class_2p5m.tif"}


class ModelView:
    def __init__(self, dataset):
        base = dataset / "processed/sfincs_v2"
        self.static = base / "seoul_final"
        self.spatial = base / "spatial_model"
        self.files = {key: self.spatial / file for key, file in RASTERS.items()}
        self.files["capacity"] = drainage.raster_path(dataset)
        self.files["waterways"] = self.spatial / "river_mask_2p5m.tif"
        self.dataset = dataset

    def available(self):
        display = self.spatial / "display"
        return {
            **{key: path.is_file() for key, path in self.files.items()},
            "terrain": (display / "terrain_5m.tif").is_file(),
            "buildings": (display / "buildings.mbtiles").is_file(),
            "gauges": (self.dataset / "raw/rainfall/stations_epsg5181.zip").is_file(),
            "pumps": (self.static / "facility_links.json").is_file(),
            "zones": (self.static / "model/sfincs.urb").is_file(),
            "river": (self.static / "river_cells.npz").is_file(),
            "land_key": list(zip(SURFACE_ORDER, LAND_COLORS)), "capacity_key": list(zip(DRAIN_BINS, DRAIN_COLORS)),
        }

    @lru_cache(maxsize=192)
    def raster_tile(self, layer, z, x, y):
        values = np.full((256, 256), -9999, dtype=np.float32)
        with rasterio.open(self.files[layer]) as source:
            reproject(rasterio.band(source, 1), values, dst_transform=tile_affine(z, x, y),
                      dst_crs="EPSG:3857", dst_nodata=-9999)
        rgba = np.zeros((256, 256, 4), dtype=np.uint8)
        if layer == "roads":
            rgba[values > 0] = (65, 62, 57, 215)
        elif layer == "waterways":
            rgba[values > 0] = (120, 159, 180, 155)
        elif layer == "land":
            valid = (values >= 0) & (values < len(LAND_COLORS))
            rgba[valid, :3] = np.asarray(LAND_COLORS)[values[valid].astype(int)]
            rgba[valid, 3] = 180
        else:
            valid = values >= 0
            rgba[valid, :3] = np.asarray(DRAIN_COLORS)[np.digitize(values[valid], DRAIN_BINS) - 1]
            rgba[valid, 3] = 165
        return png(rgba)

    def point(self, lon, lat, layers):
        result = {}
        for key in layers:
            path = self.files[key]
            if not path.is_file():
                continue
            with rasterio.open(path) as source:
                xs, ys = transform("EPSG:4326", source.crs, [lon], [lat])
                value = next(source.sample(zip(xs, ys), masked=True))[0]
            if np.ma.is_masked(value) or not np.isfinite(value):
                continue
            if key == "land" and 0 <= value < len(SURFACE_ORDER):
                name = SURFACE_ORDER[int(value)]
                result[key] = {"class": name, "infiltration_mm_h": SURFACE_CLASSES[name][1]}
            elif key in ("roads", "waterways"):
                result[key] = bool(value)
            elif key != "land":
                result[key] = float(value)
        return result

    @lru_cache(maxsize=1)
    def facilities(self):
        return read_json(self.static / "facility_links.json")

    @lru_cache(maxsize=8)
    def features(self, layer):
        if layer == "gauges":
            points = [(x, y, {"code": code, "name": name}) for code, x, y, name in data.read_gauge_points(self.dataset)]
            features = point_features(points)
        elif layer == "pumps":
            points = [(p["x"], p["y"], {
                "name": p["name"], "id": p["id"], "capacity_m3s": p["q_max_m3s"],
                "capacity_basis": "Registry design value" if p["q_source"] and p["q_source"].startswith("DS10")
                else "District allocation estimate" if p["q_max_m3s"] is not None else None,
                "connected": p["active"], "river": p["river"],
            }) for p in self.facilities()]
            features = point_features(points)
        elif layer == "zones":
            features = self.zones()
        else:
            features = self.river()
        return {"type": "FeatureCollection", "features": features}

    def zones(self):
        directory = self.static / "model"
        sections = tomllib.loads((directory / "sfincs.urb").read_text())["urban_drainage_zone"]
        by_station = defaultdict(list)
        for zone in sections:
            lines = (directory / zone["polygon_file"]).read_text().splitlines()
            count = int(lines[1].split()[0])
            ring = [list(map(float, line.split()[:2])) for line in lines[2:2 + count]]
            if ring[-1] != ring[0]:
                ring.append(ring[0])
            by_station[zone["name"].rsplit("_z", 1)[0]].append([ring])
        features = []
        for pump in self.facilities():
            polygons = by_station[pump["id"]]
            if not polygons:
                continue
            geometry = transform_geom(data.SEOUL_CRS, "EPSG:4326",
                                      {"type": "MultiPolygon", "coordinates": polygons}, precision=6)
            features.append(feature(geometry, {"name": pump["name"], "id": pump["id"],
                                               "area_m2": pump["zone_area_m2"], "design_cap_mm_h": DESIGN_RAIN_MM_H}))
        return features

    def river(self):
        from .run import load_static

        manifest, grid, _ = load_static(self.static)
        with np.load(self.static / manifest["stage_file"], allow_pickle=True) as stage:
            boundary = np.zeros((grid.ny, grid.nx), dtype=np.uint8)
            boundary.flat[stage["flat"][stage["kind"] == "boundary"]] = 1
        # The stage table stores row indices from the north.
        affine = rasterio.Affine(grid.dx, 0, grid.x0, 0, -grid.dx, grid.y0 + grid.ny * grid.dx)
        result = [
            feature(transform_geom(data.SEOUL_CRS, "EPSG:4326", geometry, precision=6), {"kind": "boundary"})
            for geometry, _ in shapes(boundary, mask=boundary > 0, transform=affine)
        ]
        result.extend(point_features([
            (station["x"], station["y"], {"kind": "gauge", "name": station["name"], "river": station["river"],
                                        "code": station["code"]})
            for station in manifest.get("stage", {}).get("stations", []) if station["status"] == "matched"
        ]))
        return result


def feature(geometry, properties):
    return {"type": "Feature", "geometry": geometry, "properties": properties}


def point_features(points):
    if not points:
        return []
    xs, ys, properties = zip(*points)
    lon, lat = transform(data.SEOUL_CRS, "EPSG:4326", xs, ys)
    return [feature({"type": "Point", "coordinates": [x, y]}, props) for x, y, props in zip(lon, lat, properties)]
