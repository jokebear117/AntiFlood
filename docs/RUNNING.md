# 설치와 실행

## 1. 환경과 입력 준비

Windows 11의 WSL2 Ubuntu 24.04.5에서 확인했다. 명령은 Ubuntu 터미널에서 실행한다. Python 3.11 이상과 WebGL 2를 지원하는 브라우저가 필요하다. 다른 OS나 다른 컴퓨터에서는 확인하지 않았다.

- CPU는 OpenMP를 지원해야 한다. SFINCS는 기본 8스레드이며 1~12개로 설정할 수 있다. 최소 코어 수는 측정하지 않았다.
- WSL 메모리는 8GiB 이상을 권장한다. [측정한 메모리](RESULTS.md)를 고려한 권장치다.
- 필수 데이터는 4.57GiB, 선택 Replay는 2.80GiB다. 전체 사건 한 번에 약 8GB의 출력이 추가될 수 있다. 설치 파일과 빌드 공간까지 고려해 20GiB 이상을 비워 두는 편이 좋다.

먼저 [필수 데이터와 전달 조건](../Dataset/README.md)을 확인한다. GitHub에는 동결 모델과 강우 배열이 없어 코드만으로 시뮬레이션을 실행할 수 없다. 소스와 데이터가 함께 있는 압축본은 풀어서 `AntiFlood/`로 이동한 뒤 2절부터 시작한다. Git에서 받는 경우 아래 명령을 사용한다.

```bash
sudo apt update
sudo apt install git ca-certificates
git clone --branch v1.0.0 https://github.com/jokebear117/AntiFlood.git ~/AntiFlood
cd ~/AntiFlood
```

전달받은 `Dataset/`은 저장소의 같은 이름 폴더에 합친다. `Dataset/Dataset/`이 되지 않도록 한다. Replay를 사용할 때만 `outputs/runs/final_extreme/`도 같은 상대 경로에 둔다. 이 폴더에는 `frames.nc`, `run_manifest.json`, `forcing.ndjson`, `budgets.csv`, `analysis-regions.json`, `analysis.ndjson`, `events.ndjson`, `status.json`이 들어간다.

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

API 키와 환경 파일은 필요 없다. 설정을 바꾸려면 [.env.example](../.env.example)을 루트의 `.env`로 복사한다. 서버는 `ANTIFLOOD_PORT`, `ANTIFLOOD_SFINCS_THREADS`, `ANTIFLOOD_OUTPUT`을 읽는다. 별도 설치 경로는 `SFINCS_LIBRARY`에 공유 라이브러리의 절대 경로를 지정한다. 명령행 실험에는 셸에서 직접 `export`한다. 예제는 기본 출력 경로를 사용한다.

| 탭 | 확인 방법 |
| --- | --- |
| Simulation | Extreme rain을 선택하고 Run을 누른다. 모델을 읽은 뒤 준비 구간부터 계산한다. Pause와 Stop은 구간 경계에서 반영되며 Resume으로 이어 갈 수 있다. |
| Replay | Extreme rain을 고르고 Play 또는 시간 슬라이더로 사건 150구간을 탐색한다. Analysis를 열면 해당 시각까지 감지한 변화를 볼 수 있다. |
| Model | 지형, 건물, 도로, 토지 피복, 관측소, 배수능력, 펌프장, 배수 구역, 하천 경계를 선택한다. 지도에서 지점을 눌러 선택한 레이어의 값을 확인한다. |

서버는 터미널에서 Ctrl+C로 종료한다. Windows 드라이브에 설치했다면 기본 WSL 배포판과 위 가상환경을 준비한 뒤 `Launch.cmd`로도 열 수 있다. 이 실행기는 8000번 포트를 사용하며 이번 분리 검증에서는 직접 실행하지 않았다.

## 4. 계산 확인과 연구 재현

화면과 별개로 실제 TCP 강우 세 구간만 계산하려면 다음 명령을 사용한다. 시작 시 정적 모델 사본을 만들므로 짧은 실행도 충분한 디스크 공간이 필요하다.

```bash
python -m antiflood.sfincs_v2.rain_stream --window extreme --intervals 3
```

`intervals_completed`가 3이고 `outputs/runs/stream-*/`에 `stream.ndjson`과 `analysis.ndjson`이 생긴다. 세 구간은 준비 구간이므로 이벤트가 없는 것이 정상이다.

아래 명령은 연구 전체를 다시 측정할 때만 사용한다. 첫 줄은 제공된 Replay로 세 분석 방법을 비교한다. 공통 준비와 캐시 예열 뒤 전체 재계산은 7개 표본, 나머지는 모든 구간을 평가한다. 결과는 실행 폴더의 `stream-analysis.json`에 쓴다. `max_abs_difference`와 `events_identical_b`를 확인한다. 둘째 줄은 화면 자료를 포함한 전체 TCP 재생이다. 마지막 두 줄은 같은 SFINCS 모델에 파일 입력을 직접 공급해 비교 실행을 만든다. 새 실행은 기존에 없는 ID를 사용한다.

```bash
python scripts/sfincs-stream-analysis.py final_extreme
python -m antiflood.sfincs_v2.rain_stream --window extreme --speed 0 --queue 4 --threads 8 --display --run-id stream_extreme
python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --window extreme --threads 8 --run-id direct_extreme
python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --window dry --threads 8 --run-id direct_dry
```

Replay가 없다면 직접 계산한 뒤 첫 명령의 ID를 `direct_extreme`으로 바꾼다. 무강우 비교에는 `direct_dry`를 쓴다. TCP 기록의 `published_at`에서 각각 `sent_at`, `received_at`, `dequeued_at`을 빼면 [결과표](RESULTS.md)의 구간별 지연을 구할 수 있다. `stream-summary.json`은 누락과 중복을, `run_manifest.json`은 실행 조건을 담는다.

## 5. 문제가 생길 때

- Run이 비활성화되면 모델 경로와 `ldd ~/sfincs/install/lib/libsfincs.so`의 누락 항목을 확인한다. 빌드 오류는 `~/sfincs/` 아래 단계별 로그에 남는다.
- 지도가 열리지 않으면 브라우저의 WebGL 2 지원과 MapLibre 설치를 확인한다. MapLibre를 처음 설치할 때 인터넷 연결이 필요하다.
- 작은 합성 지형 검사인 `python scripts/check-sfincs.py 7`에는 정적 모델 제작용 패키지도 필요하다. 기존 검증 환경에서는 별도 가상환경에 프로젝트와 `hydromt_sfincs==2.0.0 pyflwdir ipython matplotlib openpyxl`을 설치했다. 별도 환경이 활성화된 상태에서 실행한다. 일반 재생과 계산에는 필요 없다.

같은 컴퓨터의 분리한 WSL 디렉터리에서 새 빌드와 새 가상환경을 사용했다. 기존 결과 없이 실제 강우 네 구간과 제어 동작을 확인한 뒤 대표 Replay만 추가했다. 전체 사건 성능, 다른 컴퓨터, 원본에서의 정적 모델 재구축은 이번 설치 검증에 포함하지 않았다.


## 6. 소프트웨어 이용 조건

SFINCS의 [라이선스와 변경 사항](../engine/sfincs/README.md)은 엔진 디렉터리에 있다. MapLibre의 고지는 설치한 `web/vendor/LICENSE.txt`에 있다. S-Core가 저작권을 가진 에스코어 드림 글꼴은 원본 파일과 [재배포 고지](../web/fonts/LICENSE.png)를 함께 유지한다. AntiFlood 자체의 소프트웨어 라이선스는 지정되지 않았다.
