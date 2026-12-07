"""Read the published 2022 records in Seoul's OA-22715 station archive."""

import csv
from datetime import datetime, timedelta, timezone
from io import TextIOWrapper
from math import isfinite
from zipfile import ZipFile

PAST_RAIN_ARCHIVE = "raw/rainfall/oa-22715_2021-2024.zip"
PAST_RAIN_SHA256 = "90e8613712daad84dacbc91716586915dfad4e63e63143ee92dc031f75bb8f41"
KST = timezone(timedelta(hours=9))
HEADER = ("강우량계명", "시간", "10분우량")

# OA-22715 supplies names but no codes. Each name maps to exactly one code in
# the 2022 OA-1168 records. Cross-checks and overlap counts are in candidates/seoul.md.
STATION_CODES = {
    "강남구청": "101",
    "세곡동": "102",
    "개포2동": "103",
    "강동구청": "201",
    "고덕2동": "202",
    "도봉구청": "301",
    "노원구청": "401",
    "상계1동": "402",
    "강북구청": "501",
    "성북구청": "601",
    "상월곡동": "602",
    "중랑구청": "701",
    "면목P": "702",
    "동대문구청": "801",
    "휘경P": "802",
    "성동구청": "901",
    "뚝섬P": "902",
    "종로구청": "1001",
    "부암동": "1002",
    "중구청": "1101",
    "서소문": "1104",
    "광진구청": "1201",
    "은평구청": "1301",
    "증산P": "1302",
    "갈현1동": "1303",
    "서대문구청": "1401",
    "마포구청": "1501",
    "봉원P": "1502",
    "용산구청": "1601",
    "한남P": "1602",
    "강서구청": "1701",
    "공항동P": "1702",
    "양천구청": "1801",
    "목동P": "1802",
    "영등포구청": "1901",
    "도림2동P": "1902",
    "구로구청": "2001",
    "개봉2동": "2002",
    "동작구청": "2101",
    "흑석P": "2102",
    "금천구청": "2201",
    "가산2P": "2202",
    "관악구청": "2301",
    "신림P": "2302",
    "서초구청": "2401",
    "반포P": "2402",
    "송파구청": "2501",
    "마천2동": "2502",
}


def _read_station_file(source, member):
    rows = csv.reader(source)
    if tuple(next(rows, ())) != HEADER:
        raise ValueError(f"Unexpected OA-22715 CSV header in {member}")
    station = None
    readings = {}
    for name, timestamp, amount in rows:
        name = name.strip()
        if station is None:
            station = name
        if name != station or name not in STATION_CODES:
            raise ValueError(f"Unexpected OA-22715 station {name!r} in {member}")
        observed_at = datetime.fromisoformat(timestamp)
        if observed_at.tzinfo is not None:
            raise ValueError(f"Unexpected time zone in {member}: {timestamp}")
        if observed_at.year != 2022 or not amount.strip():
            continue
        amount = float(amount)
        if not isfinite(amount) or amount < 0:
            continue
        if readings.setdefault(observed_at, amount) != amount:
            readings[observed_at] = None
    if station is None:
        raise ValueError(f"No station rows in OA-22715 member {member}")
    return STATION_CODES[station], readings


def iter_past_observations(path):
    """Yield (original KST timestamp, station code, mm), grouped by station.

    Repeated equal readings yield once. A timestamp with contradictory readings
    yields nothing. The caller checks whether the timestamp closes a regular bin.
    """
    seen = set()
    with ZipFile(path, metadata_encoding="cp949") as archive:
        for member in archive.infolist():
            if not member.filename.endswith("2022.csv"):
                continue
            with TextIOWrapper(archive.open(member), encoding="cp949", newline="") as source:
                code, readings = _read_station_file(source, member.filename)
            if code in seen:
                raise ValueError(f"Multiple OA-22715 station files for {code}")
            seen.add(code)
            for observed_at, amount in readings.items():
                if amount is not None:
                    yield observed_at.replace(tzinfo=KST), code, amount
    if seen != set(STATION_CODES.values()):
        raise ValueError("OA-22715 archive is missing 2022 station files")
