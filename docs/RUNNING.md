# 설치와 실행

이 문서는 개발에 참여하지 않은 사람이 AntiFlood를 처음 설치하고 실행하는 순서를 설명합니다. 새로 clone한 환경에서 확인한 범위는 [1절 끝](#확인한-범위)에 적었습니다.

## 1. 실행 환경

| 항목 | 요구 사항 |
| --- | --- |
| 운영체제 | Windows 11의 WSL2 Ubuntu 24.04에서 확인했습니다. SFINCS를 Linux 공유 라이브러리로 빌드해 쓰므로 Windows에서는 WSL2가 필요합니다. Windows 단독, macOS, WSL 밖의 Linux에서는 확인하지 않았습니다. |
| Python | 3.11 이상(`pyproject.toml`). 확인한 버전은 3.12.3입니다. |
| SFINCS | Deltares SFINCS `v2.5.0_Hautacam_release`(커밋 `9491715`)를 `scripts/build-sfincs.sh`로 소스에서 빌드합니다. 기본 설치 위치는 `~/sfincs/install`입니다. |
| 네이티브 라이브러리 | gfortran, OpenMP(`libgomp`), NetCDF C와 Fortran 라이브러리. `libsfincs.so`가 이 라이브러리를 실행 중에 불러옵니다. |
| Python 패키지 | `python -m pip install -e .`로 설치합니다. 대시보드, SFINCS 계산, 강우 스트림, 증분 분석에 필요한 패키지가 모두 들어갑니다. |
| 프론트엔드 | 빌드가 필요 없습니다. 지도 라이브러리 MapLibre GL 파일만 한 번 내려받습니다. 브라우저는 WebGL 2를 지원해야 합니다. |
| CPU | SFINCS 스레드 수는 `ANTIFLOOD_SFINCS_THREADS`(1~12, 기본 8)로 정합니다. 측정은 16코어 노트북에서 8스레드로 했습니다. |
| 메모리 | 극한 호우 스트림 계산의 최대 메모리는 SFINCS 작업 프로세스 2.19GB, 이를 띄운 부모 프로세스 2.97GB였습니다. WSL에 8GB 이상을 권장합니다. 정적 모델을 다시 만들 때는 최대 9.7GB를 썼습니다. |
| 저장공간 | 필수 데이터 4.57GiB, 선택 Replay 데이터 5.26GiB. 대시보드에서 실행한 계산은 실행마다 최대 약 7.5GB를 `outputs/runs/`에 씁니다. |

### 확인한 범위

2026년 12월 12일, 개발 환경과 분리한 WSL 디렉터리에 리포지토리를 새로 clone하고 새 가상환경을 만들어 확인했습니다. `.env`와 Solar API 키는 두지 않았고 `outputs/`도 비어 있었습니다. 같은 컴퓨터의 같은 WSL 배포판이며, 다른 컴퓨터나 운영체제에서 확인한 것은 아닙니다.

| 확인한 것 | 결과 |
| --- | --- |
| 의존성 설치, MapLibre 받기, WCA2D 엔진 빌드 | 3절의 명령으로 완료 |
| 필수 데이터 배치 | 4절 목록의 파일만 복사한 상태에서 서버 시작, `check-frozen-inputs.py` 통과 |
| Simulation | 극한 호우 Run, 스핀업 뒤 강우가 있는 사건 구간까지 계산, 수심 지도, 강우 미니맵, 침수 면적, Analysis 이벤트 표시, Stop |
| Replay | `model/`을 뺀 `final_extreme`으로 목록, 지도, 구간 이동 |
| Model | 레이어 9개 표시, 지점 값 조회 |
| 증분 분석 평가 | `scripts/sfincs-stream-analysis.py final_extreme` 실행 |

확인하지 않은 것도 있습니다. SFINCS 라이브러리는 이미 빌드된 `~/sfincs/install`을 썼으므로 `build-sfincs.sh`를 새 환경에서 다시 실행하지 않았습니다. `Launch.cmd`, 정적 모델 재생성, 전체 사건 계산과 성능 실험은 이번 확인에서 다시 실행하지 않았습니다.

## 2. 리포지토리 Clone

WSL 터미널에서만 실행한다면 WSL의 홈 디렉터리처럼 Linux 파일 시스템에 받는 편이 파일 읽기가 빠릅니다. Windows의 `Launch.cmd`로 열려면 Windows 드라이브(WSL에서 `/mnt/c/...`)에 받습니다.

```bash
git clone https://github.com/jokebear117/AntiFlood.git ~/AntiFlood
cd ~/AntiFlood
```

이후 명령은 모두 이 리포지토리 루트에서 실행합니다.

## 3. 실행 환경 구축

시스템 패키지를 설치하고 SFINCS를 빌드합니다. SFINCS 빌드는 소스를 `~/sfincs/src`에 받고 [엔진 안내](../engine/sfincs/README.md)의 패치 한 개를 적용한 뒤 `~/sfincs/install`에 실행 파일과 `libsfincs.so`를 설치합니다. 병렬 빌드를 쓰지 않아 시간이 걸립니다.

```bash
sudo apt update
sudo apt install g++ cmake make git python3 python3-venv ca-certificates \
  gfortran autoconf automake libtool m4 pkg-config libnetcdf-dev libnetcdff-dev
bash scripts/build-sfincs.sh
```

가상환경을 만들고 Python 의존성을 설치합니다. Windows 실행기(`Launch.cmd`)는 `~/.venvs/antiflood`의 Python을 쓰므로 이 경로를 그대로 쓰는 것이 편합니다.

```bash
python3 -m venv ~/.venvs/antiflood
source ~/.venvs/antiflood/bin/activate
python -m pip install -e .
python -c "from antiflood.prepare import prepare_maplibre; prepare_maplibre()"
cmake -S engine -B build/engine-linux -DCMAKE_BUILD_TYPE=Release
cmake --build build/engine-linux
```

넷째 줄은 MapLibre GL 파일을 `web/vendor/`에 받고 SHA-512로 확인합니다. 마지막 두 줄은 알고리즘 연구 단계의 WCA2D 엔진(`build/engine-linux/antiflood_engine.so`)을 빌드합니다. 최종 대시보드의 SFINCS 계산에는 필요하지 않지만, 없으면 서버 로그와 `/api/health`에 엔진 오류가 남고 WCA2D 실험을 재현할 수 없습니다.

## 4. 데이터셋 준비

데이터는 크기와 이용 조건 때문에 Git에 넣지 않았고, 저장소에는 행정경계, 배수능력 래스터, 펌프 용량 표만 들어 있습니다. 데이터는 세 종류로 나뉩니다.

| 분류 | 내용 | 받는 방법 |
| --- | --- | --- |
| 필수 데이터 | 동결 SFINCS 모델과 입력. 없으면 계산과 지도가 동작하지 않습니다 | 개발자가 전달하는 묶음 |
| 선택 Replay 데이터 | 미리 계산한 극한 호우와 무강우 실행 | 개발자가 전달하는 묶음 |
| 연구 기록 | 성능 측정과 검증의 원시 결과 | 저장소의 `docs/results/`, `dataset-audit/` |

필수 데이터와 Replay 데이터는 아직 공개 저장소에 올리지 않았으므로 개발자에게 직접 받아야 합니다. 원본 자료에서 모두 다시 만드는 방법은 [8절](#정적-모델과-지형을-다시-만들기)에 있지만, 국토지리정보원 지형도와 건물 자료처럼 직접 신청해 받아야 하는 원본이 있습니다.

### 필수 데이터

| 경로 | 용량 | 용도 |
| --- | ---: | --- |
| `Dataset/processed/sfincs_v2/seoul_final/` | 3.27GiB | 동결 SFINCS 정적 모델, 하천 수위 기록, 셀 대응표 |
| `Dataset/processed/sfincs_v2/spatial_model/` | 1.22GiB | 2.5m 건물과 수면 마스크, 30m 셀 표, Model 탭 표시 자료(`display/`) |
| `Dataset/processed/rainfall/dd29a864….npy`, `stations-1437c5a1….csv` | 21MiB | 동결 강우와 관측소 목록 |
| `Dataset/raw/rainfall/rainfall_2022.zip`, `oa-22715_2021-2024.zip`, `stations_bessel.csv`, `stations_epsg5181.zip` | 29MiB | 강우 원본과 관측소 위치. 동결 강우 대조와 지도에 씁니다 |
| `Dataset/raw/dem/N37E126_FABDEM_V1-2.tif`, `N37E127_FABDEM_V1-2.tif`, `fabdem_readme.txt` | 42MiB | 대시보드 지도의 기준 격자와 WCA2D 지형 |
| `Dataset/raw/drainage/RAINPUMP.zip` | 6KB | 빗물펌프장 위치 |

전체 4,906,548,056바이트입니다. 서울시 자료는 공공누리 제1유형(출처표시), FABDEM은 CC BY-NC-SA 4.0(비상업, 출처표시, 동일조건)이며, 자료별 출처와 조건은 [데이터셋 문서](../Dataset/README.md)에 있습니다. 대시보드 지도는 FABDEM 타일로 만든 격자 범위를 쓰므로, SFINCS 모델만 있고 FABDEM 타일이 없으면 지도가 열리지 않습니다.

전달하는 쪽은 개발 환경의 리포지토리 루트에서 다음 명령으로 묶음을 만듭니다. 이미 압축된 파일이 대부분이라 tar로 묶기만 합니다.

```bash
tar -cf antiflood-dataset.tar \
  Dataset/processed/sfincs_v2/seoul_final Dataset/processed/sfincs_v2/spatial_model \
  Dataset/processed/rainfall/dd29a864a4248c24213333fd8f08494fbe5d1f1dfcbceec877f61f87cc3e5aa7.npy \
  Dataset/processed/rainfall/stations-1437c5a1a3a7fd800ce338963a0c144a52f5d09a21f923cd0fdfaf166bfafda2.csv \
  Dataset/raw/rainfall/rainfall_2022.zip Dataset/raw/rainfall/oa-22715_2021-2024.zip \
  Dataset/raw/rainfall/stations_bessel.csv Dataset/raw/rainfall/stations_epsg5181.zip \
  Dataset/raw/dem/N37E126_FABDEM_V1-2.tif Dataset/raw/dem/N37E127_FABDEM_V1-2.tif Dataset/raw/dem/fabdem_readme.txt \
  Dataset/raw/drainage/RAINPUMP.zip
```

받는 쪽은 리포지토리 루트에서 풀고 동결 입력을 확인합니다. 모든 항목의 `match`가 `true`이고 종료 코드가 0이면 됩니다.

```bash
tar -xf antiflood-dataset.tar
python scripts/check-frozen-inputs.py
```

### 선택 Replay 데이터

| 경로 | 용량 | 내용 |
| --- | ---: | --- |
| `outputs/runs/final_extreme/` | 2.80GiB | 극한 호우(2022년 8월 7~8일) 294구간 |
| `outputs/runs/final_dry/` | 2.46GiB | 무강우 대조 실행 |

실행 폴더의 `model/`은 계산 때 쓴 정적 모델 사본(각 4.7GB)이며 Replay에는 필요하지 않으므로 빼고 묶습니다. Replay 데이터가 없어도 Simulation과 Model은 그대로 동작하고, Replay 목록만 비어 있습니다.

```bash
tar -cf antiflood-replay.tar --exclude='outputs/runs/*/model' outputs/runs/final_extreme outputs/runs/final_dry
```

받는 쪽은 같은 방법으로 리포지토리 루트에서 `tar -xf antiflood-replay.tar`를 실행합니다.

## 5. 환경 설정

기본 설정으로 실행할 때는 설정 파일이 필요 없습니다. 바꿀 값이 있으면 `.env.example`을 `.env`로 복사해 고칩니다. `.env`는 Git에서 제외되어 있습니다.

| 환경 변수 | 용도 |
| --- | --- |
| `SFINCS_LIBRARY` | `libsfincs.so` 경로. 기본 `~/sfincs/install/lib/libsfincs.so` |
| `ANTIFLOOD_SFINCS_THREADS` | SFINCS 계산 스레드 수(1~12, 기본 8) |
| `ANTIFLOOD_DATASET`, `ANTIFLOOD_OUTPUT` | 데이터와 결과 위치. 기본은 리포지토리의 `Dataset/`, `outputs/` |
| `ANTIFLOOD_PORT` | `python -m antiflood.api`로 직접 실행할 때의 포트. 기본 8000 |
| `ANTIFLOOD_ENGINE` | WCA2D 엔진 경로. 기본 `build/engine-linux/antiflood_engine.so` |

LLM 분석 기능은 선택 사항이며 설정은 [8절의 선택 기능](#선택-기능-solar-분석)에 따로 적었습니다. Solar API 키가 없어도 시뮬레이션, Replay, Model, 강우 스트림, 증분 분석, Standing Query는 모두 동작합니다.

## 6. 대시보드 실행

WSL의 가상환경에서 서버를 시작하고 브라우저로 <http://127.0.0.1:8000>을 엽니다.

```bash
source ~/.venvs/antiflood/bin/activate
python -m antiflood.api
```

Windows에서는 리포지토리의 `Launch.cmd`를 더블클릭해도 됩니다. 기본 WSL 배포판의 `~/.venvs/antiflood`로 서버를 띄우고 준비가 끝나면 브라우저를 엽니다. 따라서 기본 배포판이 3절을 실행한 Ubuntu여야 합니다. 실행 기록은 `outputs/logs/launcher.log`에 남습니다.

## 7. 기본 사용 방법

화면 문구는 영어입니다. 상단의 세 탭이 오른쪽 패널을 바꾸고, 지도는 그 아래 전체를 씁니다. 지도 오른쪽의 버튼은 확대, 축소, 2D와 3D 전환, 서울 전체 보기입니다.

- **Simulation**: **Rainfall scenario**에서 강우 기간을 고르고 **Run**을 누르면 동결된 SFINCS 모델이 실제로 계산합니다. 사건 시작 24시간 전부터 관측 강우로 스핀업을 먼저 계산하고, 송신기 프로세스가 강우를 TCP로 보냅니다. 10분 구간 계산이 끝날 때마다 지도, 강우 미니맵, 침수 면적(Flooded area), 가장 깊은 수심(Deepest water)이 바뀝니다. 계산 중에는 **Pause**, **Resume**, **Stop**만 쓸 수 있습니다. 진행률에는 스핀업 구간도 들어갑니다.
- **Replay**: **Saved simulation**에서 저장된 실행을 고르고, 시간축이나 **Play**, 이전과 다음 버튼으로 구간을 옮깁니다. 엔진은 실행하지 않습니다. 목록에는 `final_extreme`(Extreme rain), `final_dry`(No rain)와 끝까지 계산한 대시보드 실행이 나옵니다. **Stop**으로 멈춘 실행은 목록에 나오지 않지만 `outputs/runs/dashboard-…`에 남아 디스크를 차지하므로 필요 없으면 직접 지웁니다.
- **Model**: 지형, 건물, 도로, 토지 피복, 관측소, 배수능력, 펌프장, 배수 구역, 하천 경계 레이어를 켜고, 지도를 누르면 그 지점의 값이 나옵니다. 모델을 바꾸는 기능은 없습니다.

지도 아래의 **Analysis** 독은 Standing Query가 감지한 변화를 최신순으로 보여 줍니다. Replay에서는 표시 시각까지의 이벤트만 보입니다. 입력창은 없습니다.

## 8. 연구 결과 재현

전체 실험은 오래 걸리므로 필요한 항목만 실행합니다. 기본 가상환경(`~/.venvs/antiflood`)에서 실행합니다.

| 대상 | 명령 | 결과와 비교 기준 |
| --- | --- | --- |
| SFINCS 사건 계산 | `python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --run-id final_extreme --window extreme` | `outputs/runs/final_extreme/`. 강우를 직접 읽는 기준 실행 |
| SFINCS 스트림 계산 | `python -m antiflood.sfincs_v2.rain_stream --window extreme --speed 0 --queue 4 --display` | `outputs/runs/stream-extreme-<시각>/`. [측정 기록](results/sfincs-v2/stream-dashboard-stream-extreme.json). `--intervals N`은 N구간에서 멈춥니다 |
| 증분 분석 평가 | `python scripts/sfincs-stream-analysis.py final_extreme` | [분석 비교](results/sfincs-v2/stream-analysis-final_extreme.json). Replay 데이터의 `final_extreme`이 필요합니다 |
| WCA2D Block Skipping 일치 | `python scripts/check-blocks.py` | [검증 기록 1절](VALIDATION.md#1-물리-계산의-수치-일치) |
| WCA2D 성능 실험 | [연구 기록 8절](RESEARCH.md#8-재현)의 표 | `docs/results/`의 각 폴더 |

`--window`는 [대표 실험 기간](../EXPERIMENT_WINDOWS.json)의 ID입니다. 검사 명령 전체와 근거 파일은 [검증 기록 7절](VALIDATION.md#7-재현-방법과-근거-파일)에 있습니다.

SFINCS 사건 폴더의 `run_manifest.json`에는 엔진 커밋, 데이터 구성, 스핀업 물 수지, 구간별 지연의 p95와 최댓값, 최대 메모리가 있습니다. `budgets.csv`는 구간별 강우, 손실, 하천과 경계의 유출입, 펌프와 배수 구역 배출량, 설명하지 못한 차이(`unresolved_residual_m3`)를 담고, `frames.nc`는 수위, 수심, 잠긴 세부 화소 비율, 저류량과 유속을 담습니다. 스트림 실행은 여기에 `stream.ndjson`, `analysis.ndjson`, `events.ndjson`을 더합니다. 스핀업 동안 강우나 관측 수위가 빠진 구간이 있으면 값을 채우지 않고 스핀업 시작을 늦추며, 사건 구간 안에서 빠지면 계산을 시작하지 않습니다.

### 정적 모델과 지형을 다시 만들기

필수 데이터를 받았다면 이 절은 필요 없습니다. HydroMT가 필요하므로 별도 가상환경을 씁니다. 원본 자료의 목록과 위치는 [데이터셋 문서](../Dataset/README.md)에 있습니다.

```bash
sudo apt install gdal-bin
python3 -m venv ~/.venvs/antiflood-sfincs
source ~/.venvs/antiflood-sfincs/bin/activate
python -m pip install hydromt_sfincs==2.0.0 netCDF4 pyflwdir pyshp python-dotenv ipython matplotlib openpyxl
export PYTHONPATH=src
```

| 단계 | 명령 | 결과 |
| --- | --- | --- |
| 합성 검사 | `python scripts/check-sfincs.py` | 10개 합성 사례의 판정, `~/sfincs/checks/results.json` |
| 정적 모델(최종) | `python -m antiflood.sfincs_v2.prepare --name seoul_final` | `spatial_model/`과 `seoul_final/`. 16코어, 15GB WSL에서 736.6초, 최대 메모리 9.7GB |
| 정적 모델(대체) | `python -m antiflood.sfincs_v2.prepare --config coarse_fallback --name seoul_coarse` | FABDEM 30m와 균일 지표만 쓴 비교용 모델 |
| 지도 표시 자료 | `python -m antiflood.sfincs_v2.twin` | `spatial_model/display/`의 지형 COG와 건물 벡터 타일 |

공간 모델은 입력 파일과 처리 버전이 같으면 다시 쓰고, `--force-spatial`은 새로 만듭니다. 메모리가 부족하면 `--bbox minx miny maxx maxy`(EPSG:5181)로 작은 영역을 먼저 만들어 시험합니다. 관측 수위는 정적 모델을 만들 때 `river_cells.npz`에 저장하므로, 수위 원본을 고친 뒤에는 정적 모델을 다시 만들어야 계산에 반영됩니다.

공개 원본(강우, 관측소와 펌프장 위치, FABDEM, 침수흔적도, 행정동 원본)은 기본 가상환경에서 `python -m antiflood.prepare`로 내려받고 동결 강우를 다시 만듭니다. 이미 있는 파일은 다시 받지 않고, 강우 원본의 해시가 연구 때와 다르면 멈춥니다.

### 5m 재구성 지형

국토지리정보원 1:5,000 등고선과 표고점으로 SFINCS 계산 영역의 5m 지형을 만듭니다. 원본 ZIP은 `Dataset/raw/sfincs_v2/contours/`, `spot_heights/`, `river/`에 있어야 합니다. 보간은 QGIS의 `qgis:tininterpolation`을 `qgis_process`로 호출하며, Ubuntu 24.04 저장소의 QGIS 3.34로 확인했습니다.

```bash
sudo apt install qgis python3-qgis qgis-providers
source ~/.venvs/antiflood-sfincs/bin/activate
python -m antiflood.sfincs_v2.terrain --workers 6
```

결과는 `Dataset/processed/sfincs_v2/terrain/`에, 중간 파일은 `~/.cache/antiflood/terrain/`(환경 변수 `ANTIFLOOD_TERRAIN_WORK`로 변경)에 둡니다. GeoPackage는 Windows 드라이브에서 잠금 문제가 생길 수 있어 중간 파일을 Linux 파일 시스템에 둡니다. `--clean`은 타일만 지웁니다. 출력 사양과 한계는 [데이터셋 문서](../Dataset/README.md#재구성-지형-5m)에 있습니다.

### WCA2D 경로

알고리즘 연구 단계의 WCA2D 계산, 강우 스트림 송수신기, 최근 침수 빈도 조회, 행정구역 통계와 내보내기는 API와 명령으로 남아 있고 최종 대시보드 화면에는 연결하지 않았습니다. 3절의 WCA2D 엔진을 빌드하고, 필요한 공개 원본을 `python -m antiflood.prepare`로 받은 뒤 실행합니다.

```bash
python -m antiflood.consumer --mode optimized --queue 4 --save-every 1
python -m antiflood.producer --experiment-window extreme --speed 60
```

두 명령을 서로 다른 터미널에서 차례로 시작합니다. 수신기의 `--mode`는 `reference`(Original Reference), `fair`(Fair Reference), `optimized` 중 하나이고, `--block-cells`는 Block 한 변의 격자 수(8, 16, 32, 기본 16), `--drainage-scale`은 서울 내부 시설 배수능력에 곱하는 민감도 보정계수(0 초과 1 이하, 기본 1)입니다. 송신기의 `--speed 0`은 대기 없이 보내며, 배속은 물리 시간과 누적 강우량에 영향을 주지 않습니다. 사용자 지정 기간은 `--start`와 `--end`를 KST 10분 경계로 함께 지정합니다.

스트림 상태와 구간별 지표는 `outputs/streams/<스트림 ID>/`의 `stream.json`, `metrics.ndjson`, `segments.ndjson`에, 수심은 `outputs/frames/<실행 ID>/`에 저장됩니다. 수동 중단 뒤 `--resume <ID>`는 같은 데이터셋 SHA-256과 같은 `--mode`, `--threads`, `--block-cells`, `--drainage-scale`, `--save-every`를 요구합니다. 계산에 필요한 관측소의 강우가 미확정이면 그 구간 전의 상태를 저장하고 멈춥니다.

수신기는 10분 구간마다 5cm 이상 수심의 격자를 6, 12, 24시간 Window에 기록합니다. `GET /api/streams/<스트림 ID>/flood-windows?hours=24&minimum_intervals=12`는 최근 24시간에 12구간 이상 침수된 격자의 전체와 행정동별 비율을 돌려줍니다. 입력을 충분히 받기 전에는 `incomplete`와 확보 구간 수를 돌려줍니다. [분석 조건과 결과](RESEARCH.md#42-현재-입력-침수-상태-스트림-마이닝)

WCA2D 계산은 EPSG:5181의 30m 격자를 쓰고, Optimized는 16×16 격자 Block 단위로 유출 계산 생략 여부를 정하며, 100m Tile은 지도와 지점 조회에 씁니다. 각 셀에는 가장 가까운 관측소의 10분 누적 강우를 같은 강도로 나눠 넣습니다. 배수능력은 하수관 설계 강우강도 78.7mm/h와 자치구별 펌프 용량으로 추정한 값이며 실제 배수량이 아닙니다. 서울 밖 셀에는 가정 배수율(기본 5mm/h)을 씁니다. 실제 하수관망과 도로, 연석, 지하 진입부는 모의하지 않습니다. [유효 배수능력](ARCHITECTURE.md#유효-배수능력)

WCA2D 결과는 `outputs/frames/<실행 ID>/`에 저장됩니다. `run.json`에는 입력 지문, 계산 모드, 설정, 실행 시간이 있고, 시각별 `.npz`에는 수심과 Block 상태가 있습니다.

### 완료 실행을 NetCDF4로 저장

완료한 WCA2D 실행 ID로 다음 명령을 실행하면 그 실행 폴더에 `simulation.nc`가 생깁니다. 결과가 `outputs/` 밖에 있으면 `ANTIFLOOD_OUTPUT=/경로`를 앞에 붙이며, 그 아래에 `frames/<실행-ID>/`가 있어야 합니다.

```bash
python -m antiflood.netcdf_storage <실행-ID>
```

명령은 완료 상태와 저장된 프레임 목록을 확인하고 수심과 좌표를 대조한 뒤 파일을 공개합니다. 같은 이름의 파일이 있으면 그대로 두고 끝냅니다. 지도와 지역 통계는 유효한 NetCDF4 파일이 있으면 그 수심을 읽고, 없으면 원래 NPZ와 NPY를 읽습니다. [변환과 조회 검증](VALIDATION.md#9-netcdf4-저장과-조회-검증)

### 선택 기능: Solar 분석

WCA2D 경로에는 Upstage Solar가 자연어 질문을 분석 계획으로 바꾸고 Python이 계산하는 분석 API와 What-if 실행기가 있습니다. 최종 대시보드에는 연결하지 않았고, 대시보드의 이벤트와 동별 요약에 LLM을 연결하는 작업은 아직 하지 않았습니다. 이 API를 쓰려면 `.env`에 `UPSTAGE_API_KEY`를 넣고, 모델은 `UPSTAGE_MODEL`(기본 `solar-mini4`)로 바꿉니다. 구조와 환경 변수는 [시스템 아키텍처](ARCHITECTURE.md#what-if-실행기와-solar-연구-에이전트), 평가는 [연구 기록 4.10절](RESEARCH.md#410-solar-분석-평가)에 있습니다.

```bash
python scripts/check-analysis.py <극한 사건 Optimized 실행 ID>
python scripts/solar-cases.py <극한 사건 Optimized 실행 ID> --out planner
```

첫 명령은 Solar 없이 고정 계획을 실행해 독립 계산과 비교합니다. 둘째 명령은 실제 Solar API로 평가 질문을 한 번씩 실행해 `docs/results/solar/planner/`에 기록합니다.

## 9. 주요 오류 해결

| 증상 | 원인과 해결 |
| --- | --- |
| 지도 위에 "지형 데이터가 없는 영역입니다. 필요한 타일: N37E126…"이 나오고 지도가 열리지 않음 | `Dataset/raw/dem/`의 FABDEM 타일이 없습니다. 필수 데이터 묶음을 다시 풉니다 |
| 서버 로그나 `/api/health`에 "계산 엔진을 찾을 수 없습니다 (antiflood_engine.so)" | WCA2D 엔진을 빌드하지 않았습니다. SFINCS 계산에는 영향이 없으며 3절의 `cmake` 두 줄로 빌드합니다 |
| Simulation에 "The SFINCS model or engine is unavailable."이 나오고 **Run**이 꺼짐 | `Dataset/processed/sfincs_v2/seoul_final/manifest.json` 또는 `libsfincs.so`를 찾지 못했습니다. 필수 데이터와 `SFINCS_LIBRARY`를 확인합니다 |
| `check-frozen-inputs.py`의 `match`가 `false` | 그 파일이 연구 때와 다릅니다. 묶음을 다시 받거나, 직접 내려받았다면 원본이 바뀐 것이므로 묶음의 파일을 씁니다 |
| 서버가 포트를 열지 못함 | 다른 프로그램이 8000번을 씁니다. 그 프로그램을 끄거나 `ANTIFLOOD_PORT=8010 python -m antiflood.api`로 다른 포트를 씁니다. `Launch.cmd`는 8000번만 씁니다 |
