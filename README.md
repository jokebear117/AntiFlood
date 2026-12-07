# AntiFlood

## 프로젝트 주제

대규모 시공간 강우 데이터가 지속적으로 유입되는 상황에서, 입력에 의해 변화하는 서울 전역의 침수 상태를 제한된 계산 자원으로 얼마나 빠르게 갱신 가능한가?

## 프로젝트 동기

도시 침수는 비가 많이 온 곳에서만 생기지 않습니다. 물은 지형을 따라 이동하고, 배수가 느린 곳에 모이면 비가 그친 뒤에도 남습니다. 다음 강우가 들어왔을 때 침수 상태를 계산하려면 직전까지 쌓인 물을 이어서 계산해야 합니다.

서울 기본 계산 영역에는 유효한 30m 격자가 837,154개 있습니다. 강우는 10분 단위로 들어오지만 물의 흐름을 계산하는 시간 간격은 더 짧습니다. 매 단계에서 전체 격자의 유출량을 계산하면, 비와 고인 물이 일부에만 있는 경우에도 계산량이 크게 줄지 않습니다. AntiFlood는 새 강우를 순서대로 처리하면서 현재 상태를 갱신하고, 유출량이 0으로 확정된 영역에서 계산을 줄입니다. [데이터 특성과 대표 강우 사건](docs/RESEARCH.md#2-데이터-특성)

## 빅데이터 알고리즘의 적용

**물리 계산.** Fair Reference는 매 단계에서 모든 유효 격자의 유출을 계산합니다. Optimized는 같은 WCA2Dv1 커널과 공통 시간 간격을 사용하면서, 강우와 배수를 반영한 직후 기본 16×16 Block에 수심 1mm 이상인 셀이 있는지 확인합니다. 해당 셀이 하나도 없으면 커널 정의에 따라 Block에서 나가는 물은 0이므로 유출 계산을 건너뜁니다. 이웃 Block에서 들어오는 물은 경계 셀에 반영합니다. 강우와 배수는 전체 격자에서 갱신하므로 물리 계산은 단계당 O(N)을 유지합니다. N은 유효 격자 수입니다. [유출 생략과 경계 처리](docs/ARCHITECTURE.md#original-reference-fair-reference-optimized)

**스트림 분석.** 강의에서 다룬 Sliding Window는 관측소의 최근 60분 강우와 셀별 최근 침수 빈도를 계산하는 데 쓰입니다. Decaying Window는 오래된 강우에 낮은 가중치를 주어 최근 강우를 화면에 요약합니다. Exact Bit Buffer는 이동 구간을 정확히 계산하기 위한 구현입니다. 최근 24시간의 10분 구간마다 셀별 수심이 5cm 이상인지 1비트로 기록하고, 새 구간을 더하고 지난 구간을 빼면서 6시간, 12시간, 24시간의 빈도를 갱신합니다. 이 버퍼에서는 수심 크기와 24시간 이전 이력을 버립니다. 별도로 저장하는 수심은 기본 10분 간격이며 저장 시각 사이의 수심은 직접 조회할 수 없습니다. Zero-flow Block Skipping과 단일 머신의 OpenMP 병렬화는 물리 엔진의 구현 기법입니다. [침수 빈도 계산과 후보 비교](docs/RESEARCH.md#36-최근-침수-빈도-exact-bit-buffer)

동결 강우로 서울 전역을 계산한 OpenMP 실험에서 같은 8스레드로 두 방식을 각각 세 번 실행했습니다. 아래 수치는 물리 계산 시간의 중앙값입니다. 저장과 TCP 송수신 시간은 별도로 기록했습니다. [실험 조건과 원시 기록](docs/RESEARCH.md#61-동결-입력의-openmp-실험)

| 강우 조건 | Fair Reference | Optimized | 물리 계산 시간 단축 |
| --- | ---: | ---: | ---: |
| 극한 호우 | 60.78초 | 43.96초 | 27.7% |
| 국지성 호우 | 9.21초 | 1.77초 | 80.8% |
| 무강우 | 3.40초 | 0.74초 | 78.4% |

국지성 호우의 활성 Block 비율은 계산 단계로 가중해 2.7%였고, 극한 호우에서는 37.7%였습니다. 건너뛸 Block이 많을수록 시간 차이가 컸습니다. 모든 Block이 활성인 별도 합성 검사에서는 판정 비용이 더해져 Optimized가 Fair Reference보다 약 13% 느렸습니다. 서울 극한 호우를 대조한 별도 실행에서는 Original Reference, Fair Reference, Optimized의 저장 수심 150개와 사건 최대 수심이 비트 단위로 일치했습니다. 이 검사는 세 모드의 수치 일치를 확인한 것으로, 관측 수심에 대한 예측 정확도는 검증 범위 밖입니다. [수치 일치와 검증 범위](docs/VALIDATION.md#1-물리-계산의-수치-일치) [합성 검사](docs/RESEARCH.md#41-현재-입력-fair-reference-비교)

**과학 데이터 저장.** 완료된 실행의 수심은 NetCDF4에 시간, 격자 좌표와 함께 저장할 수 있습니다. HDF5의 Chunking과 zlib 무손실 압축을 사용합니다. 국지성 호우 완료 실행 한 건에서 32개 프레임과 사건 최대 수심이 원본과 바이트 단위로 일치했습니다. 같은 격자 변수의 저장 공간은 약 36% 줄었고, 대표 전체 프레임을 읽는 데는 더 오래 걸렸습니다. [저장 비교](docs/RESEARCH.md#412-완료-실행의-netcdf4-저장) [조회 검증](docs/VALIDATION.md#8-netcdf4-저장과-조회-검증)

## 시스템 아키텍처

![AntiFlood 시스템 아키텍처](docs/figures/architecture.png)

준비 단계에서 2022년 서울시 관측소 47곳의 강우를 10분 배열로 변환합니다. Producer는 과거 강우를 TCP로 재생하고, Consumer는 순번과 입력을 검증한 뒤 C++ 엔진에서 직전 수심을 이어 계산합니다. 필요한 강우값이 미확정이면 직전 상태를 저장하고 멈춥니다. 수신기는 수심, 실행 지표와 체크포인트를 로컬에 기록합니다.

FastAPI는 저장 결과를 읽어 MapLibre 대시보드에 보냅니다. 완료 실행에서는 유효한 NetCDF4 파일을 읽고, 파일이 없거나 사용할 수 없으면 기존 NPZ/NPY로 읽습니다. 물리 계산은 30m 격자, 유출 생략 판단은 16×16 Block, 지도 표시와 지점 조회는 100m Tile을 사용합니다. 지도에서 시간에 따른 수심과 엔진 간 차이를 열고, 자치구와 행정동 통계를 내보낼 수 있습니다. 선택 기능인 Solar는 질문을 분석 계획으로 바꾸고, Python이 저장 결과와 실험 기록에서 계산한 수치를 해석합니다. [시스템 상세](docs/ARCHITECTURE.md)

## 리파지토리 구조

```text
AntiFlood/
├── Dataset/                 # 동결 지형과 정적 입력, 데이터 출처
├── dataset-audit/           # 동결 입력의 해시와 검증 자료
├── engine/                  # C++ WCA2D 엔진과 OpenMP 빌드
├── src/antiflood/           # 전처리, TCP 송수신, NetCDF4, API, 분석
├── web/                     # 지도 대시보드
├── scripts/                 # 실행과 실험 재현
├── docs/
│   ├── ARCHITECTURE.md      # 구성과 데이터 흐름
│   ├── RESEARCH.md          # 연구 방법과 공개 실험 결과
│   ├── VALIDATION.md        # 수치 일치와 동작 검증
│   ├── RUNNING.md           # 설치, 실행, 결과 조회
│   ├── figures/             # 아키텍처와 연구 그림
│   └── results/             # 실험 원시 기록과 집계
├── outputs/                 # 로컬 실행 결과와 로그
├── EXPERIMENT_WINDOWS.json  # 대표 강우 기간
├── Launch.cmd               # Windows 실행기
└── pyproject.toml            # Python 의존성
```

## 설치 및 실행

Linux 또는 Windows의 WSL Ubuntu에서 Python 3.11 이상, CMake 3.20 이상, OpenMP를 지원하는 C++ 컴파일러가 필요합니다. 지도는 WebGL 2를 지원하는 브라우저에서 엽니다. 아래 명령은 Ubuntu 24.04 기준입니다.

```bash
sudo apt update
sudo apt install git g++ cmake make python3 python3-venv ca-certificates
git clone https://github.com/jokebear117/AntiFlood.git
cd AntiFlood

python3 -m venv ~/.venvs/antiflood
source ~/.venvs/antiflood/bin/activate
python -m pip install -e .
python -m antiflood.prepare

cmake -S engine -B build/engine-linux -DCMAKE_BUILD_TYPE=Release
cmake --build build/engine-linux
python -m antiflood.api
```

지형 타일과 기본 정적 입력은 저장소에 들어 있습니다. 준비 명령은 서울시 강우와 관측소, 펌프장 위치, 비교용 침수흔적도, 행정동 원본과 MapLibre 파일을 내려받고 동결 강우 배열을 만듭니다. [데이터 출처, 이용 조건과 수동 다운로드](Dataset/README.md)

[로컬 대시보드](http://127.0.0.1:8000)를 열고 **New simulation**에서 지역과 강우 기간을 고른 뒤 **Run simulation**을 누릅니다. 같은 입력으로 두 모드를 비교하려면 계산 방식에서 **Fair Reference and Optimized**를 고릅니다. Windows에서는 최초 준비를 마친 뒤 기본 WSL 배포판과 같은 가상환경을 쓰는 `Launch.cmd`로도 열 수 있습니다. 분석 질문에 Solar를 사용하려면 `.env.example`을 `.env`로 복사해 `UPSTAGE_API_KEY`를 설정합니다. [설정과 대시보드 기능](docs/RUNNING.md)

완료 실행을 변환하는 방법은 실행 문서에 있습니다. [NetCDF4 변환과 조회](docs/RUNNING.md#완료-실행을-netcdf4로-저장)

`python scripts/check-frozen-inputs.py`로 동결 입력을 확인하고, `python scripts/stream-experiment.py fair-pilot extreme`으로 극한 호우 세 모드를 대조할 수 있습니다. OpenMP 반복 측정과 공개 원시 기록의 집계 절차는 연구 기록에 있습니다. [실험 재현 명령](docs/RESEARCH.md#8-재현) [공개 결과 폴더](docs/RESEARCH.md#81-공개-결과-폴더) [OpenMP 집계](docs/results/openmp/summary.json)
