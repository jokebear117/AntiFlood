# 설치와 실행

저장소를 복제하거나 GitHub에서 받은 소스 ZIP을 풀고 최상위 README가 있는 폴더에서 시작한다. [연구보고서 PDF](REPORT.pdf)와 [오프라인 HTML](REPORT.html)은 별도 설치 없이 열 수 있다. 아래 명령은 저장한 측정값으로 주요 표를 다시 계산한다. Windows에서는 `python3`을 `py -3`으로 바꾼다.

```bash
python3 -I -S scripts/check-study.py
```

두 실행에서 각각 294구간 모두 기한을 지켰는지, 개선본의 최장 지연이 184.465초인지 확인한다. 신규 면적이 2만m² 이상인 1,656건 중 순증가로 놓친 116건과 다섯 가지 집계 방법의 시간도 출력된다. 총면적이 늘지 않아 가려진 동을 고른 횟수는 11시점 중 기존 Solar 0번, 근거를 붙인 Solar 이름순 8번과 역순 11번이다. 외부 패키지, SFINCS, API 키와 별도 자료 없이 실행할 수 있다. `--csv trial-means.csv`를 붙이면 새 파일에 회차별 평균 15행을 쓴다. 새로 측정하려면 [5절](#5-동결-입력에서-실험-재현)을 따른다.

| 목적 | 시작할 곳 | 필요한 자료 |
| --- | --- | --- |
| 주요 수치 검산 | 위 명령과 [판정 재계산](#신규-침수와-알림-검산) | 제출 소스와 Python 3.11 이상 |
| 대표 화면 확인 | [대표 Replay 열기](#대표-replay-열기) | 설치 환경, 동결 입력, 별도 전달한 전체 Replay |
| Solar 후보와 선택 검산 | [온라인 에이전트 확인](#온라인-에이전트-확인) | Python 분석 환경, 동별 분석 두 파일 |
| 기본 모델 실행 | [환경과 입력](#1-환경과-입력-준비) → [설치](#3-sfincs와-python-설치) → [서버](#4-서버와-대시보드) | 사용 권한이 있는 동결 입력, SFINCS |
| 실험 1. 격자 병합 | [세 격자](#30m60m-비교-실험), [H1](#h1-선별과-건조-지형-진단) | 모델 제작 환경과 동결 입력 |
| 실험 2. 증분 집계 | [프레임 비교](#극한강우-실행과-분석-비교), [순증가 대조](#동별-요약과-브리핑) | 저장 프레임 또는 동별 분석 두 파일 |
| 실험 3. 계산 생략 | [게시 시간](#준비-12구간의-게시-시간-비교), [침수 판정](#30m60m-비교-실험), [브리핑](#장기-브리핑-조회-비교) | 비교할 소스와 실행별 입력 |
| 실험 4. 입력 빈도 | [이력 기반 모의](#저장된-게시-시간-검산), [TCP 실행](#tcp-지연과-직접-입력-결과-비교) | 모의 계산은 저장소의 기록만 사용 |

## 1. 환경과 입력 준비

Windows 11의 WSL2 Ubuntu 24.04.5에서 확인했다. 명령은 Ubuntu 터미널에서 실행한다. Python 3.11 이상과 WebGL 2를 지원하는 브라우저가 필요하다. 다른 OS나 다른 컴퓨터에서는 확인하지 않았다.

- CPU는 OpenMP를 지원해야 한다. SFINCS는 기본 8스레드이며 1~12개로 설정할 수 있다. 최소 코어 수는 측정하지 않았다.
- WSL 메모리는 8GiB 이상을 권장한다. [측정한 메모리](RESULTS.md)를 고려한 권장치다.
- 전달 데이터 폴더는 약 4.54GiB다. 전체 사건 한 번에 약 8GB의 출력이 추가될 수 있다. 기본 설치와 짧은 실행에 20GiB 이상을 권장한다. 세 모델의 전체 비교 실험에는 추가 공간이 필요하다.

[필수 데이터와 전달 조건](../Dataset/README.md)을 확인한다. 공개 저장소에는 동결 모델과 대표 Replay가 없다. 계산 권한이 있는 사용자는 별도로 받은 `AntiFlood_Dataset.zip`을 풀고 `raw/`와 `processed/`가 들어 있는 폴더를 준비한다.

아직 저장소가 없다면 아래 명령으로 최종 제출 태그를 복제한다. 이미 소스를 받았다면 복제를 건너뛴다. 입력 없이 저장된 결과만 검산하려면 [2절](#2-저장된-결과로-오프라인-검증)로 이동한다. 과거 버전과 실행을 비교하는 명령에는 Git 이력이 있는 복제본이 필요하다.

```bash
git clone --branch v2.0.0 https://github.com/jokebear117/AntiFlood.git
cd AntiFlood
```

아래 `data_dir`을 동결 입력의 압축을 푼 경로로 바꾼다.

```bash
data_dir="$HOME/Downloads/AntiFlood_Dataset"
cp -a --update=none "$data_dir/raw" "$data_dir/processed" Dataset/
```

이 명령은 두 폴더를 합치면서 Git에 있는 경계 파일을 유지한다. 검증에는 Git의 매니페스트를 사용한다. `Dataset/processed/sfincs_v2/` 바로 아래에 `seoul_final/`과 `spatial_model/`이 있어야 한다. 전달 폴더에는 Replay가 없다. Simulation에서 사건을 끝까지 계산하면 Replay 탭에서 조회할 수 있다.

## 2. 저장된 결과로 오프라인 검증

### 신규 침수와 알림 검산

Python 3.11 이상만 있으면 다음 명령으로 [면적 기준별 결과](RESULTS.md#기준을-바꾸거나-첫-알림만-본다면)를 검산할 수 있다.

```bash
python3 scripts/check-area-results.py
```

[구간별 기록](results/sfincs-v2/review-area-intervals.ndjson)은 본 사건의 모든 시각을 담고 있다. `new_receded_m2`에는 10분 동안 1만m² 이상 새로 잠긴 동의 코드와 두 면적을 순서대로 기록했다. 첫 번째는 신규 침수, 두 번째는 물이 빠진 면적이다. 두 값의 차이는 첫 번째 값보다 클 수 없어 다른 동은 세 기준 중 어느 것도 넘을 수 없다.

검산 프로그램은 같은 동에서 직전에 기준을 충족한 시각과의 간격으로 재알림을 계산한다. 원래 분석에서는 조건 미달이 이어진 횟수를 센다. 세 기준의 충족 건수, 누락, 공통 알림과 첫 알림 지연이 [저장된 집계](results/sfincs-v2/review-area.json)와 다르면 중단한다. 이 기록으로는 1만m² 미만의 변화나 수심 분포를 복원할 수 없다.

동별 분석 파일이 있다면 `--run outputs/runs/final_extreme`을 붙여 원본에서도 같은 기록이 나오는지 확인한다. 그 뒤에 `--export outputs/changes.ndjson`을 붙이면 새 파일에 검산용 기록을 만든다.

### 분석 환경 설치

저장소 루트에서 Python 가상환경을 만든다. [3절](#3-sfincs와-python-설치)에서 이미 의존성을 설치했다면 해당 가상환경을 활성화하고 필요한 검산 항목으로 이동한다. 패키지를 처음 설치할 때는 인터넷이 필요하다.

```bash
sudo apt install python3 python3-venv
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

### 저장된 게시 시간 검산

Python과 NumPy만 있으면 다음 명령으로 [기존 게시 시간 표](RESULTS.md#강우-스트림-처리-성능)와 [대시보드 실행](RESULTS.md#대시보드에서-시작한-전체-실행), [WSL 전후 비교](RESULTS.md#같은-환경에서-제출본과-개선본-비교)를 검산할 수 있다. 엔진과 입력 자료, ZIP은 사용하지 않는다.

```bash
python scripts/stream-latency.py eval-extreme-reference --archive --periods 600 10 6
python scripts/stream-latency.py eval-extreme-mixed --archive
python scripts/stream-latency.py stream_extreme_20261213 --archive --periods 600 10 6
python scripts/stream-latency.py review-extreme --archive --periods 600 10 6
python scripts/stream-latency.py wsl-frozen --archive --periods 600 10 6
python scripts/stream-latency.py wsl-revised --archive --periods 600 10 6
```

개선본의 시간 그래프는 `python scripts/stream-latency.py wsl-revised --archive --figure event-check.svg`로 새 파일에 만든다. 본 사건 150구간의 엔진 시간과 인출부터 게시까지의 시간을 사용한다. 연구 리뷰의 막대 길이는 각 표에 사용한 [분석 갱신 시간](results/sfincs-v2/review-controls.json)의 평균과 [침수흔적](results/sfincs-v2/review-footprints.json)의 겹침 셀 수를 분모에 맞춰 환산한 값이다.

`--archive`는 저장소의 구간별 기록을 읽어 줄바꿈을 LF로 맞춘 뒤 기존 SHA-256을 확인한다. 순번과 시각, 기존 지연 집계와 600초 초과 건수가 맞지 않으면 중단한다. `phases.event`는 준비 구간을 뺀 실측값이다. `simulated_fifo`는 기록한 처리 시간을 지정한 입력 간격에 적용한 모의 결과다. 새로운 TCP 실행과 직접 입력의 대조는 [5절](#tcp-지연과-직접-입력-결과-비교)에서 한다. 프로젝트 의존성을 설치한 뒤 `python scripts/check-stream-results.py`로 누락, 중복, 입력 불일치와 대기 시간 계산을 검사할 수 있다.

두 기록의 모의 대기열과 상류 대기 수는 다음 명령으로 확인한다. [저장한 처리 시간](optimization/service.json)과 [모의 결과](optimization/periods.json)의 `sha256`은 원본 `stream.ndjson`의 해시다.

```bash
python scripts/queue-flowcost.py docs/optimization/service.json
```

아래 계산은 저장소의 [짧은 TCP 실행 기록](results/sfincs-v2/stream-short-pairs.ndjson), [침수 판정](results/sfincs-v2/wet-pixels.json), [증분 분석](results/sfincs-v2/final-workplan-analysis.json), [조회 시간](results/sfincs-v2/briefing-lookup.txt)을 각각 읽는다. 원본에 기록한 정밀도로 계산하며 새 성능 실험을 실행하지 않는다.

```bash
python - <<'PY'
import json
from pathlib import Path
from statistics import mean
root = Path("docs/results/sfincs-v2")
rows = [json.loads(line) for line in (root / "stream-short-pairs.ndjson").read_bytes().splitlines()]
assert len(rows) == 48
for name in ("base3", "current1", "current2", "base2"):
    assert [r["seq"] for r in rows if r["run"] == name] == list(range(12))
def service(prefix):
    return mean(r["published_at"] - r["dequeued_at"] for r in rows if r["run"].startswith(prefix))
def reduction(label, old, new):
    print(label, round(100 * (1 - new / old), 1), "%")
reduction("TCP", service("base"), service("current"))
times = json.loads((root / "wet-pixels.json").read_bytes())[0]["mean_ms"]
reduction("Extreme pixels", times["dense"], times["filtered"])
a = json.loads((root / "final-workplan-analysis.json").read_bytes())
table, incremental = a["baseline_b"], a["optimized"]
reduction("state", table["table_bytes_at_end"], incremental["state_bytes"])
reduction("frames", table["frames_read"], incremental["frames_read"])
record = (root / "briefing-lookup.txt").read_text().splitlines()[1]
reduction("briefing", *json.loads(record.split("medians ")[1].split(" samples")[0]))
PY
```

### 동별 요약과 브리핑

별도로 받은 `AntiFlood_Briefing_Replay.zip`의 실제 경로를 `archive`에 지정한다. ZIP에는 대표 SFINCS 실행 `final_extreme`의 294구간 동별 요약 `analysis.ndjson`과 동 코드 및 분석 설정 `analysis-regions.json`이 원본 그대로 들어 있다.

```bash
archive="$HOME/Downloads/AntiFlood_Briefing_Replay.zip"
printf '%s  %s\n' 39c2aebc339623d64fff3645c9f0868bfc02c452d98cfd1da0178f1ffb01573c "$archive" | sha256sum -c -
briefing_run=$(mktemp -d)
python -m zipfile -e "$archive" "$briefing_run"
python scripts/compare-area-only.py "$briefing_run"
python scripts/check-briefing.py --run-dir "$briefing_run"
```

`compare-area-only.py`는 동별 순증가로 바꿨을 때 [놓치는 신규 침수](RESULTS.md#동별-면적만-남기면-무엇을-놓치는가)를 계산한다. 이 ZIP에는 이벤트 원본이 없으므로 `checked_against_events`는 거짓이다. 전체 실행 폴더를 지정하면 저장된 알림도 대조한다.

마지막 줄에 `All briefing checks passed`가 나오면 통과다. 검사는 실제 침수 분석을 읽고 Solar HTTP 응답을 테스트 응답으로 대체해 응답 형식, 근거 범위, 단일 제출, 실패 시 기본 분석, 응답 대기 중 후속 감지와 지도 시각 제한을 확인한다. 로그의 `injected internal fault`는 브리핑 작업이 오류 뒤에도 계속되는지 확인하기 위해 발생시킨다. 검사에는 엔진, 모델, 수심 프레임, API 키가 필요 없다. ZIP 없이 분석을 새로 만들려면 [5절의 극한강우 실행](#극한강우-실행과-분석-비교)을 사용한다.

### 온라인 에이전트 확인

위의 `briefing_run`을 그대로 사용한다. 다음 검사는 API를 호출하지 않는다. 같은 구간 뒤의 자료를 바꾸거나 없애도 모델 입력과 조회 결과가 같은지, 늦은 응답을 최신 자료로 확인한 뒤 다음 분석에 반영하는지 검사한다.

```bash
PYTHONPATH="$PWD/src" python scripts/check-solar-agent.py "$briefing_run"
```

실제 호출이 필요할 때만 `UPSTAGE_API_KEY`를 설정하고 명령 끝에 `--solar`를 붙인다. 동시 침수, 순증가 없는 신규 침수, 강우 감소 중 침수 확대가 처음 나타날 때만 분석한다. 한 시점에 조회와 선택을 합해 최대 두 번, 세 시점에 최대 여섯 번 과금될 수 있다. `--output` 뒤에 새 파일 경로를 지정하면 선택과 알림을 저장한다. 기존 파일은 덮어쓰지 않는다.

**신규 침수가 순변화에 가려진 11시점**은 다음 명령으로 확인한다. 같은 두 파일에서 매 시각의 지역, 조회 결과와 최종 선택을 다시 만들고 [저장 기록](results/sfincs-v2/solar-contrast.ndjson)과 대조한다. 저장된 도구 선택을 사용하므로 API 호출은 없다.

```bash
PYTHONPATH="$PWD/src" python scripts/check-solar-agent.py "$briefing_run" --contrast
PYTHONPATH="$PWD/src" python scripts/check-solar-agent.py "$briefing_run" --paired
```

첫 명령은 기존 방식이다. 각 행에 시각, 신규 면적 최대 후보, 조건 우선 후보, Solar 선택이 나온다. 두 논릿값은 순변화가 가린 동이 10분 신규 면적 후보에 들었는지와 그중 하나를 골랐는지를 나타낸다. 기존 11행은 모두 `True False`다.

두 번째 명령은 [이름순과 역순](results/sfincs-v2/solar-linked.ndjson)의 모델 입력 해시와 선택한 근거를 확인한다. 선택이 달라진 세 시점의 [원래 순서 재요청](results/sfincs-v2/solar-linked-repeat.ndjson)과 [대시보드 재분석](results/sfincs-v2/solar-linked-live.ndjson)의 세 선택 및 150시점 표시 내용도 확인한다. 마지막 줄의 `PASS`를 확인한다. 이 실험을 새로 할 때만 두 번째 명령에 `--solar --output 새파일.ndjson`을 추가한다. 11시점의 조회, 선택, 역순 선택에 최대 33회 과금되며 후속 재요청과 대시보드용 분석은 포함하지 않는다.

### Solar 세 사례 재현

아래 세 사례와 자연어 질의 다섯 건은 이전 구현의 실험 기록이다. 현재 자동 분석에서는 질문을 입력하지 않는다.

위에서 압축을 푼 `briefing_run`을 사용한다. [비교 스크립트](../scripts/compare-solar.py)는 이 두 입력 파일의 SHA-256을 확인하고 294구간을 시간순으로 읽는다. 77개 시점의 후보와 원본을 대조하고 세 시점의 요청을 복원한다. 저장된 응답으로 검증과 표시 결정을 재현한다. 출력의 시간과 사용량은 당시 기록이다. 기본 명령은 API 키와 인터넷이 필요 없다.

```bash
PYTHONPATH="$PWD/src" python scripts/compare-solar.py "$briefing_run"
```

마지막 `agent` 행에서 요청 3회, 입력 8,178토큰, 출력 690토큰이 나오고 15:20에는 전망 기각 사유가 한 건 남아야 한다. [측정 기록](results/sfincs-v2/solar-comparison.json)에서 `direct`는 최종 입력이다. 15:20은 추가 동이 없어서 같은 `agent` 응답을 사용한다. `http`에는 요청별 입력 해시, 함수 이름과 인수, 사용량이 있고 `accepted`에는 검증 뒤 결정이 있다. 최종 화면에 추가한 지역 숫자 설명은 프로그램이 동별 원본에서 채운다.

기존 세 버전은 [공개 비교 코드](../scripts/baselines/)에 있는 당시의 브리핑과 API 모듈을 사용한다. 아래 명령은 공개 커밋 `7a26633`의 소스를 임시 폴더에 풀고 각 버전의 두 파일을 덮어쓴다. 원래 실행 폴더와 현재 코드는 유지한다.

```bash
for pair in "original 9bb8ab0" "summary a9d55f6" "comparison 419519b"; do
  read -r stage rev <<< "$pair"
  snapshot=$(mktemp -d)
  git archive 7a26633 src | tar -x -C "$snapshot"
  cp -r "scripts/baselines/$rev/src/." "$snapshot/src/"
  PYTHONPATH="$snapshot/src" python scripts/compare-solar.py "$briefing_run" --stage "$stage"
done
```

`original`은 기존 세 방식, `summary`는 조회 전에도 근거를 알려 준 방식, `comparison`은 대표 동의 상세를 처음부터 보낸 경우와 필요할 때 조회한 경우를 대조한다. 응답을 새로 받으려면 해당 명령 끝에 `--llm "/새로운/경로/결과.json"`을 붙인다. 저장소 루트의 로컬 `.env`나 셸 환경에 `UPSTAGE_API_KEY`가 있어야 한다. 실제로 과금될 수 있으며 같은 모델과 온도에서도 선택과 응답 시간이 달라진다. 이미 있는 결과 파일은 덮어쓰지 않는다.

### 자연어 질의 다섯 건 재채점

[동별 요약과 브리핑](#동별-요약과-브리핑)에서 푼 두 파일과 저장된 Solar 응답을 사용한다. API 키와 물리 엔진은 필요 없다.

```bash
PYTHONPATH="$PWD/src" python scripts/check-solar-query.py "$briefing_run"
```

스크립트는 입력 파일과 Solar 요청 내용의 해시를 확인하고, 원본 열에서 별도로 계산한 값과 결과를 대조한다. 지도 시각 다음 줄을 읽으면 실패한다. `initial`은 첫 실측의 판정이고 `replay`는 보완한 경로의 재채점이다. 3번만 `False`에서 `True`로 바뀐다. `API_ms_sum`은 재사용한 요청별 지연의 합이다. [질문과 측정 범위](RESULTS.md#지도에서-자연어로-묻는-침수-분석)를 함께 확인한다.

## 3. SFINCS와 Python 설치

모든 명령을 저장소 루트에서 실행한다. `apt` 설치는 관리자 권한이 필요하고, 엔진 소스, Python 패키지, MapLibre를 받을 때 인터넷이 필요하다. 빌드 스크립트는 [Deltares 소스](https://github.com/Deltares/SFINCS/tree/9491715c5b384c77350bd5f262f1a9afb7f33040)의 커밋을 검사하고 [패치](../engine/sfincs/README.md)를 적용한다. 엔진과 가상환경을 현재 복제본 안에 설치한다.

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
```

빌드가 끝나면 `outputs/engine/install/lib/libsfincs.so`가 생긴다. MapLibre GL 6.19.0은 npm 배포 파일의 SHA-512를 확인하고 라이선스와 함께 `web/vendor/`에 설치한다. 마지막 명령은 설치 파일과 두 모델 디렉터리의 SHA-256을 검사한다. 정상 출력은 `Frozen inputs OK`다. 누락이나 불일치가 나오면 표시된 경로를 전달본과 대조한다.

새 환경에서 확인한 조합은 Python 3.12.3, FastAPI 0.168.0, NumPy 2.5.5, rasterio 1.5.2, netCDF4 1.7.5.1.post1, pyshp 3.1.14다. 경계 유량 적분에 `numpy.trapezoid`를 사용하므로 NumPy 2.0 이상이 필요하다. 설치 범위는 [pyproject.toml](../pyproject.toml)에 있다.

## 4. 서버와 대시보드

```bash
source .venv/bin/activate
export SFINCS_LIBRARY="$PWD/outputs/engine/install/lib/libsfincs.so"
python -m antiflood.api
```

[대시보드](http://127.0.0.1:8000/)와 [상태 확인](http://127.0.0.1:8000/api/health)을 연다. 정상 설치에서는 `engine_ready`, `data_ready`, `stream_ready`, `map_ready`가 참이다. 저장된 실행이 없으면 `replay_ready`는 거짓이다. 상태 확인은 파일 존재와 기본 입력을 검사하므로 실제 계산까지 확인하려면 아래의 짧은 실행을 사용한다.

시뮬레이션과 Replay에는 API 키가 필요 없다. 설정을 바꾸려면 [.env.example](../.env.example)을 루트의 `.env`로 복사한다. 실제 키는 Git에서 제외된 로컬 `.env`에만 저장한다. 서버는 `ANTIFLOOD_PORT`, `ANTIFLOOD_SFINCS_THREADS`, `ANTIFLOOD_OUTPUT`을 읽는다. 라이브 실행에서 Solar 상황 분석을 쓰려면 `UPSTAGE_API_KEY`를 넣고, 모델을 바꿀 때는 `UPSTAGE_MODEL`을 지정한다. 키가 없으면 감지한 변화와 프로그램이 사실에서 만든 기본 분석만 표시된다. 별도 설치 경로는 `SFINCS_LIBRARY`에 공유 라이브러리의 절대 경로를 지정한다. 명령행 실험에는 셸에서 직접 `export`한다. 예제는 기본 출력 경로를 사용한다.

| 탭 | 확인 방법 |
| --- | --- |
| Simulation | Extreme rain을 선택하고 **Run simulation**을 누른다. 준비 구간부터 계산한다. Pause와 Stop은 구간 경계에서 반영된다. 일시정지한 계산은 Resume으로 이어 간다. |
| Replay | [대표 기록](#대표-replay-열기)을 설치하거나 Simulation을 끝까지 실행한다. 지도 아래 시계를 누르거나 강우 그래프를 드래그해 시각을 고른다. 재생 버튼을 누르면 10분씩 진행한다. Peaks에서 저장된 사건의 지표별 최대 시각을 고른다. 브리핑에 표시한 조건부 추세는 강우 가정에 따른 규칙 분석이다. |
| Model | 지형, 강우 관측소와 하천 경계를 기본으로 표시한다. Replay에서 선택한 동의 경계는 동 이름 옆 **×**로 숨긴다. 지도에서 지점을 누른 뒤 토지 피복, 건물, 배수능력 등을 켜면 같은 좌표에서 값을 다시 읽는다. |

**지도와 통계 읽기.** Depth는 30m 셀 안에서 가장 깊은 곳의 모의 수심을 표시한다. 10 min change에서는 직전 10분 동안 새로 잠긴 부분이 있는 셀이 짙은 녹색, 물이 빠진 부분이 있는 셀이 회색이다. 동을 확대하면 주변 지역이 옅어지고 도로와 하천이 배경에 보인다. 면적은 건물과 상시 수면을 제외한 2.5m 지형 픽셀 중 수심이 5cm 이상인 곳만 합산한다. 색칠된 셀 전체가 잠긴 것으로 계산하면 면적을 과대평가한다.

Replay의 시간축에는 각 10분 동안 관측소에서 측정한 강우량 중 최댓값(mm)을 표시한다. 오른쪽 작은 지도는 모델에 입력한 강우 강도(mm/h)를 보여 준다. 지도에서 **Aa**를 누르면 지명을 숨기거나 다시 표시할 수 있다.

지도에서 지점을 누르면 해당 30m 셀의 중심이 속한 행정동의 통계가 열린다. 오른쪽 **Seoul** 목록에서 자치구별로 동을 골라도 된다. 동 이름 옆의 조준점은 선택한 동을 확대하고 **×**는 서울 전체로 돌아간다. 동별 막대는 최근 한 시간의 침수 면적을 10분 간격으로 보여 준다. 이전 기록이 부족한 구간은 순변화 대신 가로줄로 표시한다. 면적에 마우스를 올리면 반올림 전의 m² 값을 볼 수 있다.

Simulation에서 준비 구간이 끝나고 변화가 감지되면 분석이 시작된다. 키가 있으면 Upstage에 서울 요약, 대표 동, 직전 판단과 조회한 일부 지역의 수치를 보낸다. 분석 한 번에 최대 두 건의 API 요청이 과금되며, 전체 실행에서는 분석이 반복된다. 오른쪽 아래 브리핑을 펼치면 지도 시각에 맞는 근거가 나온다. **Solar 선택**은 Solar가 고른 지역에만 붙는다. Replay는 저장된 알림을 읽으므로 추가 요금이 없다.

터미널에서 시작한 서버는 Ctrl+C로 종료한다. Windows에서 `Launch.cmd`를 쓰려면 기본 WSL 배포판에서 먼저 설치한다. [시작 스크립트](../scripts/launch.sh)는 현재 복제본의 `src/`와 `.venv`를 우선 사용한다. 프로젝트 가상환경이 없으면 기존 `~/.venvs/antiflood`를 사용한다. 공유 라이브러리는 명시한 `SFINCS_LIBRARY`가 우선이고, 설정하지 않으면 복제본에 빌드한 파일, `~/sfincs/install/lib/libsfincs.so` 순으로 찾는다. 8000번 포트의 기존 서버를 재사용하므로 다른 복제본의 서버는 먼저 종료한다.

### 대표 Replay 열기

동결 입력과 설치 환경을 준비하고 별도로 받은 `AntiFlood_Replay.zip`을 사용한다. 대표 실행이 이미 있으면 압축 해제를 건너뛴다. 작은 `AntiFlood_Briefing_Replay.zip`에는 지도에 필요한 수면 자료가 없다.

```bash
(
  set -e
  archive="$HOME/Downloads/AntiFlood_Replay.zip"
  test ! -e outputs/runs/final_extreme
  printf '%s  %s\n' 38de2fd2b1809fdab057d75e18b57aca3367812fbb484bdfbb332f776bdf30ca "$archive" | sha256sum -c -
  python -m zipfile -e "$archive" .
)
```

서버에서 **Replay**를 열고 **Extreme rain**을 선택한다. 시계를 누르면 날짜와 시각을 직접 고를 수 있다. **Peaks**에서 서울 전체의 신규 침수 최대(17:50), 총 침수 최대(22:10), 물 빠짐 최대(13:30)와 관측소 강우 최대(20:40) 시점으로 이동할 수 있다. 아래 예시는 모두 2022년 8월 8일 한국 시각이다.

1. **21:30**에 **10 min change**를 누르고 오른쪽 **Seoul** 목록에서 [강남구 삼성1동](http://127.0.0.1:8000/?replay=final_extreme&at=2022-08-08T21:30&dong=1168058000&layer=change)을 선택한다. 10분간 21,018.75m²가 새로 잠겼고 20,618.75m²에서 물이 빠졌다. 순변화는 +400m²다. **Area details**에서 서울 전체의 신규 면적과 순증가가 각각 2만m² 이상인 동은 30곳과 27곳이다. 반복 억제 후 기록한 신규 침수 이벤트는 17건이다.
2. **22:10**으로 옮겨 오른쪽 아래 브리핑을 펼치고 [강남구 대치2동](http://127.0.0.1:8000/?replay=final_extreme&at=2022-08-08T22:10&dong=1168061000&layer=change)을 누른다. 지도가 대치2동으로 이동한다. 10분간 새로 잠긴 면적은 109,531.25m²이고 침수 면적은 108,931.25m² 늘었다. [강남구 역삼1동의 18시 변화](http://127.0.0.1:8000/?replay=final_extreme&at=2022-08-08T18:00&dong=1168064000&layer=change)도 같은 방식으로 볼 수 있다.
3. **13:50**에 **Solar 재분석**을 펼치고 **동대문구 용신동**을 누른다. [저장 기록](results/sfincs-v2/solar-linked-live.ndjson)에서 최근 10분간 서울의 침수 면적은 1,318,712.5m² 줄었는데 용신동은 49,850m² 늘었다. 대표 기록의 분석 파일과 동 코드 파일이 실험 입력과 일치할 때만 저장된 재분석을 연결한다. 실행 폴더에도 브리핑이 있으면 **Solar 재분석 보기**를 꺼서 해당 기록을 확인한다.
4. 동 이름 옆 **×**를 눌러 서울 전체로 돌아간다. 21시 10분의 **Net change**는 +450,450m²다. **Area details**를 열면 완충 구역까지 포함한 순변화(**With buffer**)는 −504,925m²다. 직전 구간이 없으면 전체 영역의 순변화는 표시하지 않는다.

## 5. 동결 입력에서 실험 재현

[3절](#3-sfincs와-python-설치)의 입력 검사가 통과하고 `.venv`와 `SFINCS_LIBRARY`가 설정된 상태에서 저장소 루트에서 실행한다. 실험은 새 복제본에서 실행한다. 기존 실행 폴더와 같은 ID는 거부한다. 같은 사건을 다시 계산하려면 새 ID나 별도 출력 경로(`--out-root`)를 쓴다. 아래 스크립트의 새 집계는 실행 폴더에 남는다. 저장소의 `docs/results/sfincs-v2/`에는 과거 실험 기록이 있다.

전체 실험에 앞서 TCP로 강우가 전달되는지 세 구간만 확인할 수 있다. 시작 시 정적 모델 사본을 만들므로 짧은 실행에도 디스크 공간이 필요하다.

```bash
python -m antiflood.sfincs_v2.rain_stream --window extreme --intervals 3
```

`intervals_completed`가 3이고 `outputs/runs/stream-*/`에 `stream.ndjson`과 `analysis.ndjson`이 생긴다. 세 구간은 준비 구간이므로 이벤트가 없는 것이 정상이다. `stopped`에는 `Interval limit reached.`가 남고 전체 지연 집계에서는 제외된다. 지도 게시도 확인하려면 위 명령에 `--display`를 붙인다.

### 극한강우 실행과 분석 비교

동결된 균일 30m 모델로 극한강우의 준비 144구간과 사건 150구간을 계산한다. 아래 명령이 완료되면 `outputs/runs/final_extreme/`에 `analysis.ndjson`, `analysis-regions.json`, `events.ndjson`, `forcing.ndjson`, `frames.nc`, `budgets.csv`, `run_manifest.json`이 생긴다. 매니페스트의 `intervals_completed`가 294인지 확인한 뒤 다음 단계로 넘어간다.

```bash
python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --window extreme --threads 8 --run-id final_extreme
```

아래 네 명령은 같은 실행 결과를 읽으며 API 키가 필요 없다. 첫 줄은 두 분석 파일로 브리핑 기능을 검사한다. 호출 정책 비교는 두 분석 파일에 더해 이벤트와 실행 매니페스트를 읽고 `briefing-policy.json`을 쓴다. Solar를 호출하지 않으므로 `llm`은 `null`이다. 세 번째 줄은 프로그램이 작성한 브리핑을 `briefing-structured.ndjson`에 저장하고 `briefing-replay.json`에 출처를 기록한다. 대시보드는 이 브리핑을 Replay에 표시한다. 이미 파생 브리핑이 있으면 기존 파일을 유지하고 중단한다. 마지막 줄은 동결 입력, `frames.nc`, 강제 입력 로그와 매니페스트를 읽어 세 분석 방법을 비교한다. 실행 폴더의 `stream-analysis.json`에서 `max_abs_difference`와 `events_identical_b`를 확인한다.

```bash
python scripts/check-briefing.py
python scripts/briefing-policy.py final_extreme
python scripts/briefing-replay.py final_extreme --program
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py final_extreme
```

분석 원본을 수정하지 않고 동별 침수 면적과 신규 침수 면적을 프레임에서 복원하려면 다음 명령을 쓴다. 첫 명령은 저장한 침수 비율로 온라인 면적을 확인하고, 저장한 수면고에 5cm 기준을 다시 적용했을 때의 차이를 따로 출력한다. 두 번째 명령은 픽셀 방식의 신규 침수 알림을 `events.ndjson`과 대조하고 동별 순증가만 사용한 결과와 비교한다.

```bash
python scripts/sfincs-stream-analysis.py final_extreme --verify-saved
python scripts/compare-area-only.py outputs/runs/final_extreme
```

무강우에서 같은 분석 방법을 비교하려면 먼저 별도 무강우 실행을 만든다.

```bash
python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --window dry --threads 8 --run-id direct_dry
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py direct_dry
```

### 개선본의 대조 실험

**직전 셀 보관, 증분 집계, 공간 합산 횟수**를 분리하려면 전체 대표 Replay를 준비한 뒤 아래 명령을 실행한다. [다섯 가지 방법](RESULTS.md#시간-이력과-공간-합산을-분리한-비교)을 세 번씩 실행한다. 처음 한 번 자료를 미리 읽고, 구간별 측정과 실행 환경, 입력 해시를 새 임시 폴더에 쓴다. 기록한 실험과 같은 조건을 맞추려면 WSL 파일시스템에 실행 자료를 둔다. 실행 이름 대신 절대 경로도 지정할 수 있다.

```bash
out=$(mktemp -d)
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py final_extreme --crossed > "$out/times.json" &&
  python -I -S scripts/check-study.py --controls "$out/times.json" --csv "$out/means.csv"
```

두 번째 명령에서 게시 시간, 지도, 알림과 Solar 선택은 제출 기록을 검산한다. 집계 방법의 시간과 배열 크기만 새 측정값으로 바뀐다. 시간은 장비와 저장 위치에 따라 달라진다.

아래 명령은 완주한 30m 극한강우 실행을 읽는다. 제출본의 `final_extreme`을 그대로 사용할 수 있다. 같은 자료를 새로 만들려면 [극한강우 실행](#극한강우-실행과-분석-비교)에서 사용하지 않은 실행 이름을 정하고 `run`에 그 이름을 넣는다. 결과는 표준 출력에만 쓴다. `--figure`를 추가할 때만 지정한 새 파일을 만든다.

```bash
run=final_extreme
directory="outputs/runs/$run"
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py "$run" --controls
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py "$run" --detail-cost
python scripts/compare-area-only.py "$directory"
python scripts/compare-area-only.py "$directory" --depth-sensitivity
python scripts/check-dashboard-grid.py "$directory" --figure outputs/gonghang-check.svg
python scripts/check-dashboard-grid.py "$directory" --lookup
python scripts/check-solar-agent.py "$directory" --compare \
  docs/results/sfincs-v2/solar-live.ndjson docs/results/sfincs-v2/solar-review.ndjson \
  docs/results/sfincs-v2/solar-review-online.ndjson
```

첫 명령은 현재 프레임의 읽기와 동별 통계 생성을 한 번만 수행한 뒤 네 방법의 실행 순서를 구간마다 바꾼다. 두 번째 명령은 직전 셀별 개수를 버리고 동별 면적만 남기는 방법과 개선본을 교대로 실행한다. `event_ms`는 준비 구간을 뺀 값이고 `interval_ms`에는 준비 구간도 들어 있다.

`compare-area-only.py`는 기준별 누락과 첫 알림 지연, 두 동만 소개할 때의 차이를 계산한다. `--depth-sensitivity`를 주면 준비 마지막 구간과 사건 150구간의 수면에 5, 10, 15, 30cm를 각각 적용한다. `check-dashboard-grid.py`는 지도에 쓰는 원래 격자를 대조하고 공항동의 변화 그림을 로컬 `outputs/gonghang-check.svg`에 만든다. 마지막 명령은 세 번의 Solar 기록에 있는 수치와 비교 규칙을 다시 계산한다. API를 호출하지 않는다. Node.js 24가 있으면 `node scripts/check-flood-view.mjs "$directory"`로 화면의 지역 분류와 알림 시각도 검사할 수 있다.

`--lookup`은 같은 동별 기록에 기본 읽기 버퍼, 64KiB 버퍼, 같은 64KiB 버퍼와 구간별 시작 위치를 차례로 적용한다. 매 구간 순서를 바꾸고 응답이 같아야 시간을 출력한다. [기록한 실험](RESULTS.md#시각을-옮길-때-동별-자료를-읽는-시간)에서는 Windows에 둔 자료를 WSL에서 읽었다.

별도로 실행한 개선본의 극한강우 폴더에 `dashboard/`와 `frames.nc`가 있다면 `python scripts/check-dashboard-grid.py "$new_run" --reference "$directory"`로 기존 동별 지표와 이벤트, 새 실행의 수심 지도 표시 범위와 변화 지도 색상을 비교한다. `new_run`에는 해당 폴더 경로를 지정한다. 프로그램을 통해 실제 응답을 다시 얻으려면 [온라인 에이전트 확인](#온라인-에이전트-확인) 절차를 사용한다. 선택은 달라질 수 있다.

서울시 침수흔적도 OA-15636의 2022년 ZIP이 있으면 다음 비교도 할 수 있다. 별도 자료로, 기본 계산에 필요하지 않다. 사용한 ZIP의 SHA-256은 `7c67b3de1f7710bc0a5ba5af5ab04ae16adf930fe56164c7d3a2fd05d56515ca`다.

```bash
sha256sum Dataset/raw/inundation/inundation_2022.zip
python scripts/compare-footprints.py "$directory"
```

`recorded.by_end`는 해당 폭우가 끝날 때까지 시작한 서울시 침수흔적과 비교한다. `lowest_ground`는 서울 전체 선택 셀 수만 맞춘다. `lowest_given_dong_counts`는 행정동별로도 모의가 선택한 셀 수를 맞춘 뒤 평균 지면고가 낮은 곳부터 채운다. 두 방법 모두 침수흔적 위치를 사용하지 않고 셀을 고른다.

제출본과 개선본의 출력을 대조하려면 두 복제본에서 같은 동결 입력과 엔진을 사용한다. 각각의 루트에서 아래 첫 명령의 실행 이름을 `baseline-3`과 `revised-3`으로 지정한다. 두 번째 명령은 개선본에서 실행하며 제출본 위치를 실제 경로로 바꾼다.

```bash
OPENBLAS_NUM_THREADS=1 python -m antiflood.sfincs_v2.rain_stream --window extreme \
  --threads 8 --queue 4 --speed 0 --intervals 3 --display --run-id revised-3
python scripts/compare-short-stream.py ../AntiFlood-submitted/outputs/runs/baseline-3 \
  --updated outputs/runs/revised-3
```

### TCP 지연과 직접 입력 결과 비교

극한강우 직접 실행 `final_extreme`이 완료된 후 TCP와 화면 게시를 포함해 같은 사건을 실행한다. 지연 집계는 TCP 로그의 모든 구간이 게시 색인과 일치하는지 확인한다. `--reference`는 두 실행의 `forcing.ndjson`에서 강우와 품질 코드를 대조하고 `budgets.csv`의 전체 시각이 맞아야 면적과 유입량 오차를 계산한다. 결과는 TCP 실행 폴더의 `stream-latency.json`에 한 번만 쓴다. 다시 확인할 때는 `--summary-only`를 붙이면 파일을 쓰지 않는다.

```bash
python -m antiflood.sfincs_v2.rain_stream --window extreme --speed 0 --queue 4 --threads 8 --display --run-id stream_extreme
python scripts/stream-latency.py stream_extreme --reference final_extreme
```

### 제출본과 개선본의 전체 사건 대조

WSL에서 같은 엔진, 동결 입력, 큐 길이와 스레드 수로 294구간을 두 번 실행한다. 일반 실행용 가상환경에서 `SFINCS_LIBRARY`를 절대 경로로 설정한다. 1차 측정에 사용한 로컬 동결본 `792a0eb`와 공개 커밋 [7a26633](https://github.com/jokebear117/AntiFlood/commit/7a266336ad4ccb9d05e9f0240c0b526f13102145)의 아래 다섯 경로는 Git에서 내용이 같다. 두 실행 모두 지도를 게시하며 서버와 브라우저, Solar는 따로 시작하지 않는다. 같은 컴퓨터에서 다른 계산과 겹치지 않게 실행한다.

```bash
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
reference="$PWD/Dataset/processed/sfincs_v2/seoul_final"
pair="$PWD/outputs/reproduction/pair"
mkdir -p "$pair"
mkdir "$pair/frozen"
git archive 7a26633 src EXPERIMENT_WINDOWS.json pyproject.toml engine web | tar -x -C "$pair/frozen"
ln -s "$PWD/Dataset" "$pair/frozen/Dataset"
args=(--static-dir "$reference" --window extreme --speed 0 --queue 4 --threads 8 --display)
(
  cd "$pair/frozen" && PYTHONPATH="$PWD/src" UPSTAGE_API_KEY="" python -u -m antiflood.sfincs_v2.rain_stream \
    "${args[@]}" --out-root "$pair/baseline" --run-id eval-extreme-frozen
)
PYTHONPATH="$PWD/src" UPSTAGE_API_KEY="" python -u -m antiflood.sfincs_v2.rain_stream \
  "${args[@]}" --out-root "$pair/runs" --run-id eval-extreme-reference
before="$pair/baseline/eval-extreme-frozen"
after="$pair/runs/eval-extreme-reference"
python scripts/compare-short-stream.py "$before" --updated "$after"
python scripts/check-dashboard-grid.py "$after" --reference "$before"
python scripts/stream-latency.py eval-extreme-frozen --runs-root "$pair/baseline" --summary-only --periods 600 10 6
python scripts/stream-latency.py eval-extreme-reference --runs-root "$pair/runs" --summary-only --periods 600 10 6
```

[격자 비교](#같은-개수의-셀-묶음을-고르는-격자-실험)도 함께 할 때는 두 번째 실행을 생략하고 격자 비교의 `runs/eval-extreme-reference`를 `after`로 사용한다. 지연 집계에도 해당 `runs`를 지정한다. `--updated`는 수심 지도의 표시 범위와 변화 지도 추가를 허용하며 강우, 물수지, 수면, 동별 분석, 이벤트와 강우 지도를 대조한다. `check-dashboard-grid.py`는 개선한 지도와 같은 실행의 저장 수면을 대조한다.

### 준비 12구간의 게시 시간 비교

[실험 3](RESULTS.md#게시까지-걸린-시간)의 비교 기준 `ee10fcf`에서 사용한 소스와 기간 설정은 공개 커밋 `a432432`와 같다. 이 절은 Git 이력이 있는 WSL 복제본에서 진행한다. 소스 ZIP에서도 [저장된 값](#저장된-게시-시간-검산)은 검산할 수 있다.

두 비교에 공통으로 사용하는 기존 소스를 별도 경로에 준비한다. 현재 작업 트리는 바뀌지 않는다.

```bash
project="$PWD"
comparison=$(mktemp -d)
mkdir "$comparison/base"
git archive a432432 src EXPERIMENT_WINDOWS.json | tar -x -C "$comparison/base"
```

새 측정이 필요할 때만 다음 네 번의 실행을 시작한다. 각 실행은 같은 동결 입력을 읽고 별도 모델 사본을 만든다. 가상환경, 엔진, 스레드 수, 강우, 큐 용량과 게시 설정은 동일하게 유지한다. 짧은 실행은 완주 로그를 요구하는 `stream-latency.py` 대신 [출력 비교 스크립트](../scripts/compare-short-stream.py)로 확인한다.

```bash
(
  set -e
  export ANTIFLOOD_DATASET="$project/Dataset" OPENBLAS_NUM_THREADS=1
  for name in base3 current1 current2 base2; do
    case "$name" in
      base*) code="$comparison/base" ;;
      current*) code="$project" ;;
    esac
    PYTHONPATH="$code/src" python -m antiflood.sfincs_v2.rain_stream \
      --window extreme --threads 8 --speed 0 --queue 4 --display --intervals 12 \
      --out-root "$comparison/runs" --run-id "$name"
  done
  python scripts/compare-short-stream.py "$comparison/runs"
)
```

### 장기 브리핑 조회 비교

위의 `project`, `comparison`과 기존 소스만 준비하면 된다. 짧은 TCP 실행 결과는 쓰지 않는다. [프로그램이 만든 브리핑](#극한강우-실행과-분석-비교)과 [전체 TCP 실행](#tcp-지연과-직접-입력-결과-비교)의 지도 색인을 사용한다. 원측정은 기존 Extreme 프로그램 기록과 `eval-extreme-reference`의 색인을 썼다. 동일한 기간의 균일 격자 실행 `stream_extreme`으로도 재현할 수 있다.

```bash
PYTHONPATH="$comparison:$project/src" python scripts/compare-briefing-lookup.py \
  outputs/runs/final_extreme/briefing-structured.ndjson \
  outputs/runs/stream_extreme/dashboard/index.json
```

[비교 스크립트](../scripts/compare-briefing-lookup.py)는 기존과 개선본에 같은 시각을 전달하고 매번 응답이 같은지 확인한다. 임시 폴더에서 이력을 만들고 서버 함수만 호출한다. Solar 요청과 시뮬레이션은 발생하지 않는다. [기존 표본](results/sfincs-v2/briefing-lookup.txt)에는 이력 배수, 구간 수, 바이트 수, 개선본 최초 조회 시간, 두 방식의 중앙값과 표본이 순서대로 기록돼 있다. 시간 단위는 ms다.

### 저장된 Solar 응답의 품질 평가

최종 세 사례는 [Solar 세 사례 재현](#solar-세-사례-재현)에서 확인한다. 아래 절차는 과거 문장 응답과 비교하는 별도 실험이다.

오프라인으로 과거 Solar 응답을 채점하려면 같은 사건의 `briefing-before.ndjson`과 평가에 사용한 `briefing.ndjson`을 해당 실행 폴더에 준비한다. 이 기록은 입력 데이터와 브리핑 검증용 ZIP에 들어 있지 않다. 기존 영어 응답 표의 코드 버전과 기록은 [LLM 응답 품질](RESULTS.md#llm-응답-품질)에 설명되어 있다. 현재 채점 명령 `python scripts/briefing-quality.py final_extreme`은 실행 폴더에 `briefing-quality.json`을 쓴다. 새 Solar 응답을 얻는 실험에는 인터넷과 UPSTAGE API 키가 필요하며 비용이 발생할 수 있다.

### 30분 전망 재채점

[30분 전망 실험](RESULTS.md#30분-뒤의-변화와-우선-관찰-지역)은 극한강우 `final_extreme`과 국지성 강우 `eval-localized-reference`의 기존 `analysis.ndjson`, `analysis-regions.json`을 읽는다. 브리핑용 ZIP에는 극한강우만 들어 있다. 두 번째 경로에는 [기존 격자 비교](#30m60m-비교-실험)에서 보관한 균일 모델의 국지성 강우 실행 폴더를 지정한다. 두 폴더가 없으면 [시점별 채점표](results/sfincs-v2/solar-outlook.json)의 `evaluations`에서 답과 원본 면적 차이를 확인할 수 있다.

```bash
PYTHONPATH="$PWD/src" python scripts/solar-outlook.py score "$briefing_run" \
  "$experiment/runs/eval-localized-reference" docs/results/sfincs-v2/solar-outlook.ndjson
```

`score`는 저장된 입력과 응답을 대조하며 API와 엔진을 호출하지 않는다. 새 응답 수집은 `score`를 `collect`로 바꾸고 마지막 인수를 새 파일로 지정하는 별도 유료 작업이다. 수집한 응답은 모델과 온도가 같아도 달라질 수 있다.

### 30m/60m 비교 실험

기본 모델을 실행하려면 이 절은 건너뛴다. 동결 입력 검사 후, 모델 제작 의존성을 별도 가상환경에 설치한다. 명령은 저장소 루트에서 실행한다.

```bash
python3 -m venv .venv-model
.venv-model/bin/python -m pip install -e . hydromt_sfincs==2.0.0 pyflwdir ipython matplotlib openpyxl
reference="$PWD/Dataset/processed/sfincs_v2/seoul_final"
experiment="$PWD/outputs/reproduction/depth"
.venv-model/bin/python -m antiflood.sfincs_v2.coarsening "$experiment/selection"
parents="$experiment/selection/merge-parents.npz"
.venv-model/bin/python -m antiflood.sfincs_v2.coarsened_model "$reference" "$parents" simple "$experiment/simple"
.venv-model/bin/python -m antiflood.sfincs_v2.coarsened_model "$reference" "$parents" mixed "$experiment/mixed"
```

다음 계산에는 일반 실행용 가상환경을 사용한다. `runs`는 아직 없는 폴더를 지정한다. 세 사건과 세 모델을 모두 재생하며 시험 장비에서 약 2시간 28분이 걸렸다. 시험에서 전체 실행 폴더는 약 40GiB를 사용했다. 실험을 시작하기 전에 충분한 저장 공간을 확보하고 다른 모델이나 분석을 동시에 실행하지 않는다.

```bash
source .venv/bin/activate
python scripts/run-sfincs-depth.py "$experiment/runs" "$reference" "$experiment/simple" "$experiment/mixed"
OPENBLAS_NUM_THREADS=1 python scripts/compare-sfincs-depth.py "$experiment/runs" "$experiment/depth.json"
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py "$experiment/runs/eval-extreme-reference"
python scripts/sfincs-stream-analysis.py "$experiment/runs/eval-extreme-reference" --verify-saved
for window in extreme localized dry; do
  python scripts/compare-area-only.py "$experiment/runs/eval-$window-reference" --window "$window"
  for model in reference simple mixed; do
    python scripts/stream-latency.py "eval-$window-$model" --runs-root "$experiment/runs" --summary-only
  done
done
```

마지막 반복문은 세 사건의 정보 손실과 아홉 실행의 지연을 화면에 출력한다. 준비 포함 평균은 `per_interval_s.dequeued_to_published.mean`, 사건 평균은 `phases.event.dequeued_to_published_s.mean`에서 확인한다. 구간별 원본 로그와 프레임은 `runs/`에 남는다.

침수 판정 비교는 위 세 사건의 균일 모델 결과만 사용한다. 이미 완주한 실행이 있으면 해당 상위 경로를 `runs`로 지정하고 판정 비교만 실행한다. [기존 측정값](results/sfincs-v2/wet-pixels.json)과 같은 형식으로 출력한다.

```bash
runs="$experiment/runs"
OPENBLAS_NUM_THREADS=1 python scripts/compare-wet-pixels.py "$runs"/eval-{extreme,localized,dry}-reference
```

### 같은 개수의 셀 묶음을 고르는 격자 실험

위에서 준비한 모델 제작용 가상환경과 일반 실행용 가상환경을 사용한다. 일반 실행용 가상환경을 활성화한 뒤 `SFINCS_LIBRARY`와 모델 제작용 Python의 경로를 확인한다. 새 작업 폴더에서 서울 극한강우 하나에 대해 균일 30m, 고도 차이, 다섯 특성, 서울 안의 병합량까지 맞춘 고도 차이 순서로 네 번 실행한다. 시간 측정 중에는 다른 모델 계산을 동시에 시작하지 않는다.

```bash
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
mp="$PWD/.venv-model/bin/python"
reference="$PWD/Dataset/processed/sfincs_v2/seoul_final"
experiment="$PWD/outputs/reproduction/equal"
"$mp" -m antiflood.sfincs_v2.coarsening "$experiment/selection" --matched-elevation
for kind in elevation mixed balanced; do
  "$mp" -m antiflood.sfincs_v2.coarsened_model "$reference" \
    "$experiment/selection/merge-parents.npz" "$kind" "$experiment/$kind"
done
python scripts/run-sfincs-depth.py "$experiment/runs" "$reference" \
  "$experiment/elevation" "$experiment/mixed" --matched-elevation --balanced "$experiment/balanced"
python scripts/compare-sfincs-depth.py "$experiment/runs" "$experiment/depth.json" --matched-elevation
```

`merge-selection.json`에는 병합 후보 수, 선정한 묶음 수, 고도 차이 상한과 서울 안의 셀 수에 따른 분포가 기록된다. 세 혼합 격자의 후보 파일과 병합량, 활성 셀 수가 다르면 실행을 중단한다. `depth.json`에서는 같은 동과 시각의 신규 침수 기준 충족 및 알림을 각각 대조한다. 자카드 유사도의 `mean`은 각 시각을 동등하게 평균하고, `pooled`는 모든 시각의 교집합 합을 합집합 합으로 나눈다. `by_reference_area`는 균일 격자의 침수 면적 순으로 75구간씩 나눈 결과다. 저장량 진단에는 실행 폴더의 `model/sfincs_map.nc`도 필요하다.

모델 제작에는 HydroMT-SFINCS 2.0.0, HydroMT 1.4.1, pyflwdir 0.6.0, NumPy 2.5.5, rasterio 1.5.2를 사용했다. 시험 장비에서 위 네 실행과 세 혼합 격자, 제출본의 294구간 대조 결과를 보관하는 데 약 35GiB를 썼다. 동결 입력과 설치 공간은 별도다. [선택 기록](results/sfincs-v2/review-grid-selection.json)과 [네 모델의 비교 결과](results/sfincs-v2/review-grid-depth.json)를 확인할 수 있다.

### H1 선별과 건조 지형 진단

[기각한 H1](RESULTS.md#h1을-기각한-이유)의 재현에만 사용한다. 30m/60m 비교의 모델 제작 환경과 단순 병합 모델을 준비한다. 실험 스크립트는 상대 경로를 사용하므로 별도 작업 폴더에서 실행한다.

```bash
source .venv/bin/activate
project="$PWD"
mp="$project/.venv-model/bin/python"
study=$(mktemp -d)
(
  set -e
  export PYTHONPATH="$project/src" ANTIFLOOD_DATASET="$project/Dataset"
  export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
  cd "$study"
  ln -s "$project/Dataset" Dataset
  ref="$project/Dataset/processed/sfincs_v2/seoul_final"
  python "$project/scripts/run-flowcost.py" reference "$ref"
  "$mp" "$project/scripts/select-flowcost.py" > selection.json
  "$mp" -m antiflood.sfincs_v2.coarsened_model "$ref" h1.npz mixed "$study/h1" > build.log 2>&1
  python "$project/scripts/run-flowcost.py" h1 "$study/h1"
  python "$project/scripts/compare-flowcost.py" h1 "$project/outputs/reproduction/depth/simple" > analysis.json
  python "$project/scripts/dry-flowcost.py" > dry-mask.json
)
```

단순 모델 경로를 생략하면 `bed_sensitivity`만 빠진다. 같은 터미널에서 아래 명령으로 평지와 국소 저지대의 합성 대조군을 따로 계산할 수 있다. 서울 전체 실행은 필요 없다. 기존 [선택](optimization/selection.json), [수심과 물수지](optimization/analysis.json), [건조 셀 진단](optimization/dry-mask.json), [합성 실험](optimization/synthetic.json)은 그대로 보존했다.

```bash
"$mp" scripts/synthetic-flowcost.py "$study/controls"
```

## 6. 문제가 생길 때

- `cp: cannot stat` 또는 `Missing or changed inputs`가 나오면 `data_dir` 아래에 `raw/`와 `processed/`가 바로 있는지 확인한다. 잘못 복사한 파일이 있다면 오류에 표시된 파일을 전달본에서 다시 복사한다.
- `venv` 생성 중 `ensurepip` 오류가 나면 `python3-venv` 설치를 확인한다. SFINCS 구성 중 Fortran 또는 NetCDF를 찾지 못하면 `gfortran`, `libnetcdf-dev`, `libnetcdff-dev`를 확인한다.
- Run이 비활성화되면 모델 경로와 `ldd "$SFINCS_LIBRARY"`의 누락 항목을 확인한다. 빌드 오류는 `outputs/engine/` 아래 단계별 로그에 남는다.
- 지도가 열리지 않으면 브라우저의 WebGL 2 지원과 MapLibre 설치를 확인한다. MapLibre를 처음 설치할 때 인터넷 연결이 필요하다.
- 합성 지형 검사는 [모델 제작 가상환경](#30m60m-비교-실험)과 SFINCS 공유 라이브러리가 필요하다. `ANTIFLOOD_SFINCS_CHECKS="$PWD/outputs/sfincs-checks" .venv-model/bin/python scripts/check-sfincs.py 7 11`로 실행한다.

## 최종본 재현 검사

**설치와 입력.** 1차 제출 당시 별도 복제본에서 새 가상환경과 엔진을 설치했다. 재제출본은 WSL2 Ubuntu의 기존 연구 환경에서 동결 입력 검사를 통과했다. 8000번 포트를 사용 중이면 서버 실행 전 `export ANTIFLOOD_PORT=18157`을 설정하고 [별도 포트](http://127.0.0.1:18157/)로 접속한다.

**연구보고서.** 다음 명령은 공개 저장소에 포함된 동별 면적, 실행 시간, 집계 방식별 측정값과 Solar 선택 기록으로 보고서의 그림과 표를 다시 생성해 비교한다. Python 표준 라이브러리로 실행할 수 있다. 별도 전달받은 동별 두 파일까지 대조하려면 `report-figures.py` 다음에 `"$briefing_run"`을 첫 인수로 넣는다.

```bash
out=$(mktemp -d)
python3 -I -S scripts/report-figures.py "$out/report.html"
diff --strip-trailing-cr docs/REPORT.html "$out/report.html"
```

**실제 계산과 화면.** 5절의 짧은 TCP 명령에 `--display`를 붙였다. 첫 세 구간의 강우 입력 순서와 426개 동의 수치가 대표 기록과 일치했다. 각 구간의 강우와 수심 지도, 직전 프레임이 있는 두 구간의 변화 지도까지 PNG 여덟 장을 게시했다. 브라우저에서는 별도 계산을 시작해 일시정지, 재개와 중지를 확인했다. 사건 중의 동별 판정과 저장된 Solar 선택은 [대표 Replay](#대표-replay-열기)로 확인했다. 준비 구간만으로는 폭우 때의 처리 시간이나 브리핑을 검증할 수 없다.

**전체 사건.** [버전별 전체 실행](RESULTS.md#같은-환경에서-제출본과-개선본-비교)은 294구간 각각의 지연을 기록했다. 이후 집계 방법의 비교에는 같은 대표 프레임을 사용했다. [기존 격자 자료](results/sfincs-v2/grid-intervals.csv)는 세 사건에 대한 아홉 실행에서 추출했다. 원본이 있으면 `python scripts/extract-grid-evidence.py "$experiment/runs" > "$out/grid.csv"`로 추출한다.

## 7. 기존 검증 기록과 범위

아래 설치와 전체 사건 기록은 당시 버전에서 확인한 사항이다. 최종 계산 경로와 이전 경로의 직접 대조는 [실험 3](RESULTS.md#실험-3-후보-필터링과-중복-계산-제거)의 범위로 한정한다.

같은 컴퓨터의 별도 WSL 디렉터리에 Git 소스와 전달용 데이터만 놓고 SFINCS를 새로 빌드했다. 새 Python 가상환경에 의존성을 설치했고, 동결 입력 검사와 API 키 없는 서버 시작을 확인했다. 기존 실행 결과와 Replay는 복사하지 않았다.

- Edge에서 Extreme rain 준비 10구간을 계산하면서 Run, Pause, Resume, Stop을 확인했다. Light rain 준비 3구간에서는 0보다 큰 관측 강우가 TCP로 들어왔고, 수심과 강우 지도 및 426개 행정동 분석이 갱신됐다.
- 명령행의 Extreme rain TCP 검사도 준비 3구간을 완료했다.
- 새 실험 환경에서 공간 병합 후보를 생성해 기존 기록과 같은 BFR 후보 6,071개, 단순 병합 후보 102,103개를 확인했다. 두 비교 모델 생성 명령, 수심 비교와 증분 집계 비교 명령의 진입점도 확인했다.

첫 설치 검증은 같은 컴퓨터의 Ubuntu 24.04.5에서 진행했다. 당시 확인 범위는 설치, 준비 구간 실행과 비교 스크립트의 진입점까지였다.

재현 절차를 보완한 뒤 새 복제본에서 전달 입력을 검사하고 극한강우 직접 입력 294구간을 완주했다. 대표 Replay와 비교한 구간별 침수 면적, 외부 유입량, 활성 셀 저류량은 모두 같았다. 동별 수심 요약의 최대 절대 차이는 0.0001m였고, 두 분석 로그는 브리핑 검사 34개를 모두 통과했다. 별도 ZIP에 든 대표 로그의 검사는 엔진과 동결 입력을 설치하지 않은 복제본에서 네트워크를 차단한 채 실행했다.

무강우 직접 입력은 강우 자료 누락으로 준비 구간이 140개로 줄어 사건 36개를 포함해 176구간을 완료했다. 두 사건 모두 증분 집계와 구간 요약표의 이벤트가 일치했다. 극한강우 TCP 재생은 294구간에서 누락과 중복이 0건이었고, 직접 입력과 구간별 침수 면적 및 외부 유입량이 같았다.

정적 모델 두 개를 새로 만들고 세 모델을 극한강우, 국지성 강우, 무강우에 각각 실행했다. 아홉 실행의 TCP 기록은 총 1,938구간이며 누락과 중복은 모두 0건이었다. 수심 비교에서 같은 사건의 구간별 유출량이 모델 간 일치했고, 두 병합 모델의 평균 침수 영역 Jaccard는 세 사건 모두 기존 결과와 같았다. 기준 격자의 저장 프레임 분석 비교와 TCP 지연 집계도 완료했다.

WSL의 별도 Ubuntu 24.04.5 기본 파일시스템에 이 문서에 명시한 시스템과 Python 패키지를 설치해 SFINCS 빌드, MapLibre 설치, 입력 검사와 TCP 3구간 실행을 다시 확인했다. Edge에서는 새 극한강우 Replay의 첫 구간과 마지막 구간을 열고 프로그램 브리핑을 확인했다.

연결된 Drive 폴더에서 파일 목록과 크기 6,666개 및 주요 입력 16개의 SHA-256이 로컬 전달본과 일치했다. 브라우저의 폴더 단위 다운로드는 실패했다. 별도 전달용 입력 ZIP을 풀어 설치한 새 복제본에서도 동결 입력 해시 검사를 통과했다.

## 8. 소프트웨어 이용 조건

SFINCS의 [라이선스와 변경 사항](../engine/sfincs/README.md)은 엔진 디렉터리에 있다. MapLibre의 고지는 설치한 `web/vendor/LICENSE.txt`에 있다. S-Core가 저작권을 가진 에스코어 드림 글꼴은 원본 파일과 [재배포 고지](../web/fonts/LICENSE.png)를 함께 유지한다. AntiFlood 자체의 소프트웨어 라이선스는 지정되지 않았다.
