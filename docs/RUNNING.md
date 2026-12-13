# 설치와 실행

## 1. 환경과 입력 준비

Windows 11의 WSL2 Ubuntu 24.04.5에서 확인했다. 명령은 Ubuntu 터미널에서 실행한다. Python 3.11 이상과 WebGL 2를 지원하는 브라우저가 필요하다. 다른 OS나 다른 컴퓨터에서는 확인하지 않았다.

- CPU는 OpenMP를 지원해야 한다. SFINCS는 기본 8스레드이며 1~12개로 설정할 수 있다. 최소 코어 수는 측정하지 않았다.
- WSL 메모리는 8GiB 이상을 권장한다. [측정한 메모리](RESULTS.md)를 고려한 권장치다.
- 필수 데이터는 4.57GiB, 선택 Replay는 2.80GiB다. 전체 사건 한 번에 약 8GB의 출력이 추가될 수 있다. 설치 파일과 빌드 공간까지 고려해 20GiB 이상을 비워 두는 편이 좋다.

[필수 데이터와 전달 조건](../Dataset/README.md)을 확인한 뒤 프로젝트 제공자에게 v1.0.0 평가용 ZIP과 각 파일의 `.zip.sha256`을 요청한다. 전체 모델과 실행 결과는 전달 권한을 확인한 경우에만 받을 수 있다.

| 받은 자료 | 준비 방법 |
| --- | --- |
| `AntiFlood_v1.0.0_Code_Data.zip` | 소스, 필수 입력과 Replay를 포함한다. 빈 폴더에서 압축을 풀고 생성된 `AntiFlood/`에서 2절로 진행한다. |
| `AntiFlood_Dataset.zip` | Git에서 소스를 받은 뒤 아래 명령으로 저장소 루트에 푼다. 원본 ZIP은 그대로 둔다. |
| `AntiFlood_Replay.zip` | 대표 사건을 다시 계산하지 않고 확인할 때 추가한다. 공용 정적 모델이 필요하다. |
| [Drive의 AntiFlood_OpenInputs.zip](https://drive.google.com/file/d/1W4yIkSv3CJtkLbZee_OuymYlCNvSITyc/view?usp=drivesdk) | [체크섬](https://drive.google.com/file/d/13HML8GRPmh57ciJjKLpSpdtdhDvONVRC/view?usp=drivesdk)과 함께 받는다. 접근 권한이 필요하다. 강우, FABDEM, 펌프장 위치와 출처를 확인하는 부분 자료다. 두 정적 모델이 빠져 있어 이 파일만으로는 실행할 수 없다. 전체 입력을 받았다면 따로 받을 필요가 없다. |

Git을 사용하는 경우 WSL에서 아래 명령으로 소스를 받는다.

```bash
sudo apt update
sudo apt install git ca-certificates unzip
git clone --branch v1.0.0 https://github.com/jokebear117/AntiFlood.git ~/AntiFlood
cd ~/AntiFlood
```

아래 예시는 ZIP과 체크섬을 WSL의 `~/Downloads/`에 둔 경우다. Windows에 받았다면 `files`를 해당 폴더의 WSL 경로로 바꾼다. 체크섬 검사가 성공해야 압축이 풀린다. `-n`은 Git에 들어 있는 파일을 유지한다. 처음 설치하는 빈 작업 경로를 사용한다.

```bash
files="$HOME/Downloads"
(cd "$files" && sha256sum -c AntiFlood_Dataset.zip.sha256) && unzip -qn "$files/AntiFlood_Dataset.zip" -d "$HOME/AntiFlood"
# 대표 Replay를 받은 경우에만 실행
(cd "$files" && sha256sum -c AntiFlood_Replay.zip.sha256) && unzip -qn "$files/AntiFlood_Replay.zip" -d "$HOME/AntiFlood"
```

`Dataset/processed/sfincs_v2/` 바로 아래에 `seoul_final/`과 `spatial_model/`이 있어야 한다. `Dataset/Dataset/`으로 중첩하지 않는다. `outputs/runs/final_extreme/`에는 `frames.nc`, `run_manifest.json`, `forcing.ndjson`, `budgets.csv`, `analysis-regions.json`, `analysis.ndjson`, `events.ndjson`, `status.json`이 들어간다. v1.0.0 Replay는 이 8개 파일만 사용한다. 이후 개발 버전에서 상황 분석을 보려면 `briefing.ndjson`도 함께 둔다. 현재 코드의 구조화된 분석을 보려면 저장소의 `docs/results/sfincs-v2/briefing-replay-final_extreme.ndjson`을 같은 폴더에 `briefing-structured.ndjson`으로 복사한다. 이 파일이 있으면 대시보드는 `briefing.ndjson` 대신 이 파일을 보여 준다. `briefing.ndjson`은 구조화 이전 코드가 만든 원본 기록이므로 바꾸지 않는다.

## 2. SFINCS와 Python 설치

이후 명령은 모두 저장소 루트에서 실행한다. 빌드 스크립트는 [Deltares 소스](https://github.com/Deltares/SFINCS/tree/9491715c5b384c77350bd5f262f1a9afb7f33040)를 받아 커밋을 검사하고 [패치](../engine/sfincs/README.md)를 적용한다. 기본 작업 경로는 `~/sfincs`이고 재빌드하면 그 아래 `build`와 `patched`를 다시 만든다. 기존 작업이 있다면 빈 전용 디렉터리를 `SFINCS_ROOT`로 지정한다.

```bash
sudo apt update
sudo apt install build-essential git ca-certificates patch python3 python3-venv \
  gfortran autoconf automake libtool m4 pkg-config libnetcdf-dev libnetcdff-dev
bash scripts/build-sfincs.sh
python3 -m venv ~/.venvs/antiflood
source ~/.venvs/antiflood/bin/activate
python -m pip install -e .
python -c "from antiflood.prepare import prepare_maplibre; prepare_maplibre()"
python scripts/check-frozen-inputs.py
```

빌드가 끝나면 `~/sfincs/install/lib/libsfincs.so`가 생긴다. MapLibre GL 6.19.0은 npm 배포 파일의 SHA-512를 확인하고 라이선스와 함께 `web/vendor/`에 설치한다. 마지막 명령은 입력 파일과 두 모델 디렉터리의 SHA-256을 검사한다. 정상 출력은 `Frozen inputs OK`다. 누락이나 불일치가 나오면 표시된 경로를 전달본과 대조한다.

새 환경에서 확인한 조합은 Python 3.12.3, FastAPI 0.168.0, NumPy 2.5.5, rasterio 1.5.2, netCDF4 1.7.5.1.post1, pyshp 3.1.14다. 설치 범위는 [pyproject.toml](../pyproject.toml)에 있다.

## 3. 서버와 대시보드

```bash
source ~/.venvs/antiflood/bin/activate
python -m antiflood.api
```

[대시보드](http://127.0.0.1:8000/)와 [상태 확인](http://127.0.0.1:8000/api/health)을 연다. 정상 설치에서는 `engine_ready`, `data_ready`, `stream_ready`, `map_ready`가 참이다. 저장된 실행이 없으면 `replay_ready`는 거짓이다. 상태 확인은 파일 존재와 기본 입력을 검사하므로 실제 계산까지 확인하려면 아래의 짧은 실행을 사용한다.

시뮬레이션과 Replay에는 API 키가 필요 없다. 설정을 바꾸려면 [.env.example](../.env.example)을 루트의 `.env`로 복사한다. 서버는 `ANTIFLOOD_PORT`, `ANTIFLOOD_SFINCS_THREADS`, `ANTIFLOOD_OUTPUT`을 읽는다. 라이브 실행에서 Solar 상황 분석을 쓰려면 `UPSTAGE_API_KEY`를 넣고, 모델을 바꿀 때는 `UPSTAGE_MODEL`을 지정한다. 키가 없으면 감지한 변화와 프로그램이 사실에서 만든 기본 분석만 표시된다. 별도 설치 경로는 `SFINCS_LIBRARY`에 공유 라이브러리의 절대 경로를 지정한다. 명령행 실험에는 셸에서 직접 `export`한다. 예제는 기본 출력 경로를 사용한다.

| 탭 | 확인 방법 |
| --- | --- |
| Simulation | Extreme rain을 선택하고 Run을 누른다. 모델을 읽은 뒤 준비 구간부터 계산한다. Pause와 Stop은 구간 경계에서 반영되며 Resume으로 이어 갈 수 있다. |
| Replay | Extreme rain을 고르고 Play 또는 시간 슬라이더로 사건 150구간을 탐색한다. 하단 Solar 독을 열면 해당 시각의 서울 전체 상황과 변화 유형별 동 수, 주요 지역 분석(최대 세 지역), 30분 조건부 전망, 최근 감지한 변화를 볼 수 있다. 기준 시각에서 30분이 지난 전망은 만료로 표시된다. 분석 문장과 독의 라벨은 한국어로 표시된다. |
| Model | 지형, 건물, 도로, 토지 피복, 관측소, 배수능력, 펌프장, 배수 구역, 하천 경계를 선택한다. 지도에서 지점을 눌러 선택한 레이어의 값을 확인한다. |

서버는 터미널에서 Ctrl+C로 종료한다. Windows 드라이브에 설치했다면 기본 WSL 배포판과 위 가상환경을 준비한 뒤 `Launch.cmd`로도 열 수 있다. 이 실행기는 8000번 포트를 사용하며 이번 분리 검증에서는 직접 실행하지 않았다.

## 4. 계산 확인과 연구 재현

화면과 별개로 실제 TCP 강우 세 구간만 계산하려면 다음 명령을 사용한다. 시작 시 정적 모델 사본을 만들므로 짧은 실행도 충분한 디스크 공간이 필요하다.

```bash
python -m antiflood.sfincs_v2.rain_stream --window extreme --intervals 3
```

`intervals_completed`가 3이고 `outputs/runs/stream-*/`에 `stream.ndjson`과 `analysis.ndjson`이 생긴다. 세 구간은 준비 구간이므로 이벤트가 없는 것이 정상이다.

상황 분석의 응답 검증과 도구 조회 흐름은 대표 Replay에서 Solar 대신 가짜 응답을 넣어 검사한다. API 키가 필요 없고 마지막 줄이 `All briefing checks passed`여야 한다.

```bash
python scripts/check-briefing.py
```

아래 명령은 연구 전체를 다시 측정할 때만 사용한다. 첫 줄은 제공된 Replay로 세 분석 방법을 비교한다. 공통 준비와 캐시 예열 뒤 전체 재계산은 7개 표본, 나머지는 모든 구간을 평가한다. 결과는 실행 폴더의 `stream-analysis.json`에 쓴다. `max_abs_difference`와 `events_identical_b`를 확인한다. 둘째 줄은 같은 Replay로 Solar 호출 정책 세 가지를 비교해 `docs/results/sfincs-v2/briefing-policy-final_extreme.json`을 쓴다. `--llm`을 붙이면 감쇠 윈도우 정책의 요청을 Solar에 실제로 보내고 Replay용 `briefing.ndjson`을 다시 만든다. `scripts/briefing-quality.py final_extreme`은 대표 구간 응답을 개선 전 기록과 같은 사실로 채점하고 30분 전망을 사후 비교해 `briefing-quality-final_extreme.json`을 쓴다. Solar를 부르지 않는다. `--llm`을 붙이면 대표 여섯 구간만 Solar에 보내고 조회 단계와 함께 `briefing-quality-sample-final_extreme.json`에 쓴다. 셋째 줄은 화면 자료를 포함한 전체 TCP 재생이다. 마지막 두 줄은 같은 SFINCS 모델에 파일 입력을 직접 공급해 비교 실행을 만든다. 새 실행은 기존에 없는 ID를 사용한다.

```bash
python scripts/sfincs-stream-analysis.py final_extreme
python scripts/briefing-policy.py final_extreme
python -m antiflood.sfincs_v2.rain_stream --window extreme --speed 0 --queue 4 --threads 8 --display --run-id stream_extreme
python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --window extreme --threads 8 --run-id direct_extreme
python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --window dry --threads 8 --run-id direct_dry
```

Replay가 없다면 직접 계산한 뒤 첫 명령의 ID를 `direct_extreme`으로 바꾼다. 무강우 비교에는 `direct_dry`를 쓴다. TCP 기록의 `published_at`에서 각각 `sent_at`, `received_at`, `dequeued_at`을 빼면 [결과표](RESULTS.md)의 구간별 지연을 구할 수 있다. `python scripts/stream-latency.py <run_id> --reference final_extreme`은 이 집계를 하고 원본 `stream.ndjson`을 `docs/results/sfincs-v2/stream-dashboard-<run_id>.ndjson`으로 복사해 결과와 함께 보관한다. `stream-summary.json`은 누락과 중복을, `run_manifest.json`은 실행 조건을 담는다.

### 30m/60m 비교 실험

기본 모델을 실행하려면 이 절은 건너뛴다. 실험 모델을 만들 때는 별도 가상환경에 프로젝트와 `hydromt_sfincs==2.0.0 pyflwdir ipython matplotlib openpyxl`을 설치한다. 모델 생성과 비교에서 원본은 읽기만 한다. 명령은 저장소 루트에서 실행한다.

```bash
reference="$PWD/Dataset/processed/sfincs_v2/seoul_final"
experiment="$HOME/antiflood-depth"
python -m antiflood.sfincs_v2.coarsening "$experiment/selection"
parents="$experiment/selection/merge-parents.npz"
python -m antiflood.sfincs_v2.coarsened_model "$reference" "$parents" simple "$experiment/simple"
python -m antiflood.sfincs_v2.coarsened_model "$reference" "$parents" mixed "$experiment/mixed"
```

다음 계산에는 일반 실행용 가상환경을 사용한다. `runs`는 아직 없는 폴더를 지정한다. 세 사건과 세 모델을 모두 재생하며 시험 장비에서 약 2시간 28분이 걸렸다. 시험에서 전체 실행 폴더는 약 40GiB를 사용했다. 실험을 시작하기 전에 충분한 저장 공간을 확보하고 다른 모델이나 분석을 동시에 실행하지 않는다.

```bash
python scripts/run-sfincs-depth.py "$experiment/runs" "$reference" "$experiment/simple" "$experiment/mixed"
OPENBLAS_NUM_THREADS=1 python scripts/compare-sfincs-depth.py "$experiment/runs" "$experiment/depth.json"
OPENBLAS_NUM_THREADS=1 python scripts/sfincs-stream-analysis.py "$experiment/runs/eval-extreme-reference"
python scripts/stream-latency.py eval-extreme-reference --runs-root "$experiment/runs" --summary-only
```

마지막 명령은 저장소의 `docs/results/sfincs-v2/stream-dashboard-eval-extreme-reference.json`에 집계값을 쓴다. 기존 집계값을 보존하려면 실험 기록용 작업 복사본에서 실행한다. 구간별 원본 로그와 프레임은 `runs/`에 남는다.

## 5. 문제가 생길 때

- Run이 비활성화되면 모델 경로와 `ldd ~/sfincs/install/lib/libsfincs.so`의 누락 항목을 확인한다. 빌드 오류는 `~/sfincs/` 아래 단계별 로그에 남는다.
- 지도가 열리지 않으면 브라우저의 WebGL 2 지원과 MapLibre 설치를 확인한다. MapLibre를 처음 설치할 때 인터넷 연결이 필요하다.
- 작은 합성 지형 검사인 `python scripts/check-sfincs.py 7`에는 정적 모델 제작용 패키지도 필요하다. 기존 검증 환경에서는 별도 가상환경에 프로젝트와 `hydromt_sfincs==2.0.0 pyflwdir ipython matplotlib openpyxl`을 설치했다. 별도 환경이 활성화된 상태에서 실행한다. 일반 재생과 계산에는 필요 없다.

같은 컴퓨터의 분리한 WSL 디렉터리에서 새 빌드와 새 가상환경을 사용했다. 기존 결과 없이 실제 강우 네 구간과 제어 동작을 확인한 뒤 대표 Replay만 추가했다. 전체 사건 성능, 다른 컴퓨터, 원본에서의 정적 모델 재구축은 이번 설치 검증에 포함하지 않았다.


## 6. 소프트웨어 이용 조건

SFINCS의 [라이선스와 변경 사항](../engine/sfincs/README.md)은 엔진 디렉터리에 있다. MapLibre의 고지는 설치한 `web/vendor/LICENSE.txt`에 있다. S-Core가 저작권을 가진 에스코어 드림 글꼴은 원본 파일과 [재배포 고지](../web/fonts/LICENSE.png)를 함께 유지한다. AntiFlood 자체의 소프트웨어 라이선스는 지정되지 않았다.
