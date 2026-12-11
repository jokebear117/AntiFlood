# AntiFlood 문서

| 문서 | 내용 |
| --- | --- |
| [RUNNING.md](RUNNING.md) | 설치, 데이터 준비, 실행, 연구 결과 재현, 주요 오류 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 현재 시스템의 구성 요소, 계산 경로, 저장 형식, API |
| [RESEARCH.md](RESEARCH.md) | 연구 질문, 데이터 특성, 알고리즘 선정 근거, 실험 결과, 한계 |
| [VALIDATION.md](VALIDATION.md) | 수치 일치, 스트림, 복구, 마이닝 검증과 독립 감사, 알려진 문제 |
| [DISTRIBUTED_PROCESSING.md](DISTRIBUTED_PROCESSING.md) | MPI와 OpenMP 적용 조사 (진행 중) |
| [design/DESIGN_SPEC.md](design/DESIGN_SPEC.md) | 대시보드 인터페이스 설계 원칙 |
| [figures/](figures/) | 시스템 아키텍처 그림과 원본 HTML |

데이터 출처와 동결 입력은 [Dataset/README.md](../Dataset/README.md), 데이터셋 감사의 원시 근거는 [dataset-audit/](../dataset-audit/), 실험 기간 정의는 [EXPERIMENT_WINDOWS.json](../EXPERIMENT_WINDOWS.json)에 있다.

## 결과 폴더

`results/`의 하위 폴더 이름은 `src/antiflood/experiment_data.py`와 검사 스크립트가 직접 읽으므로 바꾸지 않는다. 이전 입력(OA-1168과 최근접 대체)과 Original Reference로 측정한 폴더는 현재 동결 입력의 성능 결과가 아니다.

| 폴더 | 내용 | 기준 |
| --- | --- | --- |
| [eda/](results/eda/) | 강우 탐색 분석과 대표 사건 선택 | 이전 입력 |
| [stream/](results/stream/) | 대표 사건별 구간 기록, 입력 속도 실험 | 이전 입력, Original Reference |
| [block-size/](results/block-size/) | Block 크기 비교 | 이전 입력 |
| [drainage-sensitivity/](results/drainage-sensitivity/) | 배수 보정계수 민감도 | 이전 입력 |
| [resource-scaling/](results/resource-scaling/) | 스레드 수 비교 | 이전 입력 |
| [battery-aborted/](results/battery-aborted/) | 배터리 전환으로 무효가 된 스레드 실험. 수치로 쓰지 않는다 | 무효 |
| [stream-mining/](results/stream-mining/) | Exact Bit Buffer 선택과 실제 수신기 결과 | 동결 입력 |
| [fair-events/](results/fair-events/) | 대표 사건별 Fair Reference와 Optimized의 첫 시간 비교. 첫 반복만 수심을 저장해 final-timing으로 대체 | 동결 입력, 대체됨 |
| [final-timing/](results/final-timing/) | 지형 정렬 뒤 모든 반복의 수심을 저장한 재측정. README 성능 표의 원본 | 동결 입력 |
| [openmp/](results/openmp/) | 스레드 수, 스케줄, 메모리 대역폭 실험 | 동결 입력, 정렬 전 지형 |
| [boundary/](results/boundary/) | 서울 경계 밖 배수 가정의 민감도. `-aligned`가 현재 지형 | 동결 입력 |
| [final-review/](results/final-review/) | 지형 정렬 수정 뒤 회귀 검사와 대표 결과 | 동결 입력 |
| [netcdf4/](results/netcdf4/) | 완료 실행의 NetCDF4 저장 크기와 읽기 시간 | 동결 입력 |
| [solar/](results/solar/) | Solar 분석 평가. 라운드별 상태는 [연구 기록 4.10절](RESEARCH.md#410-solar-분석-평가) | 회차마다 다름 |
| [system-audit/](results/system-audit/) | Phase 2 시스템 감사의 회귀 결과 | 동결 입력 |
| [independent-audit/](results/independent-audit/) | `d5f6ec0` 독립 검증의 판정과 근거 | 이전 입력 |
