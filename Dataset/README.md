# 서울 강우와 SFINCS 입력 자료

[매니페스트](manifest.json)의 데이터 버전은 `seoul-2022-sfincs-v2-frozen`이다. `inputs_sha256`은 설치 파일 11개, `model_sha256`은 두 모델 폴더의 상대 경로와 파일 내용을 검증한다. 강우 매니페스트에는 관측소 순서, 품질 코드, 원본 식별자와 SHA-256도 있다. [설치 안내](../docs/RUNNING.md)

## 필요한 파일

아래 경로는 모두 `Dataset/` 기준이다. 공개 저장소에는 서울 경계 두 파일과 검증용 매니페스트가 있다. 전체 실행에는 별도로 전달한 `AntiFlood.zip`의 입력 자료를 사용한다. 프로젝트 루트에 `Dataset/raw/`와 `Dataset/processed/`가 이미 있으면 입력을 다시 복사할 필요가 없다. GitHub 복제본에서 실행할 경우에는 두 하위 폴더만 `Dataset/`에 합친다. `Dataset/Dataset/`처럼 중첩되지 않도록 한다. 입력은 `Dataset/manifest.json`을 기준으로 검사한다. 원본 기관의 최신 자료는 동결본과 해시가 다를 수 있다. [복사 명령](../docs/RUNNING.md#1-환경과-입력-준비)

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

브리핑 기능 검증에는 별도 전달 파일 `AntiFlood_Briefing_Replay.zip`을 사용할 수 있다. 대표 극한강우 실행의 동별 분석 두 파일만 담으며, 압축을 푼 위치를 검증 스크립트에 지정한다. 화면 Replay를 확인할 때는 별도 보관한 `AntiFlood_Replay.zip`을 쓸 수 있다. 대표 실행의 수심 프레임과 동별 기록을 담은 자료이며 동결 입력과 별개다. [최종본 재현 검사](../docs/RUNNING.md#최종본-재현-검사)에서 사용한 파일의 해시를 확인한다. 다른 사건의 비교에는 해당 실행 결과가 필요하다. [오프라인 검증 절차](../docs/RUNNING.md#2-저장된-결과로-오프라인-검증)

## 출처와 가공

2026년 12월 15일에 확인한 공식 목록과 동결 모델이 기록한 출처를 구분했다. 공개 목록이 가리키는 자료와 모델 제작에 실제로 쓴 판본이 다를 수 있다. 자료별 판단은 [전달 범위](#전달-범위)를 따른다.

| 제공 기관과 확보 경로 | 사용 방법과 이용 조건 |
| --- | --- |
| 서울특별시 [강우량 OA-1168](https://data.seoul.go.kr/dataList/OA-1168/S/1/datasetView.do), [과거 강우량 OA-22715](https://data.seoul.go.kr/dataList/OA-22715/F/1/datasetView.do) | 2022년 기록을 10분 단위로 정렬하고 좌표를 확인한 47곳을 사용했다. 두 출처의 관측과 결측 추정값을 품질 코드로 구분한다. 포털은 이용허락범위 제한 없음으로 표시한다. |
| 국가데이터처 [SGIS 2025년 경계](https://www.data.go.kr/data/15129688/fileData.do), [vuski 행정동 경계](https://github.com/vuski/admdongkor/tree/7360288277dfd12d74e54b959c59bdd66f852e3a/ver20220701) | 2025년 서울 경계는 SGIS에서 선별했다. 2022년 7월 행정동 경계는 통계청 SGIS(공공누리 제1유형) 원자료를 가공한 vuski/admdongkor에서 추출했다. [출처 표시 조건](https://github.com/vuski/admdongkor/blob/master/LICENSE-DATA)과 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 고지를 유지한다. |
| Bristol 대학교와 Fathom, Hawker 외의 [FABDEM V1-2](https://doi.org/10.5523/bris.s5hqmjcdj8yo2ibzi9b4ew3sn) | 서울 두 타일을 지도 지형과 재구성 지형의 보완에 사용한다. [제작자 고지](https://data.bris.ac.uk/datasets/s5hqmjcdj8yo2ibzi9b4ew3sn/readme.txt)와 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)에 따라 출처와 변경 사항을 밝히고 비상업 조건, 가공물의 동일조건 공유와 Copernicus 고지를 유지한다. |
| 국토지리정보원 [연속수치지형도](https://www.data.go.kr/data/15059721/fileData.do), [브이월드](https://www.vworld.kr/) | 1:5,000 연속수치지형도의 등고선과 표고점으로 5m 지면을 복원하고 도로와 실폭하천을 격자화했다. 연속수치지형도 목록은 공공누리 제1유형이다. [일반 수치지형도](https://www.data.go.kr/data/3049889/fileData.do)의 이용 조건과 구분한다. 동결 모델의 DS16~18과 실제 내려받은 도엽의 판본 및 취득 경로를 대조해야 한다. |
| 국토교통부 [GIS건물통합정보](https://www.data.go.kr/data/15083092/fileData.do) | 브이월드 AL_D010 건물 윤곽을 격자화하고 지붕 유출 경로를 구성했다. 공공데이터포털은 공공누리 제1유형으로 출처 표시를 요구한다. 2026년 판본을 사용해 2022년 당시와 다를 수 있다. |
| [ESA WorldCover 2021 v200](https://esa-worldcover.org/en/data-access) | [Zanaga 외, 2022](https://doi.org/10.5281/zenodo.7254221)의 10m 토지 피복을 최근접 방식으로 변환했다. © ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium. CC BY 4.0. |
| 한강홍수통제소 [수위](https://www.hrfco.go.kr/sumun/waterlevelList.do), [표준수문DB](https://www.data.go.kr/data/15083252/fileData.do), [관측소](https://www.data.go.kr/data/15117648/fileData.do), [단면](https://www.data.go.kr/data/15167458/fileData.do), [하천 자료](https://www.data.go.kr/data/15165046/fileData.do) | 하천 경계 수위와 위치를 연결했다. 표준수문DB와 관측소·단면·하천 공간정보 목록은 이용 제한 없음으로 표시한다. DS05에 기록된 실제 수위 취득 서비스의 조건과 시계열을 포함한 모델의 전달 범위는 별도로 확인한다. |
| 서울시 [빗물펌프장 위치 OA-21179](https://data.seoul.go.kr/dataList/OA-21179/S/1/datasetView.do) | 동결 모델의 DS09다. 좌표를 변환해 위치를 연결했다. 서울 열린데이터광장은 이용 제한 없음으로 표시한다. |
| 서울시 [배수펌프장 제원 OA-15794](https://data.seoul.go.kr/dataList/OA-15794/S/1/datasetView.do), [공공데이터포털의 같은 자료](https://www.data.go.kr/data/15051929/fileData.do) | [시설 연결](../src/antiflood/sfincs_v2/facilities.py)에서 제원을 대조하고 방류량 단위를 추정했다. 서울시 표시는 이용 제한 없음이지만 공공데이터포털에는 제3자 권리와 공공누리 제4유형(출처 표시, 상업적 이용 금지, 변경 금지)이 명시돼 있다. 동결 모델의 DS10에도 제4유형이 기록돼 있다. |
| [김응석·이승현, 2022, 표 2](https://doi.org/10.9798/KOSHAM.2022.22.5.227) | 2014년 자치구별 통계(DS11)를 CSV로 정리했다. 지도용 배수 래스터에는 이 통계와 펌프 위치, 서울시 하수도정비기본계획의 지선 설계 강우강도를 사용했다. 논문 원문은 포함하지 않았다. |
| 서울시 [침수흔적도 OA-15636](https://data.seoul.go.kr/dataList/OA-15636/F/1/datasetView.do) | 서울시 목록은 이용 제한 없음으로 표시한다. 2022년 8월 침수흔적을 모의 격자와 비교했고 저장소에는 집계 수치만 남겼다. |

## 전달 범위

동결 입력의 SHA-256 일치는 파일의 동일성을 확인한다. 이 검사로 가공이나 공개 재배포 권한을 판단할 수 없다. 소프트웨어와 원자료, 결합한 모델의 이용 조건은 각각 다르다.

| 자료 | 공개 제출 전 확인할 사항 |
| --- | --- |
| 서울 경계 두 파일 | 서울 지역을 추출한 가공본이다. 2022년 행정동 경계는 © 통계청 SGIS, 가공 vuski (admdongkor), CC BY 4.0. 2025년 서울 경계는 국가데이터처 SGIS 2025년 행정구역 경계에서 추출했다. |
| 배수 CSV와 표시용 래스터 | 논문 표의 재사용 범위와 설계 강우강도 출처 확인이 필요해 공개 파일에서 제외했다. 시설 제원을 연결한 계산 모델과 표시용 래스터는 출처가 다르다. |
| FABDEM 타일, 지형과 지도 파생물 | 제작자 고지 파일을 함께 제공하고 가공 내역을 밝힌다. 비상업·동일조건 공유가 필요한 파생물이 다른 자료의 조건과 함께 배포 가능한지 확인한다. |
| `seoul_final/`, `spatial_model/`, 실험 모델과 Replay | **공개 배포를 보류한다.** 제원 판본의 변경·재배포 가능 여부, 수위와 지형의 실제 취득 조건, 결합한 결과물에 적용되는 조건이 확인되지 않았다. 제원 원본을 제외해도 모델 안에 가공한 값이 남는다. |
| 브리핑 검증용 동별 요약 | 원본 지형과 수심 지도가 없는 분석 요약이다. 원자료의 파생물 조건을 확인하고 지정된 두 파일만 사용한다. 계산 폴더 전체나 개인 설정을 포함하지 않는다. |

공개 연구보고서에는 행정동별 지도 대신 집계 표를, 전체 Replay 화면 대신 지도 영역을 제외한 Solar 알림을 실었다. 공개 권한이 불분명한 입력은 제공 기관에 사용 판본과 가공 내용을 제시해 범위를 확인한다. 필요한 경우 이용자가 제공처에서 직접 취득한다. 그동안에는 [저장소에 포함된 측정 기록 검산](../docs/RUNNING.md#저장된-게시-시간-검산)으로 계산 환경 없이 주요 결과를 확인할 수 있다.
