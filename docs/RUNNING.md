# 설치와 실행

## 최초 준비

Windows에서는 WSL Ubuntu에서 Python 3.11 이상과 CMake 3.20 이상, OpenMP 지원 C++ 컴파일러를 준비합니다. 지도에는 WebGL 2를 지원하는 브라우저가 필요합니다. 아래 명령은 리포지토리 루트에서 한 번 실행합니다.

```bash
sudo apt update
sudo apt install g++ cmake make python3 python3-venv ca-certificates
python3 -m venv ~/.venvs/antiflood
source ~/.venvs/antiflood/bin/activate
python -m pip install -e .
python -m antiflood.prepare
cmake -S engine -B build/engine-linux -DCMAKE_BUILD_TYPE=Release
cmake --build build/engine-linux
```

준비 명령은 서울시 강우 ZIP, EPSG:5181 관측소 위치, 빗물펌프장 위치, FABDEM의 N37E126과 N37E127 타일, 서울시 침수흔적도, 2022년 행정동 경계와 MapLibre 배포 파일을 내려받습니다. 저장소에 포함된 자치구와 행정동 GeoJSON이 없을 때만 경계를 다시 만들며, 이때는 `python -m pip install -e .[regions]`로 shapely를 설치해야 합니다. 기존 파일은 재사용합니다. 침수흔적도 다운로드가 실패하면 지도와 계산은 계속 사용할 수 있습니다. 데이터의 이용 조건은 [Dataset/README.md](../Dataset/README.md)를 따릅니다.

## Windows에서 열기

최초 준비 후 리포지토리의 `Launch.cmd`를 더블클릭합니다. 기본 WSL 배포판의 `~/.venvs/antiflood`에서 서버를 실행하고, 준비 상태를 확인한 뒤 Windows 브라우저로 [대시보드](http://127.0.0.1:8000)를 엽니다. 기본 WSL 배포판은 최초 준비를 수행한 Ubuntu여야 합니다.

서버가 이미 준비되어 있으면 같은 서버에 연결합니다. 실행 실패 시 표시되는 안내와 `outputs/logs/launcher.log`를 확인합니다. 포트 8000을 다른 프로그램이 사용 중이면 그 프로그램을 종료한 뒤 다시 엽니다.

대시보드는 마지막으로 연 저장 결과를 다시 표시합니다. 처음 열거나 그 결과가 없으면 시설 기반 배수로 모든 구간을 완료한 서울 전역 Optimized 비교 중 가장 최근 결과를 열고, 그것도 없으면 계산 대기 화면을 엽니다. 계산 결과는 Git에 포함하지 않으므로 새 설치 환경에서는 먼저 계산해야 합니다.

Linux에서 직접 실행하려면 같은 가상환경에서 다음 명령을 사용합니다.

```bash
python -m antiflood.api
```

## 대시보드 사용

화면 문구는 영어입니다. 상단 머리글에서 다섯 개의 메뉴(Simulation, Compare, Regions, Analysis, History)로 오른쪽 패널의 작업을 고르고, 머리글 오른쪽에는 계산 상태와 지도에 열린 결과가 표시됩니다. 화면 아래쪽 전체 폭의 타임라인은 각 시각에 가장 많은 비가 온 관측소의 10분 강우를 막대로 보여 줍니다. 막대 영역을 누르거나 끌어 시각을 옮기고, 처음, 이전, 재생, 다음, 마지막 버튼과 재생 속도로 조작합니다. 키보드로는 좌우 방향키, 타임라인에 초점이 있으면 Home, End, Page Up, Page Down도 씁니다. 강우가 없던 시각은 기준선만, 기록이 빠진 시각은 빗금, 아직 계산하지 않은 구간은 회색 띠로 표시합니다.

지도 오른쪽 위의 레이어 버튼(Map layers)에서 결과 레이어 하나(Water depth, Difference from Reference, Blocks requiring flow calculation, Observed flood traces, Drainage capacity)를 고르고, 행정구역 경계, 지역별 침수 비율, 관측소 강우량, 도로 지도를 겹쳐 봅니다. 그 아래 버튼은 확대, 축소, 계산 영역 보기이고, 일부 지역만 계산한 결과에는 서울 전체 보기 버튼이 더해집니다. 계산 영역 밖은 지도를 옅게 덮어 표시합니다. 계산 영역 상태는 최적화 방식이 그 시각 직전 계산 단계에서 물 흐름을 계산한 Block(Active), 경계에서 들어오는 물만 반영한 Block(Receiver), 물 흐름 계산을 생략한 Block(Skipped)을 구분합니다.

- **Simulation**: 결과가 열려 있으면 현재 시각의 가장 깊은 수심과 가장 많이 내린 관측소의 10분 강우가 있습니다. 새 모의는 **New simulation**을 눌러 지역(Area), 강우 기간(Rainfall event), 계산 방식(Method)을 고르고 **Run simulation**을 누릅니다. 기본 지역은 서울 전역이며 강남역, 여의도, 마포, 송파 주변이나 **Draw on the map**으로 그린 범위도 고를 수 있습니다. 강우 기간이 하나뿐이면 목록 대신 기간만 표시합니다. 배수능력, 서울 밖 배수율, CPU 스레드, 계산 범위 바깥쪽 경계는 **More settings**에 있습니다. 비교 실행에서는 Fair Reference와 Optimized가 같은 기간의 강우를 TCP로 받아 차례로 계산합니다. 두 실행의 수심을 저장한 뒤 비교합니다. 기본 배수능력은 시설 자료 기반(From facility data)입니다. **Cancel**을 누르면 결과 보기로 돌아갑니다. 계산 중에는 설정 칸이 숨고 진행률, 계산을 마친 시각, **Pause**, **Stop**만 남습니다. 지형, 강우, 배수 가정과 행정구역 출처는 **Model information**에 있습니다.
- **Compare**: 계산 시간 단축률(less computation time)과 비교 범위(Up to selected time 또는 Whole event), 같은 눈금으로 그린 두 방식의 계산 시간 막대, 결과 일치 표시를 보여 줍니다. 일치 표시는 그 시각의 격자별 최대 차이가 정확히 0이면 Identical water depths, 0보다 크면 Water depths differ, 시각별 비교 기록이 없으면 Depths not compared at this time입니다. **Map**에서 Optimized, Reference, Side by side로 지도를 바꾸며, 다른 메뉴로 가면 Optimized 단일 지도로 돌아갑니다. 일치 표시를 펼치면 확인 시각, 격자별 최대 차이, RMSE, IoU가 나오고, 10분 입력별 계산 시간 차트와 물 흐름 계산과 격자 간 유량 반영의 감소율, 처리 시간 구성은 **Computation details**에 있습니다. 계산 시간은 강우 입력, Window 갱신, Block 분류와 물리 계산만 셉니다. 결과 저장과 비교 시간, 준비부터 저장 완료까지의 전체 경과(일시 정지 포함)는 따로 표시합니다.
- **Regions**: 저장 결과를 자치구(District) 또는 행정동(Neighborhood) 단위로 집계합니다. 기준 시각(Current time 또는 Whole event)과 침수 기준(1, 5, 10, 30cm)을 고릅니다. 지도를 누르면 그 지점이 속한 구나 동이 선택되고, 아래의 전체 목록은 이름, 소속 자치구, 침수 비율로 읽고 정렬하거나 행정동 이름으로 검색합니다. 선택한 지역에는 침수 면적과 비율, 가장 깊은 수심과 평균 수심, 면적 가중 강우량, 평균 배수능력과 펌프 제한 비율, 시간별 변화 차트가 나옵니다. 차트를 누르면 그 시각으로 이동합니다. 자치구에서 **Show neighborhoods**를 누르면 그 구의 동 목록으로 내려갑니다. **Draw an area on the map**은 통계와 AI 분석에 쓸 범위만 정하고 새 계산은 시작하지 않습니다. 누른 지점의 수심과 배수능력은 **Selected point**에, 계산 근거는 **Point details**에 나옵니다. 지역 이름은 로마자로 표기합니다(Gangnam-gu, Yeoksam 1-dong).
- **Analysis**: 열린 결과나 연구 실험에 관해 질문(Ask a question)하고 완료한 분석을 저장합니다. 입력창 아래 분석 주제를 누르면 전체 질문이 입력창에 채워지며, 열린 결과로 답할 수 없는 주제는 보이지 않습니다. 입력창 아래에 질문 기준이 표시되고, 진행 중에는 현재 작업 한 줄만 보입니다. 결과의 지표 정의와 분석 범위는 **How this was calculated**에서 펼쳐 봅니다. 무지개 그라데이션은 AI가 질문을 처리하는 동안 입력창 테두리에만 나타납니다. AI 답변, 표 열 이름, 계산 기준 문구는 아직 한국어로 나옵니다.
- **History**: 저장된 모의가 지역 이름, 사건 기간, 방식과 저장 시각 순서의 목록으로 나오고, 중지되거나 실패한 실행에는 상태가 붙습니다. 행을 누르면 지도에 열리고, 열린 행의 **Reuse settings**는 그 모의의 지역, 강우 기간, 설정을 Simulation에 채웁니다. 아래 **Saved questions**에서 저장한 AI 분석을 다시 열거나 Markdown으로 내보내고 삭제할 수 있습니다.

모의를 마친 결과는 서버를 다시 시작해도 남습니다. 계산 중에 저장 결과를 보는 경우 머리글의 **Show running simulation**을 눌러 돌아갑니다. 마지막으로 연 저장 결과, 시각, 레이어, 메뉴, 비교 지도 보기, 지도 위치는 다음에 열 때 복원됩니다.

실행 중에는 계산 조건이 고정됩니다. 다른 조건은 새로운 실행 ID로 계산합니다. 저장된 결과를 보면서 실시간 계산도 계속될 수 있으므로 현재 진행률과 저장 결과의 지도 시각을 구분해 확인합니다.

### 행정구역 통계와 내보내기

행정구역 통계는 그 실행의 계산 범위 안에 있는 30m 격자만 집계합니다. 서울 밖 750m 완충 영역은 어느 구에도 넣지 않습니다. 일부 지역만 계산한 실행에서는 지역 면적 중 계산 범위에 들어간 비율을 함께 표시합니다. 사건 최대 수심 기준의 침수 면적은 사건 중 한 번이라도 기준을 넘은 면적이며 동시에 침수된 면적이 아닙니다. 지역을 처음 고르면 저장 시각을 차례로 읽어 시계열을 만드느라 서울 전역 실행에서 약 5초가 걸리고, 이후에는 같은 실행의 다른 지역을 바로 보여 줍니다.

**Regions**의 **Export**로 다음 파일을 내려받습니다. 계산을 다시 하지 않고 저장된 배열을 변환합니다.

| 버튼 | 파일 |
| --- | --- |
| 목록 CSV | 지금 목록의 구 또는 동 통계. 실행 ID, 기준 시각(KST), 지역 코드, 단위, 침수 기준 포함 |
| 시간별 통계 CSV | 선택한 지역의 저장 시각별 수심, 침수 면적과 비율, 강우 |
| 전체 수심 GeoTIFF, 수심 GeoTIFF | 현재 시각 또는 사건 최대 수심(m). EPSG:5181, 30m, NoData -9999. 지역을 고르면 그 범위만 |
| 경계 GeoJSON | 선택한 지역의 EPSG:4326 경계와 통계 |
| 지도 PNG | 수심, 자치구 경계, 범례, 기준 시각, 자료 출처를 담은 이미지 |

파일은 QGIS나 Python에서 바로 열 수 있습니다. CSV는 Excel에서 한국어가 깨지지 않도록 UTF-8 BOM으로 저장합니다.

### 분석 에이전트

**Analysis**에서 현재 지도에 열린 실행(저장 결과 또는 현재 실행)과 기록된 연구 실험을 자연어로 분석합니다. `.env`에 `UPSTAGE_API_KEY`가 있어야 하고, 모델은 `UPSTAGE_MODEL`(기본 `solar-mini4`)로 바꿀 수 있습니다.

질문은 다섯 가지 분석으로 처리됩니다.

| 분석 | 질문 예시 |
| --- | --- |
| 자치구, 행정동별 표 | "누적 강우가 많았는데 침수 면적 비율이 낮았던 구와 그 반대인 구를 찾아 표고와 배수능력을 비교해줘", "강남구 행정동 중 비가 그친 뒤 침수가 오래 남은 곳 5개" |
| 시간 변화 | "서울 전역 최대 수심과 시각", "Optimized가 Reference보다 크게 빨라지지 않은 10분 구간" |
| 연구 실험 | "배수 보정계수에 따라 활성 Block 비율과 단축률이 어떻게 달라졌어?", "스레드 수를 줄이면 지연과 기한 초과가 어떻게 달라져?" |
| 실행 요약과 비교 | "이 실행의 계산 시간 단축률", "Reference와 수심이 같은지" |
| 답할 수 없는 질문 | 실측 수심 정확도, 하수관 막힘 같은 기록되지 않은 원인, 서울 밖 지역은 이유와 함께 답할 수 없다고 표시 |

'많다, 적다'처럼 기준 없는 표현은 분석 대상의 상위 또는 하위 25%로 해석하고, "200mm 이상"처럼 기준을 주면 그 값을 씁니다. 조건을 만족하는 지역이 없으면 조건을 완화하지 않고 없다고 답합니다. Regions에서 고른 구, 동, 사각형 영역은 "선택한 지역", 지도에서 고른 지점은 "이 지역"으로 분석합니다.

Solar가 질문을 요구 항목별 분석 계획으로 바꾸면 Python이 지표와 범위를 검증하고 계산합니다. 수심 변화나 배수능력 등 요청 항목이 계획에서 빠졌으면 계산 가능한 항목을 보완하고, 계산하지 못한 항목은 이유와 함께 표시합니다. 답변은 질문에 대한 결론과 수치 사이의 관계를 설명합니다. 서버는 문장별로 근거의 수치와 단위를 확인하고, 과도한 수치 나열이나 인과 단정을 걸러냅니다. 근거 ID와 단계 로그는 화면에 표시하지 않습니다.

지역 결과는 지도 옆의 간결한 표로 표시하고 **Wide view**에서 전체 열을 확인합니다. 실험 비교는 넓은 결과 화면에 자동으로 열립니다. 같은 값을 반복하는 막대 차트 대신 표의 정렬 열에 막대를 넣고, 시간 변화와 지표 사이의 관계는 차트로 보여 줍니다. **How this was calculated**에는 분석 실행, 공간 범위, 시각, 조건, 지표 정의와 자료의 한계가 나옵니다.

분석이 끝나면 결과 지역이 지도에 강조됩니다. **Show on the map**을 눌러야 분석 범위나 시각으로 이동합니다. 표의 지역 이름이나 산점도의 점을 누르면 그 지역이 선택되고, 시계열 차트나 표의 시각을 누르면 지도 시각이 이동합니다. 다른 실행을 지도에 열었다면 표의 지역을 선택할 때 분석 원본 실행을 다시 엽니다. 지도를 탐색해도 이미 완료한 분석의 실행과 기간은 바뀌지 않습니다.

강우 종료 후 침수 지속 시간은 지역 누적 강우가 사건 총량의 95%에 도달한 저장 시각부터 침수 면적이 그때의 10% 이하로 줄 때까지 잽니다. 그 뒤에도 약한 비가 이어질 수 있습니다. 기록 끝까지 줄지 않았다면 시간을 **이상**으로 표시합니다. 이는 지속 시간의 하한이며 실제 지속 시간 순위는 확정할 수 없습니다. 이런 지역이 포함된 산점도와 상관계수도 하한을 비교합니다.

한 분석은 Solar 요청 4회, 90초 안에서 끝나고 **Stop**으로 멈출 수 있습니다. 고칠 수 있는 계획 오류는 한 번 다시 계획하며, 끝내 실행할 수 없으면 이유를 보여 줍니다. 에이전트가 추가 시뮬레이션을 제안하면 조건을 확인한 뒤 **Run suggested simulation**을 눌러야 계산이 시작됩니다. **Save**를 누르면 History의 **Saved questions**에 남고 다시 열 때 Solar를 호출하지 않습니다. 저장된 분석은 저장 시각으로 구분합니다. Solar 키가 없거나 거부되면 Analysis에 원인이 표시되고, 지도와 통계, 계산, 내보내기는 그대로 쓸 수 있습니다.

분석 계산의 정확성과 Solar 평가는 리포지토리 루트에서 다음 명령으로 다시 확인합니다.

```bash
python scripts/check-analysis.py <극한 사건 Optimized 실행 ID>
python scripts/solar-cases.py <극한 사건 Optimized 실행 ID> --out planner
```

첫 명령은 Solar 없이 고정 계획을 실행해 독립 계산과 비교합니다. 둘째 명령은 실제 Solar API로 평가 질문 20개를 한 번씩 실행해 `docs/results/solar/planner/`에 기록합니다.

### What-if 연구

지도 아래 가운데의 Solar 창에서 현재 시각 이후를 가정한 실험을 요청합니다. **Ask Solar**에 "배수능력이 절반이면 비가 계속될 때 침수가 얼마나 넓어지는지"처럼 물으면, Solar가 조건을 정하고 서버가 지도에 열린 실행의 최근 저장 시각에서 분기해 계산합니다. 같은 기간을 현재 조건으로 이어 간 Baseline을 함께 계산하므로 두 결과의 차이를 바로 비교할 수 있습니다. 실행 중에는 입력창 테두리가 바뀌고 **Cancel**로 멈출 수 있습니다.

창을 펼치면 목표, 가설, 실험 조건, Baseline과 What-if의 침수 면적 비교와 결론이 보입니다. **Original**, **Baseline**, **What-if 1** 버튼으로 지도를 바꾸면 지도 위에 조건과 시각이 표시되고, **Back to original**로 원래 실행으로 돌아갑니다. **Auto research**가 켜져 있으면 실행 중인 시뮬레이션에서 비가 오고 침수 면적이 빠르게 늘 때 Solar가 실행당 한 번 스스로 연구를 시작합니다.

분기 계산은 저장된 시각까지의 수심만 읽고 미래 강우를 쓰지 않으며 원본 실행은 바꾸지 않습니다. 결과는 근사 모델의 가정 실험이며 실제 침수 예측이 아닙니다. 실험 수, Solar 요청 수, 기간 한도와 계산 스레드는 [아키텍처 문서](ARCHITECTURE.md#what-if-실행기와-solar-연구-에이전트)의 환경 변수로 바꿉니다.

## 강우 스트림 송수신

별도 송신기가 동결한 2022년 연구용 강우를 TCP로 보내고 수신기가 계산합니다. 대시보드의 Run simulation도 아래와 같은 송신기와 수신기를 시작합니다. TCP 경로를 실행하려면 `python -m antiflood.prepare`를 먼저 실행한 뒤, WSL 가상환경의 두 터미널에서 수신기와 송신기를 차례대로 시작합니다.

```bash
python -m antiflood.consumer --mode optimized --queue 4 --save-every 1
python -m antiflood.producer --experiment-window extreme --speed 60
```

`--experiment-window`의 기본값은 실측 극한 호우 `extreme`입니다. 대시보드와 벤치마크도 같은 [대표 실험 기간](../EXPERIMENT_WINDOWS.json)을 사용합니다. 사용자 지정 및 재개 시에는 `--start`와 `--end`를 함께 지정합니다. 두 값은 KST 10분 경계이며 종료 경계는 포함하지 않습니다. 송신기는 재생 시계에서 첫 구간이 끝난 뒤 첫 누적값을 보냅니다. `--speed 1`은 시작 후 10분, `--speed 60`은 10초에 첫 값을 보내며, `--speed 0`은 대기 없이 순서대로 보냅니다. 배속은 물리 시간과 누적 강우량에 영향을 주지 않습니다.

수신기는 Queue가 가득 차면 잠시 읽기를 기다립니다. 계산에 필요한 관측소의 강우가 미확정인 경우에는 해당 구간 전의 수심과 상태를 저장하고 종료합니다. 이후 구간은 자동으로 계산하지 않습니다. `--save-every`는 전체 수심의 저장 간격이며, 0은 구간 지표만 기록합니다. 수동 중단과 미확정 입력 모두 계산한 구간이 있으면 체크포인트를 남깁니다.

수신기의 `--mode`는 `reference`(Original Reference), `fair`(Fair Reference), `optimized` 중에서 고릅니다. `--block-cells`는 Fair Reference와 Optimized의 Block 한 변 격자 수(8, 16, 32 중 하나, 기본 16)이고, `--drainage-scale`은 서울 내부 시설 기반 배수능력에 곱하는 민감도 보정계수(0 초과 1 이하, 기본 1)입니다. 보정계수는 시설 기반 배수에서만 쓸 수 있으며, 서울 밖 가정 배수율에는 곱하지 않습니다. 대시보드 API의 실행 설정에도 같은 `drainage_scale`이 있습니다. 두 값은 실행의 `run.json`과 `stream.json`에 기록되고, 실제로 적용한 배수능력은 `drainage.npz`에 남습니다.

스트림 상태와 구간별 지표는 `outputs/streams/<스트림 ID>/`의 `stream.json`과 `metrics.ndjson`에, 끝난 계산 구간(Segment)의 목록은 `segments.ndjson`에, 수심은 일반 실행과 같은 형식으로 `outputs/frames/<실행 ID>/`에 저장됩니다. 대시보드 Simulation 패널의 **Rainfall input stream**에 최근 스트림의 Queue 길이, 처리 지연, 입력 속도와 처리 속도, 결측 대체가 2초마다 표시되고, **Open on the map**을 누르면 받는 중인 실행의 프레임이 타임라인에 이어 붙습니다. 수신기가 실행 중에 보여 주는 지연의 중앙값과 P95는 고정 크기 Histogram의 근사값(오차 6% 이내)입니다. 정확한 값은 `metrics.ndjson`을 다시 읽어 계산합니다. 실험 명령과 결과는 [연구 기록](RESEARCH.md#8-재현)에 있습니다.

수동 중단 뒤 `--resume <ID>`는 같은 데이터셋 SHA-256과 `--mode`, `--threads`, `--block-cells`, `--drainage-scale`, `--save-every`를 요구합니다. 송신은 원래 실행의 종료 경계를 유지한 채 체크포인트의 다음 구간 또는 이미 검증한 입력 경계에서 시작합니다. 재전송된 값은 검증한 뒤 한 번만 계산합니다. 미확정 입력으로 중단한 실행은 같은 입력으로 재생하면 같은 위치에서 멈춥니다. 기존 형식의 체크포인트는 새 입력과 연결할 수 없습니다.

## 최근 침수 빈도 조회

수신기는 10분 구간 계산이 끝날 때마다 5cm 이상 수심의 격자를 6·12·24시간 Window에 기록합니다. 수심 프레임을 끄는 `--save-every 0`에서도 최신 침수 Window는 남습니다. Window도 끄려면 수신기에 `--no-flood-windows`를 지정합니다.

`GET /api/streams/<스트림 ID>/flood-windows?hours=24&minimum_intervals=12`는 최근 24시간에 12구간 이상 침수된 격자의 전체 및 행정동별 비율을 반환합니다. 스트림 ID는 수신기 시작 출력이나 실행 정보에서 확인할 수 있습니다. 응답의 `as_of`는 마지막 계산이 끝난 시각이며, 행정동 순위에는 조건을 만족하는 격자가 있는 동만 순번을 붙입니다. 입력을 충분히 받기 전에는 `incomplete`와 확보 구간 수를 반환합니다. 공개 질의는 각 스트림의 최신 분석에 적용됩니다. [분석 조건과 결과](RESEARCH.md#42-현재-입력-침수-상태-스트림-마이닝)

## 범위와 가정

계산은 EPSG:5181의 30m 격자를 사용합니다. Optimized는 기본 16×16 격자 Block 단위로 유출 계산 생략 여부를 정하고, 100m Tile은 지도와 지점 조회에 씁니다. 기본 영역은 SGIS 서울시 경계와 격자 축마다 750m의 인접 지형을 포함합니다. 계산 영역과 행정경계는 지도에서 별도로 표시합니다. 사용자 지정 영역은 서울 주변 경도 126.7–127.2°, 위도 37.4–37.72° 범위에서 선택할 수 있습니다. 계산 배열은 최대 165만 셀입니다. DEM 결측이 있거나 유효 셀에서 가장 가까운 관측소까지 12km를 초과하면 실행을 거절합니다.

각 셀에는 가장 가까운 관측소의 10분 누적 강우를 일정한 강도로 분배합니다. 대시보드는 전체 47개 관측소에서 비교할 수 있는 주요 기간 다섯 개와 추정값을 포함한 보조 기간을 제공합니다. 주요 극한 호우는 8월 7일 22:10부터 8월 8일 23:10 직전까지이며, 8월 9일 07:10 직전까지 계산하려면 보조 기간 `extreme_extended`를 선택합니다. [대표 실험 기간](../EXPERIMENT_WINDOWS.json)

기본 배수능력은 시설 제원으로 추정한 값입니다. 서울시 셀은 지선 하수관 설계 강우강도 78.7mm/h를 쓰고, 빗물펌프장 배수구역 근사 범위는 자치구별 펌프 용량으로 제한합니다. 서울 밖 셀에는 가정 배수율(기본 5mm/h)을 적용합니다. 값은 `Dataset/processed/seoul_drainage_capacity_30m.tif`에서 읽으며, 계산 전에도 **배수능력** 레이어를 켜고 지도를 누르면 셀의 배수능력과 산정 근거를 볼 수 있습니다. 산정 방법은 [시스템 아키텍처](ARCHITECTURE.md#유효-배수능력)에 있습니다. 실제 배수량이나 시설 가동 기록이 아니며, 균일 가정 배수율을 고르면 이전처럼 모든 셀에 같은 값을 씁니다. 외곽 유출 허용은 바로 바깥의 DEM 표고를 이용하고 외부 유입은 모의하지 않습니다. 닫힌 외곽에서는 물이 영역 밖으로 나가지 않습니다. 실제 하수관망과 도로·연석·지하 진입부는 모의하지 않으며, 관측 수심과의 일치도는 검증하지 않았습니다.

## SFINCS subgrid 모델 (AntiFlood 2.0, 실험 단계)

WCA2D 엔진과 별도로 Deltares SFINCS `v2.5.0_Hautacam_release`를 subgrid 모드로 계산할 수 있습니다. 기존 계산 경로와 결과는 바꾸지 않으며, 대시보드에는 저장 결과로만 들어갑니다. 아래 명령은 WSL Ubuntu에서 저장소 루트를 기준으로 실행합니다.

```bash
sudo apt install gfortran autoconf automake libtool m4 pkg-config libnetcdf-dev libnetcdff-dev git make gdal-bin
bash scripts/build-sfincs.sh
python3 -m venv ~/.venvs/antiflood-sfincs
source ~/.venvs/antiflood-sfincs/bin/activate
python -m pip install hydromt_sfincs==2.0.0 netCDF4 pyflwdir pyshp python-dotenv ipython matplotlib openpyxl
export PYTHONPATH=src
```

빌드 스크립트는 태그의 커밋을 확인하고 `engine/sfincs/patches/`의 패치를 적용해 `~/sfincs/install`에 실행 파일과 `libsfincs.so`를 설치합니다. 패치는 XMI의 `update_until`이 10분 경계를 넘지 않게 하는 한 가지뿐이며 이유는 [엔진 안내](../engine/sfincs/README.md)에 있습니다. 다른 위치의 라이브러리는 `SFINCS_LIBRARY`, 스레드 수(1~12, 기본 8)는 `ANTIFLOOD_SFINCS_THREADS`로 지정합니다.

정적 모델은 두 구성 중 하나를 `--config`로 고릅니다. 기본값 `integrated`는 5m 재구성 지형, 건물, 도로, WorldCover 지표, 실폭하천, 관측 수위, 배수시설을 한 모델에 넣는 통합 구성입니다. `coarse_fallback`은 FABDEM 30m 지형과 균일 지표만 쓰는 대체 구성이며, 통합 구성의 자료가 없을 때 비교 기준으로 남겨 둡니다. 두 구성은 서로 다른 폴더에 쓰므로 한쪽을 만들어도 다른 쪽 결과를 덮어쓰지 않습니다.

| 단계 | 명령 | 결과 |
|---|---|---|
| 합성 검사 | `python scripts/check-sfincs.py` | 10개 합성 사례의 판정, `~/sfincs/checks/results.json` |
| 정적 모델(최종) | `python -m antiflood.sfincs_v2.prepare --name seoul_final` | `Dataset/processed/sfincs_v2/spatial_model/`(공통 2.5m 공간 모델)과 `seoul_final/` (동결된 최종 모델, 약 10분, 최대 7.7GB) |
| 정적 모델(대체) | `python -m antiflood.sfincs_v2.prepare --config coarse_fallback --name seoul_coarse` | `Dataset/processed/sfincs_v2/seoul_coarse/` (서울 전체 약 8분) |
| 지도 표시 자료 | `python -m antiflood.sfincs_v2.twin` | `spatial_model/display/`의 지형 COG와 건물 벡터 타일 |
| 사건 계산 | `python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final --run-id final_extreme --window extreme` | `outputs/runs/final_extreme/` |
| 대시보드 등록 | `python -m antiflood.sfincs_v2.publish outputs/runs/integrated_extreme` | `outputs/frames/<실행 ID>/`, History에 SFINCS subgrid로 표시 |

서울 전체 통합 모델은 16코어, 메모리 15GB인 WSL에서 736.6초가 걸렸고 최대 메모리는 9.7GB였습니다. 그중 공간 모델이 168.8초, HydroMT subgrid 생성이 482.6초입니다. 공간 모델은 입력 파일과 처리 버전이 같으면 다시 쓰고, `--force-spatial`은 공간 모델을 새로 만듭니다. 메모리가 부족하면 `--bbox minx miny maxx maxy`(EPSG:5181)로 작은 영역을 먼저 만들어 시험합니다.

`--window`는 [대표 실험 기간](../EXPERIMENT_WINDOWS.json)의 ID입니다. 계산은 사건 시작 24시간 전부터 스핀업합니다. 스핀업 동안 품질 코드가 없는 강우 구간이나 관측 수위가 빠진 구간이 있으면 값을 채우지 않고 마지막 결측 구간 뒤로 스핀업 시작을 늦춥니다. 사건 구간 안에서 강우나 경계 하천 수위가 빠지면 계산을 시작하지 않습니다. 관측 수위는 정적 모델을 만들 때 `river_cells.npz`에 저장하므로, 수위 원본을 고친 뒤에는 정적 모델을 다시 만들어야 계산에 반영됩니다.

사건 폴더의 `run_manifest.json`에는 엔진 커밋, 데이터 구성, 스핀업 물 수지, 구간별 지연의 p95와 최댓값, 엔진 시간 단계 수, 최대 메모리가 있습니다. `forcing.ndjson`은 엔진에 보낸 모든 강우 입력입니다. `budgets.csv`에는 구간별 강우와 손실, 순유출, 하천 경계와 계산 영역 가장자리의 유출입, 펌프와 배수 구역 배출량, 지표 저류 변화, 그리고 측정한 경계 유출입으로도 설명하지 못한 차이(`unresolved_residual_m3`)가 있습니다. `frames.nc`에는 수위, 셀 최저 지점 기준 수심, 5cm 이상 잠긴 세부 화소 비율과 엔진이 직접 쓴 저류량과 유속이 있습니다. 대시보드 지도는 상시 하천 수면을 침수에서 빼고 표시합니다. 통합 구성에서 빠진 자료와 그 영향은 [연구 기록](RESEARCH.md#38-sfincs-subgrid-엔진)에 있습니다.

대시보드의 2.5m 수심, 하천 수위, 유속, 건물, 재구성 지형 레이어는 `spatial_model/display/`와 통합 구성 실행 결과를 서버가 타일로 잘라 보냅니다. 대시보드 서버 환경에도 scipy가 필요하므로, 의존성이 바뀐 뒤에는 서버 가상환경에서 `python -m pip install -e .`를 다시 실행합니다. 2.5m 수심은 확대 13 이상에서만 보이고, 그보다 넓은 화면에서는 30m 셀의 저류량을 수심으로 환산해 보여 줍니다.

### 5m 재구성 지형

국토지리정보원 1:5,000 등고선과 표고점으로 SFINCS 계산 영역의 5m 지형을 만듭니다. 원본 ZIP은 `Dataset/raw/sfincs_v2/contours/`, `spot_heights/`, `river/`에 있어야 합니다. 보간은 QGIS의 `qgis:tininterpolation`을 `qgis_process`로 호출하므로 같은 WSL에 QGIS를 설치합니다. Ubuntu 24.04 저장소의 QGIS 3.34로 확인했습니다.

```bash
sudo apt install qgis python3-qgis qgis-providers
source ~/.venvs/antiflood-sfincs/bin/activate
export PYTHONPATH=src
python -m antiflood.sfincs_v2.terrain --workers 6
```

결과는 `Dataset/processed/sfincs_v2/terrain/`에 쓰고, 정규화한 입력과 타일별 중간 파일은 `~/.cache/antiflood/terrain/`(환경 변수 `ANTIFLOOD_TERRAIN_WORK`로 변경)에 둡니다. GeoPackage는 Windows 드라이브에서 잠금 문제가 생길 수 있어 중간 파일을 Linux 파일 시스템에 둡니다. 원본이 바뀌지 않으면 정규화 입력과 완료된 타일을 다시 쓰고, `--clean`은 타일만 지웁니다. 출력 사양과 한계는 [데이터셋 문서](../Dataset/README.md#재구성-지형-5m)에 있습니다. 통합 구성의 정적 모델은 이 지형을 Ground DEM으로 씁니다.

## 결과와 서버 설정

결과는 `outputs/frames/<실행 ID>/`에 저장됩니다. `run.json`에는 입력 지문, 계산 모드, 설정, 연결된 Reference, 실행 시간과 사건 최대 수심의 관측 기록 비교가 있습니다. 시각별 압축 `.npz`에는 수심과 Optimized의 Block 상태가, 동명의 `.json`에는 계산 시각, 수량, 계산 시간과 비교 지표가 있습니다. `block_map.npy`는 격자별 Block 번호, `maximum.npz`는 셀별 사건 최대 수심, `drainage.npz`는 셀별 배수능력과 출처 구분입니다. 지도 PNG는 요청에 따라 생성합니다. 저장한 분석은 `outputs/analyses/<분석 ID>.json`에 있으며 실행 결과 파일과 따로 관리합니다. 예전 `.npy`와 `.png` 실행도 다시 열 수 있습니다.

### 완료 실행을 NetCDF4로 저장

기존 가상환경 사용자는 저장소 루트에서 `python -m pip install -e .`를 실행해 `netCDF4` 의존성을 설치합니다. 완료 실행 ID로 다음 명령을 실행하면 해당 실행 폴더에 `simulation.nc`가 생깁니다.

```bash
python -m antiflood.netcdf_storage <실행-ID>
```

결과가 기본 `outputs/` 밖에 있다면 명령 앞에 `ANTIFLOOD_OUTPUT=/경로`를 지정합니다. 이 경로 아래에 `frames/<실행-ID>/`가 있어야 합니다. 명령은 완료 상태와 저장된 프레임 목록을 확인하고, 수심과 좌표를 대조한 뒤 파일을 공개합니다. 같은 이름의 파일이 있으면 그대로 보존하고 종료합니다.

기존 화면에서 완료 실행을 열면 지도와 저장 시각별 지역 통계가 유효한 NetCDF4 파일의 수심을 읽습니다. 파일이 없거나 사용할 수 없으면 기존 NPZ/NPY를 읽습니다. Block 상태와 사건 최대 수심 조회는 기존 파일을 사용합니다. 두 형식을 함께 보관하므로 실행 폴더의 전체 크기는 늘어납니다. [변환과 조회 검증](VALIDATION.md#9-netcdf4-저장과-조회-검증)

### 서버 설정

일반적인 시뮬레이션 설정은 대시보드에서 지정합니다. 서버 운영 설정은 선택적으로 `.env`에 둡니다.

| 환경 변수 | 용도 |
| --- | --- |
| `ANTIFLOOD_DATASET`, `ANTIFLOOD_OUTPUT` | 원본 데이터 및 결과 저장 경로 |
| `ANTIFLOOD_ENGINE` | 빌드된 계산 라이브러리 경로 |
| `ANTIFLOOD_PORT` | 수동 실행 시 포트. Windows 실행기는 8000 사용 |
| `ANTIFLOOD_FRAME_WAIT` | 결과 프레임을 발행한 뒤 다음 계산 전까지 기다리는 시간. 기본 0초이며 시연에서 진행을 늦출 때만 0~10초로 지정 |
| `UPSTAGE_API_KEY`, `UPSTAGE_MODEL` | 선택적인 분석 에이전트. 기본 모델 `solar-mini4`. 키가 정지되거나 거부되면 패널에 원인을 표시 |
| `ANTIFLOOD_DRAINAGE` | 서버 초기 격자의 배수 방식. `facility`(기본) 또는 `uniform` |

기존 배수율 GeoTIFF 환경 변수는 서버의 초기 기본 격자에 적용됩니다. 웹 실행은 화면에서 고른 배수 조건을 사용합니다. 시설 기반 배수에는 준비 명령이 내려받는 빗물펌프장 위치 파일(OA-21179)이 필요합니다. Solar 키가 없어도 계산과 지도 기능을 사용할 수 있습니다.
