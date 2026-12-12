"""Read pump locations, district capacities and the map raster."""

import csv
from functools import lru_cache
from io import BytesIO
from zipfile import ZipFile

import numpy as np
from rasterio.warp import transform
import shapefile
PUMP_CRS = "EPSG:5186"
RASTER_NAME = "processed/seoul_drainage_capacity_30m.tif"
CAPACITY_NAME = "processed/seoul_pump_capacity_by_district.csv"
PUMP_ARCHIVE = "raw/drainage/RAINPUMP.zip"
@lru_cache(maxsize=1)
def district_capacity(dataset):
    path = dataset / CAPACITY_NAME
    with path.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    result = {}
    for row in rows:
        area_ha = float(row["pump_basin_area_ha"])
        capacity = float(row["pump_capacity_m3_min"])
        result[int(row["district_code"])] = {
            "district": row["district"],
            "area_ha": area_ha,
            "capacity_m3_min": capacity,
            # m3/min over ha converted to an equivalent rainfall rate in mm/h.
            "rate_mm_h": capacity * 6 / area_ha,
        }
    return result


@lru_cache(maxsize=1)
def pump_stations(dataset):
    """Return pump points in EPSG:5181 with the district coded in the ETC prefix."""
    from .data import SEOUL_CRS

    path = dataset / PUMP_ARCHIVE
    if not path.is_file():
        raise ValueError("빗물펌프장 위치 자료가 없습니다. Dataset/raw/drainage/RAINPUMP.zip을 확인해 주세요.")
    with ZipFile(path) as archive:
        with shapefile.Reader(
            shp=BytesIO(archive.read("RAINPUMP.shp")), shx=BytesIO(archive.read("RAINPUMP.shx")),
            dbf=BytesIO(archive.read("RAINPUMP.dbf")), encoding="cp949",
        ) as source:
            records = [
                (item.record["PUMP_NM"].strip(), str(item.record["ETC"]).strip(), *item.shape.points[0])
                for item in source.iterShapeRecords()
            ]
    capacity = district_capacity(dataset)
    xs, ys = transform(PUMP_CRS, SEOUL_CRS, [r[2] for r in records], [r[3] for r in records])
    lons, lats = transform(PUMP_CRS, "EPSG:4326", [r[2] for r in records], [r[3] for r in records])
    counts = {}
    for _, code, *_ in records:
        if code.isdigit():
            counts[int(code) // 100] = counts.get(int(code) // 100, 0) + 1
    stations = []
    for (name, code, *_), x, y, lon, lat in zip(records, xs, ys, lons, lats):
        district = int(code) // 100 if code.isdigit() else None
        info = capacity.get(district)
        # Split the district's pump-drained area equally between its listed stations.
        radius = float(np.sqrt(info["area_ha"] * 10_000 / (counts[district] * np.pi))) if info else None
        stations.append({
            "name": name, "district": info["district"] if info else None, "x": x, "y": y,
            "lon": lon, "lat": lat, "radius_m": radius, "stations_in_district": counts.get(district),
            "rate_mm_h": info["rate_mm_h"] if info else None,
            "capacity_m3_min": info["capacity_m3_min"] if info else None,
            "area_ha": info["area_ha"] if info else None,
        })
    return tuple(stations)


def raster_path(dataset):
    return dataset / RASTER_NAME
