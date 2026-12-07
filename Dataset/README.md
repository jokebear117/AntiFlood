# AntiFlood 데이터

`python -m antiflood.prepare`는 배포처에서 실행에 필요한 강우, 관측소, 펌프장 위치, 행정동 원본을 받아 10분 강우 배열을 만듭니다. 침수흔적도는 비교용 자료이며 다운로드에 실패해도 계산할 수 있습니다. 원본은 `Dataset/raw/`, 생성한 강우 배열은 `Dataset/processed/rainfall/`에 저장합니다. 설치 순서는 [실행 안내](../docs/RUNNING.md)에 있습니다.

## 다운로드하는 자료

| 입력 | 제공처와 이용 조건 | `Dataset/` 아래 저장 경로 |
| --- | --- | --- |
| 2022년 서울시 강우, 관측소 위치(EPSG:5181) | 서울특별시, 이용허락범위 제한 없음. [OA-1168](https://data.seoul.go.kr/dataList/OA-1168/F/1/datasetView.do) | `raw/rainfall/rainfall_2022.zip`, `raw/rainfall/stations_epsg5181.zip` |
| 2021~2024년 관측소별 강우 | 서울특별시, 이용허락범위 제한 없음. [OA-22715](https://data.seoul.go.kr/dataList/OA-22715/F/1/datasetView.do) | `raw/rainfall/oa-22715_2021-2024.zip` |
| 서울시 빗물펌프장 위치 | 서울특별시. 이용 조건은 제공 페이지를 따릅니다. [OA-21179](https://data.seoul.go.kr/dataList/OA-21179/S/1/datasetView.do) | `raw/drainage/RAINPUMP.zip` |
| 2022년 서울시 침수흔적도 | 서울특별시, 공공누리 제1유형. [OA-15636](https://data.seoul.go.kr/dataList/OA-15636/F/1/datasetView.do) | `raw/inundation/inundation_2022.zip` |
| 2022년 7월 1일 행정동 경계 | SGIS 원자료는 공공누리 제1유형, vuski/admdongkor 가공물은 CC BY 4.0. [가공 원본](https://github.com/vuski/admdongkor/tree/7360288277dfd12d74e54b959c59bdd66f852e3a/ver20220701) | `raw/admin/HangJeongDong_ver20220701.geojson` |

서울시 자료를 수동으로 받으려면 [공식 파일 서버](https://datafile.seoul.go.kr/bigfile/iot/inf/nio_download.do?&useCache=false)에 아래 폼 값을 POST로 보낸 뒤 표의 경로에 저장합니다. 모든 요청의 `seqNo`는 빈 값입니다.

| 파일 | `infId` | `infSeq` | `seq` |
| --- | --- | --- | --- |
| 2022년 강우 | OA-1168 | 3 | 202214 |
| 관측소 위치 | OA-1168 | 3 | 999998 |
| 관측소별 강우 | OA-22715 | 1 | 3 |
| 펌프장 위치 | OA-21179 | 2 | 1 |
| 2022년 침수흔적도 | OA-15636 | 1 | 30 |

## 저장소에 포함된 자료

- FABDEM V1-2의 서울 지역 타일 두 개를 원본 그대로 포함합니다. Bristol 서버의 연결 오류가 있어도 같은 지형으로 재현할 수 있습니다. 이 타일에만 CC BY-NC-SA 4.0이 적용됩니다. 제작자는 Jeffrey Neal과 Laurence Hawker이며, University of Bristol이 2023년에 배포했습니다. [서부 타일](raw/dem/N37E126_FABDEM_V1-2.tif) [동부 타일](raw/dem/N37E127_FABDEM_V1-2.tif) [공식 배포와 인용 정보](https://research-information.bris.ac.uk/en/datasets/fabdem-v1-2/) [라이선스](https://creativecommons.org/licenses/by-nc-sa/4.0/) [SHA-256 검증 기록](../dataset-audit/spatial_consistency.json)
- [강우 매니페스트](manifest.json)는 원본과 산출물의 SHA-256, 47개 관측소의 위치 매핑과 결측 보완 규칙을 기록합니다. 원본 ZIP이 있으면 `python -m antiflood.rainfall_build`로 강우 배열을 다시 만들 수 있습니다. 송신기는 KST 기준 10분 누적량을 구간이 끝난 시각에 공급합니다. [대표 실험 기간](../EXPERIMENT_WINDOWS.json)
- [기본 격자의 관측소 배정](processed/spatial_mapping/seoul_gauges_30m.npz)은 동결 입력의 검증용 배열입니다. 실행할 때는 계산 영역에 맞춰 격자 셀을 가장 가까운 관측소에 다시 배정합니다.
- [서울 외곽 경계](processed/seoul_boundary_2025.geojson)는 2025년 SGIS 행정구역 경계에서 서울을 추출한 파일입니다. [국가데이터처 자료와 이용 조건](https://www.data.go.kr/data/15129688/fileData.do)
- [자치구와 행정동 경계](processed/seoul_admin_regions_20220701.geojson)는 2022년 7월 1일 자료에서 서울 행정동 426개를 고르고 자치구 25개를 합쳐 만든 CC BY 4.0 가공물입니다. 원본을 준비하고 `python -m pip install -e '.[regions]'`와 `python -m antiflood.regions`를 실행하면 다시 만들 수 있습니다. [SGIS 자료 제공](https://sgis.mods.go.kr/view/pss/openDataIntrcn)
- [배수능력 래스터](processed/seoul_drainage_capacity_30m.tif)는 서울시 하수도정비기본계획의 지선 설계 강우강도(78.7mm/h), [자치구별 펌프 용량 수치](processed/seoul_pump_capacity_by_district.csv), OA-21179 위치를 조합해 만든 30m 격자입니다. 펌프 용량은 김응석과 이승현(2022)의 표 2에서 가져왔습니다. `python -m antiflood.drainage`로 다시 만들 수 있습니다. [펌프 용량 출처](https://doi.org/10.9798/KOSHAM.2022.22.5.227) [배수 산정 방법](../docs/ARCHITECTURE.md#유효-배수능력)

공개 코드에 포함된 WCA2Dv1 유출 커널은 MIT 조건을 따릅니다. S-Core Dream 글꼴은 원본을 재배포할 수 있으며 파일 수정과 글꼴 자체 판매가 금지됩니다. [WCA2Dv1 라이선스](../engine/vendor/wca2d/LICENSE) [S-Core Dream 라이선스](https://s-core.co.kr/company/font/)
