# 강우 입력에서 침수 지도까지

![강우와 정적 공간 모델이 SFINCS로 들어가고, 계산 프레임과 분석 결과가 별도 경로로 대시보드에 전달되는 구조](figures/architecture.png)

[편집 가능한 SVG](figures/architecture.svg)가 원본이다. Windows에서 저장소 루트의 PowerShell로 다음 명령을 실행하면 Edge가 같은 도식을 1600×900 PNG로 그린다. 출력은 `outputs/figure-check/`에 남는다. 글꼴과 브라우저 버전에 따라 글자의 픽셀은 달라질 수 있다.

```powershell
$svg = [uri](Resolve-Path docs/figures/architecture.svg).Path
$dir = (New-Item -ItemType Directory -Path "outputs/figure-check" -Force).FullName
$edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
& $edge --headless --no-first-run "--user-data-dir=$dir/profile" --hide-scrollbars --window-size=1600,900 --force-device-scale-factor=1 "--screenshot=$dir/architecture.png" $svg.AbsoluteUri
```

## 실행 경로

| 단계 | 입력과 처리 | 결과 |
| --- | --- | --- |
| 실행 전 | [동결 입력](../Dataset/README.md)과 사건 기간을 선택하고 강우의 결측, 준비 구간, 하천 경계 수위를 확인한다. | 30m 공간 모델과 해당 기간의 경계 파일 |
| 실행 시작 | [실행기](../src/antiflood/sfincs_v2/run.py)가 모델 사본을 열고 관측소 가중치, 정렬한 지형, 행정동 키를 준비한다. | 실행별 초기 상태와 고정 공간 자료 |
| 매 10분 구간 | [TCP 수신](../src/antiflood/sfincs_v2/rain_stream.py) → 강우 분배 → SFINCS → 침수 판정 → 프레임과 동별 분석 저장 → 지도 두 장과 색인 기록 | 서버가 게시한 프레임 |
| 게시 전후 | [브리핑 작업](../src/antiflood/sfincs_v2/briefing.py)이 새 동별 분석을 읽고 상황을 요약한다. 브라우저가 표시한 지도 시각에 맞춰 조회한다. | 비동기 브리핑과 조건부 전망 |

큐에서 꺼낸 뒤 게시까지의 시간에는 지도와 색인 기록이 포함된다. 송신 직전부터 재면 전송과 큐 대기도 포함된다. 모델 준비, 브라우저 렌더링, 비동기 브리핑 응답과 실행 종료 후 네이티브 변수 정리는 두 시간에 포함되지 않는다. [측정 범위와 결과](RESULTS.md#강우-스트림-처리-성능)

## 강우와 공간 자료가 만나는 지점

서버는 [실험 기간](../EXPERIMENT_WINDOWS.json)을 읽어 선택 가능한 사건을 보여 준다. Run을 누르면 FastAPI가 계산 프로세스를 시작한다. 별도 송신기는 동결된 2022년 관측 배열을 읽고 시간 순서대로 10분 강우를 보낸다. TCP 연결은 로컬에서 이루어진다. 수신 스레드는 메시지를 확인해 네 구간까지 큐에 넣는다. 계산 프로세스는 큐에서 한 구간씩 꺼내며, 처리할 수 없는 결측은 임의로 0으로 바꾸지 않는다.

서울과 주변 완충 영역을 포함한 30m 격자에는 미리 만든 지형, 건물, 하천과 배수시설 정보가 연결된다. 관측 강우를 셀에 보간하고 지표 종류별 침투와 미세 저류, 지붕 유출 이동을 반영해 물리 엔진에 줄 순유출량을 만든다. 하천 경계에는 모델에 보관한 수위 시계열을 사용한다. Model 탭은 정적 공간 자료를 직접 읽으므로 실행 결과가 없어도 열린다.

## 계산과 분석의 경계

AntiFlood는 실행마다 정적 모델 사본을 만들고 별도 작업 프로세스에서 SFINCS 공유 라이브러리를 호출한다. 엔진은 내부 시간 간격을 조정하며 다음 600초 경계까지 지표수 흐름을 계산한다. [시간 경계 패치](../engine/sfincs/README.md)는 마지막 계산 단계가 구간 끝을 넘지 않게 한다.

Simulation의 기본 입력은 동결된 균일 30m 모델이다. 실험 CLI는 같은 자료를 사용해 별도로 생성한 30m/60m quadtree를 열 수 있다. [공통 격자 어댑터](../src/antiflood/sfincs_v2/coarsened_model.py)는 `face_mapping.npz`에서 EPSG:5181의 30m 셀과 SFINCS face의 대응을 읽고 엔진이 보고한 활성 face 순서를 대조한다. 30m에서 계산한 `qext`를 face별로 합해 m³/s로 전달한다. 반환한 수면을 같은 대응표로 펼친 뒤 기준 지면고와 비교한다. 엔진의 네이티브 저장량과 유량은 물수지에 쓰며, 60m face 내부의 유량을 30m로 나누지 않는다.

구간이 끝나면 수면 높이와 지형을 두 가지로 사용한다.

1. **지도**는 셀 수면에서 열린 지면의 최저 높이를 뺀 값을 0 이상으로 표시한다. 상시 수면이 절반 이상인 셀과 가상 집수정 등은 제외한다. 강우 지도는 관측소 강우를 공간 보간한다.
2. **분석**은 2.5m 지형에 수면을 대조해 잠긴 부분의 면적과 수심을 행정동별로 계산한다. [증분 분석](ALGORITHMS.md)은 최근 한 시간의 통계와 직전 침수 분포를 갱신하고 조건에 맞는 변화를 기록한다. 분석은 물리 계산에 다시 입력되지 않는다.

따라서 화면에서 색이 칠해진 셀 수에 900m²를 곱한 값은 분석 면적과 다를 수 있다. 강우와 수심 지도는 프레임에서 바로 만든다.

### 새 구간에서 시작하는 Solar 분석

[브리핑 작업](../src/antiflood/sfincs_v2/briefing.py)은 `analysis.ndjson`에 한 줄이 완성될 때마다 [변화 감지 상태](ALGORITHMS.md#변화가-있을-때만-상황을-해석하기-4주차-mmds-47)를 갱신한다. 한 스레드는 계속 새 구간을 읽고, 다른 스레드는 변화가 있을 때 [Solar 분석](../src/antiflood/sfincs_v2/solar_agent.py)을 시작한다. 요청 중에는 `briefing-pending` 파일이 생긴다. SFINCS와 지도 게시 작업은 응답을 기다리지 않는다.

분석을 시작할 때 시각과 조회 범위를 고정한다. 도구에는 행정동 목록과 그때까지 수신한 최대 7개 시점의 요약 열만 전달한다. 파일 경로나 조회 종료 시각을 지정하는 인자는 없다. 응답을 기다리는 동안 다음 구간이 도착해도 진행 중인 분석의 입력은 바뀌지 않는다. 응답이 도착하면 최신 구간에서도 선택한 지역이 같은 조건에 해당하는지 확인하고 수치를 다시 계산한다.

하단 독을 펼치면 [알림 목록](../web/notifications.js)에 제목, 근거와 갱신 시각이 나타난다. 같은 동은 한 번만 표시한다. Replay는 지도 시각에 맞는 저장 기록을 표시하며 Solar를 호출하지 않는다.

## 저장과 조회

| 실행 폴더의 자료 | 읽는 곳 |
| --- | --- |
| `forcing.ndjson`, `frames.nc`, `budgets.csv` | Replay가 시각별 강우, 수면과 침수 면적을 조회한다. |
| `analysis-regions.json`, `analysis.ndjson`, `events.ndjson` | 분석 API가 동별 요약과 현재 시각까지의 이벤트를 반환한다. |
| `briefing.ndjson` | 감지한 변화, 프로그램 분석과 화면용 알림(`notices`)을 기록한다. 라이브 분석의 `agent`에는 실제 조회 조건, 반환 지역, 선택한 행과 요청별 사용량이 남는다. Replay에서는 별도로 만든 `briefing-structured.ndjson`이 있으면 우선 사용한다. |
| `dashboard/` | 대시보드 실행 중에는 준비한 수심과 강우 이미지, 프레임 목록을 제공한다. |
| `run_manifest.json`, `status.json`, TCP 실행의 `stream.ndjson` | 실행 조건과 상태, 구간별 지연을 확인한다. |

### 지도와 브리핑의 시간 일치

분석 파일은 지도 이미지보다 먼저 저장될 수 있다. [브라우저](../web/app.js)는 두 이미지가 준비된 프레임의 시각을 브리핑 요청에 보낸다. [라이브 API](../src/antiflood/sfincs_v2/dashboard_api.py)는 요청 시각을 이미 게시한 최신 지도 시각으로 제한한다. 아직 게시한 지도가 없으면 브리핑을 내보내지 않는다. 이후 구간의 요청 진행 표시도 숨긴다.

라이브 조회는 완성된 줄까지의 파일 위치, 누적 건수, 최근 감지 묶음과 최신 분석을 보관한다. 표시 시각보다 늦은 줄 뒤에 이전 시각의 응답이 도착할 수도 있어서, 그 응답을 확인하되 다음 조회는 처음 보류한 줄에서 다시 시작한다. 실행이나 파일이 바뀌거나 시각을 뒤로 옮기면 다시 읽는다. 원본 기록과 지도 색인은 실행 길이에 따라 계속 늘어난다.

브라우저는 FastAPI에 상태와 프레임을 요청한다. Pause는 다음 구간 계산을 보류하고, Resume은 대기를 해제한다. Stop이 반영되면 계산을 끝낸다. 과거 결과를 열 때는 엔진을 다시 실행하지 않는다. 대표 Replay는 준비 구간을 숨기고 저장한 프레임과 공용 정적 모델에서 요청한 시각의 지도를 만든다. 저장 공간은 구간 수에 따라 늘어난다.

## 화면에서 구분하는 자료

[실제 Replay 화면](figures/dashboard.jpg)의 하단 알림은 Upstage 로고와 함께 표시된다. 펼치면 개별 근거와 분석 시각을 읽을 수 있다. 저장한 재분석 결과와 현재 실행을 구분한다. Model의 River boundaries는 [별도 수로 타일](../src/antiflood/sfincs_v2/model_view.py)과 수위 경계를 겹쳐 표시한다. 상시 수역은 [침수 면적 판정](../src/antiflood/sfincs_v2/run.py)에서 제외한다.
