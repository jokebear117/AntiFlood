"""Seoul districts (자치구) and administrative dongs (행정동) mapped onto each run's 30 m grid.

The boundaries come from SGIS administrative-dong polygons (2022-07-01 edition, via vuski/admdongkor).
Every cell whose center lies in both the 2025 city and a 2022 dong gets that dong's index.
"""

from functools import lru_cache
import json

import numpy as np
from rasterio import Affine
from rasterio.features import rasterize
from rasterio.warp import transform_geom

from .data import ROOT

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


@lru_cache(maxsize=1)
def collection():
    if not PROCESSED_PATH.is_file():
        raise FileNotFoundError("행정구역 경계 파일이 없습니다. Dataset/processed에서 행정동 경계 파일을 확인해 주세요.")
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
