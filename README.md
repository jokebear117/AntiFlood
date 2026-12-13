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

BFR 혼합 격자는 극한강우 침수 영역에서 기준 대비 평균 Jaccard 0.967을 기록했다. 같은 실행에서 엔진 시간은 1.1% 길어 기본 모델을 균일 30m로 유지했다. 이 비교는 두 모형의 일치도를 보여 준다. [알고리즘과 정보 손실](docs/ALGORITHMS.md), [측정 조건과 결과](docs/RESULTS.md)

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

Windows 11의 WSL2 Ubuntu 24.04에서 확인했다. Python 3.11 이상과 WebGL 2 브라우저가 필요하다. v1.0.0은 API 키 없이 실행할 수 있다. **GitHub에는 동결 모델과 강우 배열이 없다.** [데이터 이용 조건](Dataset/README.md)을 확인한 뒤 프로젝트 제공자에게 수업 평가용 `AntiFlood_Dataset.zip`(4.57GiB)과 선택 자료 `AntiFlood_Replay.zip`(2.80GiB)을 요청한다. [Google Drive의 부분 자료](https://drive.google.com/drive/folders/1rJ0fEQGB8H2TuwAfn_cXLvR4EaDeCbot)는 접근 권한이 필요하며 정적 모델을 포함하지 않는다.

```bash
sudo apt update
sudo apt install build-essential git ca-certificates patch python3 python3-venv \
  gfortran autoconf automake libtool m4 pkg-config libnetcdf-dev libnetcdff-dev
git clone --branch v1.0.0 https://github.com/jokebear117/AntiFlood.git ~/AntiFlood
cd ~/AntiFlood
```

두 ZIP은 위에서 복제한 `~/AntiFlood/`에서 푼다. 각각 `Dataset/`과 `outputs/runs/final_extreme/`이 생긴다. [체크섬 확인과 압축 해제 명령](docs/RUNNING.md#1-환경과-입력-준비)을 참고한다. 통합본 `AntiFlood_v1.0.0_Code_Data.zip`을 받았다면 복제와 개별 ZIP 해제를 건너뛰고, 압축을 풀어 생긴 `AntiFlood/`에서 아래 명령을 실행한다.

```bash
bash scripts/build-sfincs.sh
python3 -m venv ~/.venvs/antiflood
source ~/.venvs/antiflood/bin/activate
python -m pip install -e .
python -c "from antiflood.prepare import prepare_maplibre; prepare_maplibre()"
python scripts/check-frozen-inputs.py
python -m antiflood.api
```

[대시보드](http://127.0.0.1:8000/)에서 Simulation의 Run을 누른다. [설치와 실행 안내](docs/RUNNING.md)에 저장 공간, 환경 설정, Replay와 Model 사용법, 실험 재현 명령을 정리했다.
