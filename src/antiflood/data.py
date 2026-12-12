"""Load the map elevation and rainfall observations."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.merge import merge
from contextlib import ExitStack
from rasterio.warp import reproject, transform_bounds, transform_geom
import shapefile

ROOT = Path(__file__).resolve().parents[2]
SEOUL_CRS = CRS.from_epsg(5181)
KST = timezone(timedelta(hours=9))
INTERVAL = timedelta(minutes=10)
CELL_M = 30.0
DEFAULT_BOUNDS = (126.75, 37.42, 127.20, 37.71)
RAIN_START = datetime(2022, 8, 8, tzinfo=KST)
RAIN_END = datetime(2022, 8, 10, tzinfo=KST)
YEAR_START = datetime(2022, 1, 1, tzinfo=KST)
YEAR_END = datetime(2023, 1, 1, tzinfo=KST)


@dataclass(frozen=True)
class RainInterval:
    start: datetime
    end: datetime
    observed_at: datetime
    gauge_mm: np.ndarray
    substituted: tuple[int, ...] = ()
    quality: tuple[int, ...] = ()


def utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_kst(text):
    """ISO time; a value without an offset is read as KST."""
    value = datetime.fromisoformat(text)
    return value.replace(tzinfo=KST) if value.tzinfo is None else value.astimezone(KST)


def parse_utc(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def dataset_dir():
    return Path(os.getenv("ANTIFLOOD_DATASET", ROOT / "Dataset")).resolve()


def dem_paths(dataset):
    return sorted((dataset / "raw/dem").glob("N37E12[67]_FABDEM_V1-2.tif"))

def read_elevation(dataset, destination, affine, crs):
    """Merge only the requested window, so the longitude seam is interpolated together."""
    paths = dem_paths(dataset)
    if not paths:
        raise ValueError("FABDEM 타일이 없습니다. 데이터 준비 명령을 실행해 주세요.")
    height, width = destination.shape
    bounds = transform_bounds(crs, "EPSG:4326", *rasterio.transform.array_bounds(height, width, affine))
    pad = 2 / 3600
    with ExitStack() as stack:
        sources = [stack.enter_context(rasterio.open(path)) for path in paths]
        # merge resamples by nearest neighbour unless the bounds lie on the source pixel grid, which shifts the DEM.
        grid = sources[0].transform
        left = grid.c + np.floor((bounds[0] - pad - grid.c) / grid.a) * grid.a
        right = grid.c + np.ceil((bounds[2] + pad - grid.c) / grid.a) * grid.a
        top = grid.f + np.floor((bounds[3] + pad - grid.f) / grid.e) * grid.e
        bottom = grid.f + np.ceil((bounds[1] - pad - grid.f) / grid.e) * grid.e
        mosaic, mosaic_affine = merge(sources, bounds=(left, bottom, right, top), nodata=-9999)
        reproject(
            mosaic[0], destination, src_transform=mosaic_affine, src_crs=sources[0].crs,
            src_nodata=-9999, dst_transform=affine, dst_crs=crs,
            dst_nodata=np.nan, resampling=Resampling.bilinear,
        )


def seoul_mask(shape, affine, all_touched=True, crs=SEOUL_CRS):
    from .observed import seoul_administrative_boundary

    geometry = seoul_administrative_boundary()["features"][0]["geometry"]
    projected = transform_geom("EPSG:4326", crs, geometry)
    return rasterize([projected], out_shape=shape, transform=affine, all_touched=all_touched).astype(bool)


def read_gauge_points(dataset):
    """(code, x, y, name) in EPSG:5181 for every gauge with a published location, sorted by code."""
    path = dataset / "raw/rainfall/stations_epsg5181.zip"
    with ZipFile(path) as archive:
        with shapefile.Reader(
            shp=archive.open("seoul_rain.shp"), dbf=archive.open("seoul_rain.dbf"), encoding="cp949",
        ) as shapes:
            gauges = sorted(
                (str(item.record["GAUGE_CODE"]), *item.shape.points[0], item.record["S_NAME"].split(" (")[0])
                for item in shapes.iterShapeRecords()
            )
    if not gauges or len({gauge[0] for gauge in gauges}) != len(gauges):
        raise ValueError("관측소 좌표 파일에 관측소가 없거나 관측소 코드가 중복됩니다.")
    return gauges


def regular_interval_start(observed_at):
    """Start of the ten-minute interval a regular reading (minute ending in 9, zero seconds) closes, else None."""
    if observed_at.minute % 10 != 9 or observed_at.second or observed_at.microsecond:
        return None
    return observed_at - timedelta(minutes=9)


def make_rain_interval(start, amounts, quality):
    """Apply the same prepared input contract to the dashboard and TCP consumer."""
    from .rainfall import ESTIMATED, QUALITY

    if (not set(quality).issubset(QUALITY) or np.any(np.isnan(amounts) != (quality == 0))
            or np.any(np.isinf(amounts) | (amounts < 0))):
        raise ValueError("Invalid research rainfall amounts or quality flags.")
    if np.any(quality == 0):
        return None
    estimated = tuple(index for index, flag in enumerate(quality) if flag in ESTIMATED)
    return RainInterval(start, start + INTERVAL, start + timedelta(minutes=9), amounts, estimated,
                        tuple(map(int, quality)))


def iter_rain_intervals(dataset, gauge_codes, start=RAIN_START, end=RAIN_END, *, identity=None, allow_gaps=False):
    from .rainfall import RainfallArchive

    archive = RainfallArchive(dataset)
    if identity is not None and archive.identity != identity:
        raise ValueError("Research rainfall changed after the scenario was selected.")
    def convert(row):
        interval = make_rain_interval(*row)
        if interval is None and not allow_gaps:
            raise ValueError(f"Unresolved rainfall at {utc(row[0])}.")
        return interval

    yield from map(convert, archive.intervals(start, end, gauge_codes))
