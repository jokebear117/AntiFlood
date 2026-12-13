# AntiFlood

## 프로젝트 주제

대규모 시공간 강우 데이터가 지속적으로 유입되는 상황에서, 입력에 의해 변화하는 서울 전역의 침수 상태를 제한된 계산 자원으로 얼마나 빠르게 갱신 가능한가?

## 프로젝트 동기

서울에 같은 양의 비가 내려도 지형과 배수 조건에 따라 물이 고이는 곳이 달라진다. 10분마다 강우가 들어오면 이전에 남은 물까지 고려해 흐름을 계산해야 한다. 어느 동에서 침수가 확대됐는지 확인하려고 매번 과거 지도를 모두 읽으면 사건이 길어질수록 분석 시간이 늘어난다.

AntiFlood는 서울시 관측소 47곳의 2022년 강우를 순서대로 재생한다. SFINCS가 한 구간을 계산할 때마다 새 프레임과 직전 상태를 이용해 426개 행정동의 침수 변화를 갱신한다.

600초 안에 결과를 게시하는지 측정했다. 수심 계산에서는 30m와 60m를 섞어 엔진 시간을 줄일 수 있는지 살폈고, 스트림 분석에서는 같은 프레임을 처리할 때 지연, 프레임 접근 횟수, 유지 상태와 결과가 어떻게 달라지는지 비교했다.

## 빅데이터 알고리즘의 적용

| 개념 | 강의와 교재 | 적용과 효과 | 한계 |
| --- | --- | --- | --- |
| 공간 제약 계층적 병합 | 7주차, BFR 요약 통계량 | 비슷한 30m 형제 셀을 보호 조건에 따라 60m로 한 번 병합한 실험이다. | 병합 구역 내부의 수면 경사와 유량을 복원할 수 없다. |
| 데이터 스트림 | 4주차, MMDS §4.1.1 | TCP 수신 큐에 최대 네 구간만 보관한다. | 계산이 늦으면 송신도 기다린다. |
| 키 기반 공간 집계 | 2주차, MMDS §2.2.2, §2.3.8 | 셀 637,101개를 행정동별로 묶어 면적과 수심을 구한다. | 동 안의 위치 차이는 요약에서 사라진다. |
| 슬라이딩 윈도우 | 4주차, MMDS §4.1.3~§4.1.4 | 최근 30분과 60분 강우를 갱신한다. | 한 시간보다 오래된 값은 별도로 읽어야 한다. |
| 증분 집계 | 4주차 스트림 요약의 응용 | 새 프레임 한 개로 누적 강우와 최대 수심을 갱신한다. | 누적값에서 과거 순서를 복원할 수 없다. |
| Jaccard 유사도 | 3주차, MMDS §3.1.1 | 연속한 두 침수 분포가 얼마나 겹치는지 비교한다. | 수심 변화의 크기는 알 수 없다. |
| 상시 질의 | 4주차, MMDS §4.1.3 | 침수 급증 등 조건을 만족하면 이벤트를 기록한다. | 임계값보다 작은 변화는 빠진다. |
| 감쇠 윈도우와 LLM 도구 조회 | 4주차 MMDS §4.7, 2주차 에이전트 | 변화가 있을 때만 요약을 Solar에 보내고, Solar가 후보 동의 상세 정보를 도구로 조회한 뒤 분석 유형을 고른다. | 문장은 프로그램이 만들며 Solar의 선택이 가장 중요한 변화인지는 검증하지 못한다. |

극한강우 294구간을 노트북 한 대에서 재생했을 때 균일 30m 모델의 큐 인출부터 서버 게시까지 평균 **4.183초**, 송신부터 게시까지 평균 **59.612초**가 걸렸다. 증분 집계는 구간 요약표와 같은 이벤트 1,286건을 감지했고, 프레임 접근은 587회에서 294회로 줄었다. 유지 상태는 715,914바이트로 요약표보다 82.1% 작았다.

증분 집계와 구간 요약표의 수심, 침수 면적, Jaccard는 일치했고 윈도우 강우의 최대 절대 차이는 5.69×10⁻¹⁴mm였다.

물리 보호 조건만 적용한 단순 병합은 세 사건에서 엔진 시간을 21.0~23.1% 줄였지만, 수심과 침수 영역이 균일 30m 기준 결과에서 더 크게 벗어났다. BFR 요약 통계량을 적용한 혼합 격자는 극한강우에서 기준 침수 영역과 평균 Jaccard 0.967을 기록했다. 엔진 시간 변화는 극한강우에서 1.1% 증가, 국지성 강우와 무강우에서 각각 1.4%, 0.1% 감소였다. 일관된 속도 이점이 확인되지 않아 기본 모델은 균일 30m로 유지했다. 수심과 침수 영역의 비교 기준은 균일 30m 모의 결과이며 실제 침수 관측의 검증 범위는 결과 문서에 정리했다. [알고리즘과 정보 손실](docs/ALGORITHMS.md), [측정 조건과 결과](docs/RESULTS.md)

## 시스템 아키텍처

![AntiFlood 강우 처리, 물리 계산, 증분 분석과 대시보드](docs/figures/architecture.png)

AntiFlood가 30m 격자에서 강우 유출을 계산하고 외부 엔진 SFINCS가 지표수 흐름을 푼다. 혼합 격자 실험에서는 유출을 엔진 셀별로 합치고, 수면을 공통 30m 격자로 돌려놓은 뒤 기존 지도와 행정동 분석에 전달한다. 배수능력은 시설 자료로 추정했고 실제 하수관망은 모의하지 않았다. [시스템 구조와 데이터 흐름](docs/ARCHITECTURE.md)

## 리포지토리 구조

| 경로 | 역할 |
| --- | --- |
| [src/antiflood/](src/antiflood/) | 강우 송수신, SFINCS 연결, 분석과 FastAPI |
| [engine/sfincs/](engine/sfincs/) | 엔진 버전과 시간 경계 패치 |
| [web/](web/) | MapLibre 대시보드 |
| [scripts/](scripts/) | 빌드, 입력 검사와 수심 및 분석 비교 |
| [Dataset/](Dataset/README.md) | 입력 목록, 출처와 이용 조건 |
| [docs/](docs/) | 설치, 구조, 알고리즘과 측정 결과 |

## 설치 및 실행

지원 환경은 Windows의 WSL2 Ubuntu 24.04다. Windows 11의 WSL2 Ubuntu 24.04.5와 Python 3.12.3으로 확인했다. Python 3.11 이상과 WebGL 2 브라우저가 필요하며, WSL 메모리 8GiB와 여유 디스크 20GiB 이상을 권장한다. 기본 시뮬레이션과 침수 분석에는 API 키가 필요 없다.

Ubuntu 터미널에서 Git을 설치하고 소스를 복제한다. `release_commit`에 제공받은 제출 커밋을 넣는다.

```bash
sudo apt update
sudo apt install git ca-certificates
git clone https://github.com/jokebear117/AntiFlood.git ~/AntiFlood
cd ~/AntiFlood
release_commit='전달받은-커밋-ID'
git checkout --detach "$release_commit"
```

**Google Drive 데이터셋 링크** (공유 준비 후 제출자가 이 문구를 링크로 교체)

받은 `AntiFlood_Dataset/`의 `raw/`와 `processed/`를 복제본의 `Dataset/`에 합친다. `data_dir`는 다운로드한 폴더의 실제 WSL 경로로 바꾼다. Windows에 저장했다면 `/mnt/c/` 아래 경로를 사용한다. [데이터 구성과 이용 조건](Dataset/README.md)

```bash
data_dir="$HOME/Downloads/AntiFlood_Dataset"
cp -a --update=none "$data_dir/raw" "$data_dir/processed" Dataset/
```

`Dataset/processed/sfincs_v2/` 바로 아래에 `seoul_final/`과 `spatial_model/`이 있어야 한다. 같은 터미널에서 시스템 패키지와 SFINCS, Python 의존성을 설치한다.

```bash
sudo apt install build-essential patch python3 python3-venv \
  gfortran autoconf automake libtool m4 pkg-config libnetcdf-dev libnetcdff-dev
export SFINCS_ROOT="$PWD/outputs/engine"
export SFINCS_LIBRARY="$SFINCS_ROOT/install/lib/libsfincs.so"
test -f "$SFINCS_LIBRARY" || bash scripts/build-sfincs.sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -c "from antiflood.prepare import prepare_maplibre; prepare_maplibre()"
python scripts/check-frozen-inputs.py
python -m antiflood.api
```

입력 검사가 `Frozen inputs OK`를 출력하면 [대시보드](http://127.0.0.1:8000/)의 Simulation에서 Extreme rain을 선택하고 Run을 누른다. 첫 구간이 게시되면 지도와 강우 및 침수 요약이 갱신된다. Pause, Resume, Stop은 구간 경계에서 확인할 수 있다.

같은 컴퓨터의 분리된 WSL 복제본에서 새로 빌드한 SFINCS와 전달 데이터로 실행했다. API 키 없이 브라우저의 침수 지도와 실행 제어를 확인했고, 관측 강우가 들어올 때 API의 행정동 분석도 갱신됐다. [검증 범위, 설치 오류 해결과 실험 재현](docs/RUNNING.md)
