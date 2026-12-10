"""Inventory of the AntiFlood 2.0 inputs (§4): source, local files, SHA-256, datum, status and fallback."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .config import ENGINE, raw_root

DATASETS = [
    {"id": "DS01", "name": "NGII 5 m DEM", "required": True, "folder": "sfincs_v2/dem_5m", "patterns": ["*.img", "*.tif"],
     "source": "https://www.data.go.kr/data/15059920/fileData.do ; https://map.ngii.go.kr/",
     "provider": "국토지리정보원", "license": "공공데이터 (이용허락 제한 없음)",
     "vertical_datum": "Korean orthometric height (Incheon MSL), to be confirmed from file metadata",
     "fallback": "coarse_fallback: FABDEM V1-2 30 m (EGM2008); not 5 m survey data"},
    {"id": "DS02", "name": "GIS building integrated information", "required": True, "folder": "sfincs_v2/buildings",
     "patterns": ["*.zip", "*.shp", "*.gpkg"], "source": "https://www.data.go.kr/data/15083092/fileData.do ; https://www.vworld.kr/",
     "provider": "국토교통부", "license": "공공누리 1유형 (출처표시)",
     "fallback": "no building obstacles and no roof transfer; flagged buildings=unavailable"},
    {"id": "DS03", "name": "Land cover map (detailed)", "required": True, "folder": "sfincs_v2/landcover",
     "patterns": ["*.zip", "*.shp", "*.tif", "*.gpkg"], "source": "https://egis.me.go.kr/req/intro.do",
     "provider": "기후에너지환경부", "license": "환경공간정보서비스 이용 조건",
     "fallback": "uniform n = 0.04, no infiltration, 1 mm micro-storage (class 'unknown'); permanent water not identified"},
    {"id": "DS04", "name": "Seoul 10-minute rainfall (frozen)", "required": True, "folder": "rainfall",
     "patterns": ["rainfall_2022.zip", "oa-22715_2021-2024.zip"], "source": "Seoul OA-1168, OA-22715 (see Dataset/README.md)",
     "provider": "서울특별시", "license": "see Dataset/README.md", "fallback": None},
    {"id": "DS05", "name": "HRFCO 10-minute water level", "required": True, "folder": "sfincs_v2/stage",
     "patterns": ["wl_*.json", "*.xls", "*.xlsx", "*수위*.csv", "observations/*_10min.xlsx"],
     "source": "https://www.hrfco.go.kr/sumun/waterlevelList.do ; https://api.hrfco.go.kr (service key)",
     "provider": "한강홍수통제소", "license": "공공데이터",
     "fallback": "river_disabled_scenario: no stage boundary, river channel treated as empty terrain"},
    {"id": "DS06", "name": "HRFCO water level station information", "required": True, "folder": "sfincs_v2/stage",
     "patterns": ["hrfco_wl_station_info_*.csv"], "source": "https://www.data.go.kr/data/15117648/fileData.do",
     "provider": "한강홍수통제소", "license": "공공데이터 (이용허락 제한 없음)",
     "note": "file holds year 2026 metadata only; 2022 zero-point elevations are not separately available"},
    {"id": "DS07", "name": "River centre lines and legal river zones", "required": True, "folder": "sfincs_v2/river",
     "patterns": ["river_*.zip"], "source": "https://www.data.go.kr/data/15165046/fileData.do ; https://www.data.go.kr/data/15165008/fileData.do",
     "provider": "기후에너지환경부", "license": "공공데이터 (이용허락 제한 없음)",
     "note": "legal river zones are not water-surface polygons"},
    {"id": "DS08", "name": "Water level station cross sections", "required": False, "folder": "sfincs_v2/stage",
     "patterns": ["hrfco_wl_station_sections_*.csv"], "source": "https://www.data.go.kr/data/15167458/fileData.do",
     "provider": "한강홍수통제소", "license": "공공데이터 (이용허락 제한 없음)"},
    {"id": "DS09", "name": "Seoul rain pump stations (locations)", "required": True, "folder": "drainage",
     "patterns": ["RAINPUMP.zip"], "source": "https://data.seoul.go.kr/dataList/OA-21179/S/1/datasetView.do",
     "provider": "서울특별시", "license": "이용허락범위 제한 없음", "crs": "EPSG:5186 (portal declaration, no .prj)"},
    {"id": "DS10", "name": "Seoul drainage pump inventory", "required": True, "folder": "drainage",
     "patterns": ["seoul_drainage_pump_inventory_OA-15794.csv"],
     "source": "https://data.seoul.go.kr/dataList/OA-15794/S/1/datasetView.do", "provider": "서울특별시·서울지방국토관리청",
     "license": "공공누리 4유형", "note": "partial export (96 rows); field units not stated in the CSV"},
    {"id": "DS11", "name": "District pump capacity 2014 (Kim & Lee 2022, Table 2)", "required": False,
     "folder": "../processed", "patterns": ["seoul_pump_capacity_by_district.csv"],
     "source": "https://doi.org/10.9798/KOSHAM.2022.22.5.227", "provider": "한국방재학회논문집", "license": "local reference"},
    {"id": "DS12", "name": "2022-08-08/09 inundation traces", "required": False, "folder": "inundation",
     "patterns": ["inundation_2022.zip"], "source": "see Dataset/README.md", "provider": "서울특별시",
     "license": "see Dataset/README.md", "note": "damage reports; unreported areas are not dry ground truth"},
    {"id": "DS13", "name": "Seoul 1:1,000 digital map", "required": False, "folder": "sfincs_v2/topomap", "patterns": ["*"],
     "source": "https://map.ngii.go.kr/", "provider": "국토지리정보원", "license": "공개 등급만"},
    {"id": "DS15", "name": "ESA WorldCover 2021 v200 (10 m)", "required": False, "folder": "sfincs_v2/worldcover",
     "patterns": ["ESA_WorldCover_10m_2021_v200_*_Map.tif"],
     "source": "https://esa-worldcover.org/ ; https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/",
     "provider": "ESA", "license": "CC BY 4.0",
     "note": "global class map used while DS03 is missing; built-up is a class, not measured imperviousness"},
    {"id": "DS16", "name": "NGII 1:5,000 contours and spot heights", "required": False, "folder": "sfincs_v2/contours",
     "patterns": ["*등고선_*.zip"], "source": "https://www.data.go.kr/ (연속수치지형도)", "provider": "국토지리정보원",
     "license": "공공데이터", "note": "input of the 5 m TIN reconstruction (terrain.py); spot heights in sfincs_v2/spot_heights"},
    {"id": "DS17", "name": "NGII road boundary polygons (N3A_A0010000)", "required": False, "folder": "sfincs_v2/roads",
     "patterns": ["*도로경계_면_*.zip"], "source": "https://www.data.go.kr/ (연속수치지형도)", "provider": "국토지리정보원",
     "license": "공공데이터", "note": "road area only; no road surface elevation, kerbs or underpasses"},
    {"id": "DS18", "name": "NGII real-width river polygons (N3A_E0032111)", "required": False, "folder": "sfincs_v2/river",
     "patterns": ["N3A_E0032111.zip"], "source": "https://www.data.go.kr/ (연속수치지형도)", "provider": "국토지리정보원",
     "license": "공공데이터", "note": "water surface outline, not bed elevation"},
    {"id": "DS14", "name": "Seoul sewer water level", "required": False, "folder": "drainage",
     "patterns": ["하수관로_수위_현황_2022.zip"], "source": "https://data.seoul.go.kr/dataList/OA-2527/F/1/datasetView.do",
     "provider": "서울특별시", "license": "이용허락범위 제한 없음", "note": "comparison only; not pipe flow"},
]


def sha256(path, chunk=1 << 22):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def inventory(dataset, hash_files=True):
    raw = Path(dataset) / "raw"
    items = []
    for spec in DATASETS:
        folder = (raw / spec["folder"]).resolve()
        files = sorted({p for pattern in spec["patterns"] for p in folder.glob(pattern) if p.is_file()}) if folder.exists() else []
        entry = {k: v for k, v in spec.items() if k not in ("patterns",)}
        entry["status"] = "acquired" if files else "missing"
        entry["files"] = [{"path": str(p.relative_to(Path(dataset).resolve())) if p.is_relative_to(Path(dataset).resolve()) else str(p),
                           "bytes": p.stat().st_size, "sha256": sha256(p) if hash_files else None} for p in files]
        items.append(entry)
    return items


def write_manifest(path, dataset, *, quality, extra=None):
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "engine": ENGINE,
        "quality": quality.as_dict(),
        "datasets": inventory(dataset),
        **(extra or {}),
    }
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


if __name__ == "__main__":
    from ..data import dataset_dir

    for item in inventory(dataset_dir(), hash_files=False):
        print(f"{item['id']:5} {item['status']:9} {item['name']}  ({len(item['files'])} files)")
    print("raw folder for new inputs:", raw_root(dataset_dir()))
