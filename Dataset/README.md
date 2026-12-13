# 서울 강우와 SFINCS 입력 자료

[매니페스트](manifest.json)의 데이터 버전은 `seoul-2022-sfincs-v2-frozen`이다. `inputs_sha256`은 설치 파일 11개, `model_sha256`은 두 모델 폴더의 상대 경로와 파일 내용을 검증한다. 강우 매니페스트에는 관측소 순서, 품질 코드, 원본 식별자와 SHA-256도 있다. [설치 안내](../docs/RUNNING.md)

## 필요한 파일

아래 경로는 모두 `Dataset/` 기준이다. Git에서 경계 두 개와 배수 자료 두 개를 받고, 전달 폴더에서 나머지 입력을 받는다. 양쪽 매니페스트는 동일하다. `AntiFlood_Dataset/`에서 `raw/`와 `processed/`를 복제본의 `Dataset/`에 합친다. 폴더째 넣으면 `Dataset/AntiFlood_Dataset/`로 중첩된다. 원본 기관의 최신 자료는 동결본과 해시가 다를 수 있다. [복사 명령](../docs/RUNNING.md#1-환경과-입력-준비)

| 경로 | 내용과 용도 |
| --- | --- |
| `processed/sfincs_v2/seoul_final/` | 30m 계산 격자, 하천 수위, 지형, 펌프 연결과 셀 대응표 |
| `processed/sfincs_v2/spatial_model/` | 2.5m 지표 자료, 셀 통계, 지형과 건물 표시용 `display/` 포함 |
| `processed/rainfall/` | `dd29a864a4248c24213333fd8f08494fbe5d1f1dfcbceec877f61f87cc3e5aa7.npy`와 `stations-1437c5a1a3a7fd800ce338963a0c144a52f5d09a21f923cd0fdfaf166bfafda2.csv` |
| `raw/rainfall/` | `stations_epsg5181.zip`, 관측소 좌표와 이름 |
| `raw/dem/` | `N37E126_FABDEM_V1-2.tif`, `N37E127_FABDEM_V1-2.tif`, 원저작권 고지를 담은 `fabdem_readme.txt` |
| `raw/drainage/` | `RAINPUMP.zip` 펌프장 위치 |
| `processed/` | `seoul_admin_regions_20220701.geojson`, `seoul_boundary_2025.geojson`, `seoul_drainage_capacity_30m.tif`, `seoul_pump_capacity_by_district.csv` |

설치하면 `python scripts/check-frozen-inputs.py`로 검사한다. 관측소와 펌프장 원본 ZIP은 풀지 않는다. 강우 배열을 만드는 데 사용한 원본 ZIP 두 개와 옛 관측소 CSV는 `rainfall_source_only_sha256`에 해시를 남겼다. 전달 폴더에는 넣지 않으며 원본 보관본까지 검사하려면 `--include-source`를 붙인다.

이 구성은 동결된 균일 30m 모델을 즉시 실행하고 30m/60m 비교 모델을 다시 만들 수 있다. 동결된 균일 30m 모델을 기관 원자료부터 다시 만들려면 전달 폴더에 없는 수치지형도, 건물과 하천 자료, 관측 수위, 시설 원자료가 별도로 필요하다. 실험 모델과 Replay는 별도 경로에 새로 생성한다. [실험 재현 절차](../docs/RUNNING.md#30m60m-비교-실험)

## 출처와 가공

| 제공 기관과 확보 경로 | 사용 방법과 이용 조건 |
| --- | --- |
| 서울특별시 [강우량 OA-1168](https://data.seoul.go.kr/dataList/OA-1168/S/1/datasetView.do), [과거 강우량 OA-22715](https://data.seoul.go.kr/dataList/OA-22715/F/1/datasetView.do) | 2022년 기록을 10분 단위로 정렬하고 좌표를 확인한 47곳을 사용했다. 두 출처의 관측과 결측 추정값을 품질 코드로 구분한다. 포털은 이용허락범위 제한 없음으로 표시한다. |
| 통계청 [SGIS](https://sgis.mods.go.kr/view/pss/openDataIntrcn), [vuski 행정동 경계](https://github.com/vuski/admdongkor/tree/7360288277dfd12d74e54b959c59bdd66f852e3a/ver20220701) | 서울 시계와 2022년 7월 행정동을 선별해 셀 중심을 배정했다. SGIS 출처를 표시하고 행정동 가공물의 CC BY 4.0 고지를 유지한다. |
| Bristol 대학교와 Fathom, Hawker 외의 [FABDEM V1-2](https://doi.org/10.5523/bris.s5hqmjcdj8yo2ibzi9b4ew3sn) | 서울 두 타일을 지도 지형과 재구성 지형의 보완에 사용한다. [제작자 고지](https://data.bris.ac.uk/datasets/s5hqmjcdj8yo2ibzi9b4ew3sn/readme.txt)와 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)에 따라 출처와 변경 사항을 밝히고 비상업 조건, 가공물의 동일조건 공유와 Copernicus 고지를 유지한다. |
| 국토지리정보원 [수치지형도](https://www.data.go.kr/data/3049889/fileData.do), [브이월드](https://www.vworld.kr/) | 1:5,000 연속수치지형도의 등고선과 표고점으로 5m 지면을 복원하고 도로와 실폭하천을 격자화했다. 일반 수치지형도 목록은 이용 제한 없음으로 표시하지만 실제 내려받은 연속수치지형도 판본과 가공물의 반출 및 재배포 조건은 별도 확인이 필요하다. |
| 국토교통부 [GIS건물통합정보](https://www.data.go.kr/data/15083092/fileData.do) | 브이월드 AL_D010 건물 윤곽을 격자화하고 지붕 유출 경로를 구성했다. 공공데이터포털은 공공누리 제1유형으로 출처 표시를 요구한다. 2026년 판본을 사용해 2022년 당시와 다를 수 있다. |
| [ESA WorldCover 2021 v200](https://esa-worldcover.org/en/data-access) | 10m 토지 피복을 최근접 방식으로 변환했다. © ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium. CC BY 4.0. |
| 한강홍수통제소 [수위](https://www.hrfco.go.kr/sumun/waterlevelList.do), [관측소](https://www.data.go.kr/data/15117648/fileData.do), [단면](https://www.data.go.kr/data/15167458/fileData.do), [하천 자료](https://www.data.go.kr/data/15165046/fileData.do) | 하천 경계 수위와 위치를 연결했다. 수위 시계열을 포함하는 모델을 전달하기 전 제공처의 원자료와 가공물 이용 조건을 확인한다. |
| 서울시 [펌프장 위치](https://data.seoul.go.kr/dataList/OA-21179/S/1/datasetView.do), [배수장 제원](https://data.seoul.go.kr/dataList/OA-15794/S/1/datasetView.do), [김응석과 이승현, 2022, 표 2](https://doi.org/10.9798/KOSHAM.2022.22.5.227) | 시설 위치를 변환하고 제원과 2014년 자치구 통계로 배수능력을 추정했다. 지도용 래스터에는 서울시 하수도정비기본계획의 지선 설계 강우강도를 사용했다. 포털의 현재 표시와 확보 당시 제원 자료의 공공누리 제4유형 기록이 달라 해당 판본의 변경 허용 여부를 확인해야 한다. 논문 원문은 배포하지 않는다. |
| 서울시 [침수흔적도 OA-15636](https://data.seoul.go.kr/dataList/OA-15636/F/1/datasetView.do) | 2022년 8월 침수흔적을 모의 격자와 비교했다. 제출본에는 집계 수치만 남긴다. |

## 전달 범위

소프트웨어 사용 조건은 데이터에 자동으로 적용되지 않는다. 정적 모델에는 원본에서 가공한 건물 도형과 수위, 배수시설 정보도 들어 있다. 개별 자료를 열람할 수 있어도 결합한 모델과 Replay의 재배포 권한까지 확인된 것은 아니다. 공개 공유와 수업 제출 전에 제공 기관에 해당 판본의 가공 및 전달 허용 범위를 확인한다. 직접 취득이 필요한 경우 수신자가 해당 기관에서 이용 승인을 받아야 한다.

공식 목록에서 일반 수치지형도와 서울시 배수펌프장 정보의 현재 이용 조건을 확인했다. 작업에 사용한 연속수치지형도와 펌프 제원 판본에 같은 조건이 적용되는지는 확인하지 못했다. 모델에 들어 있는 한강 수위 시계열과 결합한 파생 모델도 전달 허용을 확인해야 한다. 로컬 데이터 폴더의 해시 검사는 파일이 동결 입력과 같은지 확인하는 절차다. [수치지형도](https://www.data.go.kr/data/3049889/fileData.do), [배수펌프장 정보](https://data.seoul.go.kr/dataList/OA-15794/S/1/datasetView.do)
