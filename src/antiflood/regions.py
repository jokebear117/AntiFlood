"""Seoul districts (자치구) and administrative dongs (행정동) mapped onto each run's 30 m grid.

The boundaries come from SGIS administrative-dong polygons (2022-07-01 edition, via vuski/admdongkor).
`python -m antiflood.regions` builds the processed GeoJSON once; the server only reads it. Every cell
whose center lies in both the 2025 city and a 2022 dong gets that dong's index.
"""

from functools import lru_cache
import json
from pathlib import Path

import numpy as np
from rasterio import Affine
from rasterio.features import rasterize
from rasterio.warp import transform_geom

from .data import CELL_M, ROOT, SEOUL_CRS

VERSION = "20220701"
RAW_PATH = Path("raw/admin/HangJeongDong_ver20220701.geojson")
RAW_SHA256 = "f1b3c582a72ef2d7fe3924a44ecab18dd316598568d366a870701ec8e1cef3ba"
RAW_URL = ("https://raw.githubusercontent.com/vuski/admdongkor/7360288277dfd12d74e54b959c59bdd66f852e3a/"
           "ver20220701/HangJeongDong_ver20220701.geojson")
PROCESSED_PATH = ROOT / "Dataset/processed/seoul_admin_regions_20220701.geojson"
SOURCE = {
    "name": "통계청 SGIS 행정동 경계 (2022-07-01 판본, vuski/admdongkor 가공)",
    "reference_date": "2022-07-01",
    "license": "SGIS 공공누리 제1유형(출처표시), 가공물 CC BY 4.0",
    "url": "https://github.com/vuski/admdongkor/tree/master/ver20220701",
    "attribution": "통계청 SGIS 행정동 경계(공공누리 제1유형), 가공 vuski/admdongkor (CC BY 4.0)",
    "code_system": "행정동 10자리 행정기관코드(adm_cd2), 자치구 5자리 시군구 코드",
}
LEVELS = ("district", "dong")
OUTSIDE = -1


def build(dataset):
    """Dissolve the 2022 dongs into districts and write the processed file. Needs shapely."""
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    source = json.loads((dataset / RAW_PATH).read_text(encoding="utf-8"))
    dongs = []
    for feature in source["features"]:
        props = feature["properties"]
        if props.get("sido") != "11":
            continue
        dongs.append((props, shape(feature["geometry"])))
    dongs.sort(key=lambda item: item[0]["adm_cd2"])
    features = []

    def area(geometry):
        return shape(transform_geom("EPSG:4326", SEOUL_CRS, mapping(geometry))).area

    def rounded(geometry):
        return json.loads(json.dumps(mapping(geometry)), parse_float=lambda v: round(float(v), 6))

    by_district = {}
    for props, geometry in dongs:
        by_district.setdefault(props["sgg"], (props["sggnm"], []))[1].append(geometry)
    for code, (name, parts) in sorted(by_district.items()):
        merged = unary_union(parts)
        features.append({"type": "Feature", "geometry": rounded(merged), "properties": {
            "level": "district", "code": code, "name": name, "district_code": code, "district_name": name,
            "area_m2": round(area(merged)), "center": [round(v, 5) for v in merged.representative_point().coords[0]]}})
    for props, geometry in dongs:
        name = props["adm_nm"].split()[-1]
        features.append({"type": "Feature", "geometry": rounded(geometry), "properties": {
            "level": "dong", "code": props["adm_cd2"], "stat_code": props["adm_cd8"], "name": name,
            "district_code": props["sgg"], "district_name": props["sggnm"], "area_m2": round(area(geometry)),
            "center": [round(v, 5) for v in geometry.representative_point().coords[0]]}})
    collection = {"type": "FeatureCollection", "source": SOURCE, "version": VERSION, "crs": "EPSG:4326",
                  "counts": {"district": len(by_district), "dong": len(dongs)}, "features": features}
    PROCESSED_PATH.write_text(json.dumps(collection, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return collection["counts"]


@lru_cache(maxsize=1)
def collection():
    if not PROCESSED_PATH.is_file():
        raise FileNotFoundError("행정구역 경계 파일이 없습니다. python -m antiflood.regions로 만들어 주세요.")
    return json.loads(PROCESSED_PATH.read_text(encoding="utf-8"))


class Catalog:
    """District and dong lists in a fixed order; the index of a region is its id in the grid arrays."""

    def __init__(self, data):
        self.source = data["source"]
        self.version = data["version"]
        self.features = {level: [f for f in data["features"] if f["properties"]["level"] == level] for level in LEVELS}
        self.items = {level: [f["properties"] for f in self.features[level]] for level in LEVELS}
        self.index = {level: {item["code"]: i for i, item in enumerate(self.items[level])} for level in LEVELS}
        district_index = self.index["district"]
        self.dong_parent = np.array([district_index[item["district_code"]] for item in self.items["dong"]], dtype=np.int16)

    def summary(self):
        return {"version": self.version, "source": self.source,
                "districts": [self.public(item) for item in self.items["district"]],
                "dongs": [self.public(item) for item in self.items["dong"]]}

    @staticmethod
    def public(item):
        return {key: item[key] for key in ("level", "code", "name", "district_code", "district_name", "area_m2", "center")}

    def get(self, level, code):
        if level not in LEVELS:
            raise KeyError("행정구역 수준은 district 또는 dong입니다.")
        i = self.index[level].get(str(code))
        if i is None:
            raise KeyError("해당 행정구역 코드가 없습니다.")
        return i, self.items[level][i]

    def find(self, name, level=None, district=None):
        """Match a Korean name; ambiguous dong names must name their district."""
        text = str(name or "").replace(" ", "")
        if not text:
            raise KeyError("행정구역 이름이 비었습니다.")
        if text.startswith("서울특별시"):
            text = text[5:]
        levels = [level] if level else list(LEVELS)
        matches = []
        for current in levels:
            for item in self.items[current]:
                full = item["district_name"] + item["name"] if current == "dong" else item["name"]
                if text in (item["code"], item["name"], full) or (current == "district" and text + "구" == item["name"]):
                    if district and current == "dong" and str(district).replace(" ", "") not in (
                            item["district_name"], item["district_code"]):
                        continue
                    matches.append((current, item))
        if not matches:
            raise KeyError(f"'{name}'에 해당하는 서울시 자치구나 행정동이 없습니다.")
        if len(matches) > 1:
            options = ", ".join(f"{item['district_name']} {item['name']}" for _, item in matches[:6])
            raise KeyError(f"'{name}'이(가) 여러 곳입니다: {options}. 자치구를 함께 지정해 주세요.")
        return matches[0]

    def geometry(self, level, code):
        i, _ = self.get(level, code)
        return self.features[level][i]["geometry"]


@lru_cache(maxsize=1)
def catalog():
    return Catalog(collection())


@lru_cache(maxsize=4)
def dong_index(grid_transform, shape, crs):
    """Unclipped 2022 dong index per cell center, reused on the same grid."""
    items = catalog().features["dong"]
    shapes = ((transform_geom("EPSG:4326", crs, f["geometry"]), i) for i, f in enumerate(items))
    index = rasterize(shapes, out_shape=shape, transform=Affine(*grid_transform), fill=OUTSIDE,
                      all_touched=False, dtype="int16")
    index.setflags(write=False)
    return index


@lru_cache(maxsize=4)
def city_index(grid_transform, shape, crs):
    """2025 Seoul municipal boundary, evaluated at each cell center."""
    from .data import seoul_mask

    inside = seoul_mask(shape, Affine(*grid_transform), all_touched=False, crs=crs)
    inside.setflags(write=False)
    return inside


def seoul_cells(valid, affine, crs):
    return valid & city_index(tuple(affine)[:6], valid.shape, str(crs))


def run_index(run, level):
    """Region id per cell for one run, using that run's own grid and valid mask."""
    meta = run.info["map"]
    dong = dong_index(tuple(meta["grid_transform"]), tuple(run.valid.shape), run.crs)
    if level == "dong":
        ids = dong.copy()
    elif level == "district":
        ids = np.where(dong >= 0, catalog().dong_parent[np.maximum(dong, 0)], OUTSIDE).astype(np.int16)
    else:
        raise KeyError("행정구역 수준은 district 또는 dong입니다.")
    ids[~seoul_cells(run.valid, run.affine, run.crs)] = OUTSIDE
    return ids


def region_mask(run, level, code):
    i, _ = catalog().get(level, code)
    return run_index(run, level) == i


class Grouping:
    """Cell-to-region ids for one run and level, plus the per-region cell counts used by every statistic."""

    def __init__(self, run, level):
        self.level = level
        self.items = catalog().items[level]
        self.size = len(self.items)
        ids = run_index(run, level)
        self.inside = ids >= 0
        self.ids = ids[self.inside].astype(np.intp)
        self.cells = np.bincount(self.ids, minlength=self.size)
        self.gauge_counts = None
        try:
            gauges = run.gauge_map()[self.inside]
            count = len(run.info["gauges"])
            self.gauge_counts = np.bincount(self.ids * count + gauges, minlength=self.size * count).reshape(self.size, count)
        except (FileNotFoundError, OSError, KeyError):
            pass

    def ratio(self, values):
        return np.divide(values, self.cells, out=np.full(self.size, np.nan), where=self.cells > 0)

    def depth(self, depth, threshold):
        values = np.asarray(depth)[self.inside]
        peak = np.full(self.size, -np.inf)
        np.maximum.at(peak, self.ids, values)
        peak[self.cells == 0] = np.nan
        flooded = np.bincount(self.ids, weights=values >= threshold, minlength=self.size)
        return {"max_depth_m": peak, "mean_depth_m": self.ratio(np.bincount(self.ids, weights=values, minlength=self.size)),
                "flooded_area_m2": flooded * CELL_M ** 2, "flooded_share": self.ratio(flooded)}

    def rain(self, gauge_values):
        if self.gauge_counts is None:
            return np.full(self.size, np.nan)
        return self.ratio(self.gauge_counts @ np.asarray(gauge_values, dtype=np.float64))

    def mean(self, values):
        return self.ratio(np.bincount(self.ids, weights=np.asarray(values)[self.inside], minlength=self.size))


def value(number, digits=4):
    if number is None or not np.isfinite(number):
        return None
    return float(f"{float(number):.{digits}g}") if number else 0.0


def main():
    from .data import dataset_dir

    print(build(dataset_dir()))


if __name__ == "__main__":
    main()
