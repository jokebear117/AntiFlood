# AntiFlood 개발 지침

## 작업 원칙

작업 전 `git status`를 확인하고 기존 변경을 보존한다. 현재 동작은 관련 코드와 데이터로 확인하고, 요구사항을 만족하는 가장 단순한 변경을 고른다. 목표 달성에 필요한 변경과 검증을 마치면 작업을 끝낸다.

실험과 문서에서 확인한 사실, 추정, 미검증을 구분한다. Reference와 Optimized의 일치는 두 계산의 일치도이며 실제 침수 예측 정확도가 아니다. 병렬 처리는 노트북 한 대의 멀티코어 CPU이며 분산 클러스터라고 주장하지 않는다. 30m 격자는 물리 계산, 16×16 Block은 유출 계산 생략, 100m Tile은 지도 표시 단위다.

## 변경하지 않는 것

다음은 별도 요청 없이 바꾸지 않는다. WCA2Dv1 물리 모델, Original Reference, Fair Reference, Zero-flow Block Skipping, 전체 격자 공통 CFL 시간 간격, TCP Producer와 Consumer, Exact Bit Buffer, 동결 데이터셋(`Dataset/`, SHA-256 `dd29a864…`), 대시보드 디자인, 공개 API, Python 모듈 경로, 빌드와 실행 구조. `docs/results/`의 하위 폴더와 `dataset-audit/`의 데이터 파일, `EXPERIMENT_WINDOWS.json`은 코드가 직접 읽으므로 옮기거나 이름을 바꾸지 않는다. 성능 실험 중에는 `src/`를 수정하지 않는다.

## 화면

화면을 바꾸기 전에 [디자인 명세](docs/design/DESIGN_SPEC.md)를 읽는다. 화면은 계기판처럼 보는 것만으로 상태를 알 수 있어야 하며, 정보를 지워도 사용자가 판단할 수 있는지를 기준으로 삼는다. UI는 흑백과 중립 회색으로 만들고 색은 데이터와 실제 상태 구분에만 쓴다. 사용자 문구는 영어이며, 글자 크기와 글꼴 역할은 디자인 명세의 표를 따르고 12px 이하 글자를 쓰지 않는다. 내부 변수명이나 기술 용어를 그대로 노출하지 않는다. 화면은 상단 헤더, 지도와 오른쪽 패널, 하단 강우 타임라인의 세 영역을 유지한다. AI 무지개 그라데이션은 AI가 질문을 처리하는 동안 입력창에만 표시한다. RE_CONNECT 디자인을 가져오지 않는다. 사용자 노출 요소는 제거, 통합, 필요할 때 표시, 항상 표시 순서로 판단한다. UI 문구와 Solar 응답에는 가운데 점(U+00B7, U+318D, U+30FB), em dash, en dash를 쓰지 않는다.

## 분석 계층

Solar는 질문의 요구 항목을 계획하고 계산된 관계를 해석하며, Python은 수치를 계산하고 UI는 표와 차트로 전달한다. 계산하지 못한 항목과 이유를 밝히고 표의 값을 본문에서 반복하지 않는다. 공간 분석은 지도와 연결하고 실험 비교는 넓은 결과 화면에 연다. 근거 ID와 단계 로그는 내부에 보존하고, 사용자는 계산 기준과 한계에서 범위, 지표 정의와 자료를 확인한다. 기록 종료로 끝까지 잴 수 없는 지속 시간은 하한으로 표시하며 실제 순위나 인과관계로 단정하지 않는다.

분석 지표의 정의는 `src/antiflood/metrics.py`, 분석 계획의 스키마와 검증은 `analysis_plan.py`, 실행은 `analysis_executor.py`, 실험 기록 읽기는 `experiment_data.py`, Solar 단계 제어는 `agent.py`에 있다. 지표를 추가할 때는 `metrics.py`의 정의와 계산 함수만 고친다. 자치구와 행정동 경계와 격자 배정은 `regions.py`, 파일 내보내기는 `exports.py`에 있으며, 지도 패널과 Solar는 `analysis.py`의 같은 행정구역 집계 함수를 쓴다. 프론트엔드에서 수심을 다시 집계하지 않는다. What-if 분기 계산과 기준 실험 비교는 `whatif.py`, Solar 연구 세션과 자율 시작은 `research.py`에 있다. 분기는 Snapshot 프레임만 읽고 원본 실행 파일을 바꾸지 않는다.

## 검증

필요한 범위만 검증한다. 전체 성능 실험은 실험 수치를 바꾸는 작업에서만 다시 실행한다.

- Optimized 또는 Fair Reference 엔진을 수정한 뒤: WSL에서 `python scripts/check-blocks.py`
- 송신기(`producer.py`), 수신기(`consumer.py`), 강우 읽기(`data.py`)를 수정한 뒤: `python scripts/check-stream.py`
- 분석 계산을 바꾼 뒤: `python scripts/check-analysis.py <실행 ID>`. 실제 Solar 확인은 대표 분석 한두 개로 끝내고, 전체 평가(`scripts/solar-cases.py`)는 기능을 마친 뒤 한 번만 실행한다.
- What-if 실행기(`whatif.py`)를 수정한 뒤: WSL에서 `python scripts/check-whatif.py <실행 ID>_<프레임>`. 현재 엔진으로 계산한 실행을 써야 같은 조건 분기가 일치한다.
- 동결 입력 확인: `python scripts/check-frozen-inputs.py`

나머지 검사와 근거 파일은 [검증 기록](docs/VALIDATION.md#7-재현-방법과-근거-파일), 실험 명령은 [연구 기록](docs/RESEARCH.md#8-재현)에 있다.

## 문서

| 문서 | 역할 |
| --- | --- |
| [docs/RUNNING.md](docs/RUNNING.md) | 설치와 실행 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 현재 시스템 설계 |
| [docs/RESEARCH.md](docs/RESEARCH.md) | 연구 질문, 데이터, 알고리즘 선정 근거, 실험 결과 |
| [docs/VALIDATION.md](docs/VALIDATION.md) | 검증, 독립 감사, 알려진 문제 |
| [docs/DISTRIBUTED_PROCESSING.md](docs/DISTRIBUTED_PROCESSING.md) | MPI와 OpenMP 조사 (진행 중, 완료 전까지 내용 유지) |
| [Dataset/README.md](Dataset/README.md) | 데이터 출처와 동결 입력 |

새 실험 결과는 `docs/results/`에 원시 기록을 두고 해석은 RESEARCH.md, 검증은 VALIDATION.md 한 곳에만 쓴다. 작업 상태 문서나 중간 감사 보고서를 따로 만들지 않는다.

## README 유지 관리

루트 `README.md`를 작성하거나 수정하기 전에 [README 작성 및 유지 규칙](docs/README_RULES.md)을 반드시 읽고 준수한다.

섹션 구성, 프로젝트 주제 문장, 문체, 시각적 표현 방식은 사용자가 확정한 문서 규격이다. 이 규격을 변경하려면 사용자 승인을 받는다.

구현 변경으로 README를 갱신할 때는 관련 내용만 수정하고 나머지 본문은 보존한다.

문체 예시가 필요하면 사용자가 확정한 [README의 프로젝트 주제 문장](README.md#프로젝트-주제)과 현재 [프로젝트 동기](README.md#프로젝트-동기)의 설명 순서를 참고한다.
