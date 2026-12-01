# AntiFlood 개발 지침

화면을 바꾸기 전에 [디자인 명세](docs/design/DESIGN_SPEC.md)의 인터페이스 설계 원칙을 읽는다. 화면은 계기판처럼 보는 것만으로 상태를 알 수 있어야 하며, 정보를 지워도 사용자가 판단할 수 있는지를 기준으로 삼는다. UI는 흑백과 중립 회색으로 만들고 색은 데이터와 실제 상태 구분에만 쓴다. 사용자 문구는 영어이며, 글자 크기와 글꼴 역할은 디자인 명세의 표를 따르고 12px 이하 글자를 쓰지 않는다. 내부 변수명이나 기술 용어를 그대로 노출하지 않는다. 화면은 상단 헤더, 지도와 오른쪽 패널, 하단 강우 타임라인의 세 영역을 유지한다. AI 무지개 그라데이션은 AI가 질문을 처리하는 동안 입력창에만 표시한다. RE_CONNECT 디자인을 가져오지 않는다. 사용자 노출 요소는 제거, 통합, 필요할 때 표시, 항상 표시 순서로 판단한다. UI 문구와 Solar 응답에는 가운데 점(U+00B7, U+318D, U+30FB), em dash, en dash를 쓰지 않는다.

Solar는 질문의 요구 항목을 계획하고 계산된 관계를 해석하며, Python은 수치를 계산하고 UI는 표와 차트로 전달한다. 계산하지 못한 항목과 이유를 밝히고 표의 값을 본문에서 반복하지 않는다. 공간 분석은 지도와 연결하고 실험 비교는 넓은 결과 화면에 연다. 근거 ID와 단계 로그는 내부에 보존하고, 사용자는 계산 기준과 한계에서 범위, 지표 정의와 자료를 확인한다. 기록 종료로 끝까지 잴 수 없는 지속 시간은 하한으로 표시하며 실제 순위나 인과관계로 단정하지 않는다.

작업을 시작하기 전에 [최종 개발 명세](docs/DEVELOPMENT_SPEC.md)를 읽는다. 이 명세가 이전의 선택적 영역 계산과 지역별 Adaptive Time Stepping 지침보다 우선한다. 최종 계산 방식은 전체 격자 공통 CFL 시간 간격과 Zero-flow Block Skipping이며, Reference 계산 방식은 비교 기준으로 보존한다. [개발 및 자율 실행 지침](docs/AUTONOMOUS_DEVELOPMENT.md)은 이전 목표를 위한 기록이며, 최종 명세와 충돌하지 않는 운영 원칙만 참고한다.

분석 지표의 정의는 `src/antiflood/metrics.py`, 분석 계획의 스키마와 검증은 `analysis_plan.py`, 실행은 `analysis_executor.py`, 실험 기록 읽기는 `experiment_data.py`, Solar 단계 제어는 `agent.py`에 있다. 지표를 추가할 때는 `metrics.py`의 정의와 계산 함수만 고친다. 자치구와 행정동 경계와 격자 배정은 `src/antiflood/regions.py`, 파일 내보내기는 `src/antiflood/exports.py`에 있으며, 지도 패널과 Solar는 `analysis.py`의 같은 행정구역 집계 함수를 쓴다. 프론트엔드에서 수심을 다시 집계하지 않는다. 분석 계산을 바꾼 뒤에는 `python scripts/check-analysis.py <실행 ID>`로 독립 계산과 비교하고, 실제 Solar 확인은 대표 분석 한두 개로 끝낸다. 전체 평가(`scripts/solar-cases.py`)는 기능을 마친 뒤 한 번만 실행하고 반복 성공률 측정은 하지 않는다.

Optimized 엔진을 수정한 뒤에는 WSL에서 `python scripts/check-blocks.py`로 Reference와 수심이 같은지 확인한다. 송신기(`producer.py`), 수신 소비자(`consumer.py`), 강우 읽기(`data.py`)를 수정한 뒤에는 `python scripts/check-stream.py`로 스트림 결과가 파일 직접 읽기와 같은지, 중단 후 재개가 같은 결과를 내는지 확인한다. 실험 수치를 바꾸는 작업은 `docs/EXPERIMENTS.md`의 명령으로 다시 만들고, 성능 실험 중에는 `src/`를 수정하지 않는다.

모든 개발 작업을 시작하기 전에 [개발 원칙](docs/DEVELOPMENT_PRINCIPLES.md)을 읽고 프로젝트의 목적과 원칙을 준수한다. 이 문서는 구현의 단순성, 사용자 중심 설계, 자율적 개선, 필요한 범위의 검증, 기술적 정직성, 문서 품질을 판단하는 장기 기준이다.

작업 전 `git status`를 확인하고 기존 변경을 보존한다. 명시적인 사용자 요구사항과 기존의 유효한 프로젝트 제약을 지키며, 작업 범위 안에서 문제를 발견하고 개선한다. 현재 동작은 관련 코드와 데이터로 확인한다. 목표 달성에 필요한 변경과 검증을 마치면 작업을 종료한다.

필요에 따라 [실행 안내](docs/RUNNING.md), [시스템 아키텍처](docs/ARCHITECTURE.md), [구현 결정과 검증](docs/DECISIONS.md), [데이터 출처와 범위](Dataset/README.md)를 확인한다.

Ralph 실행은 `python scripts/ralph-loop.py`를 사용한다. 시작 전에 `.ralph/GOAL.md`, `STATE.md`, `PROMPT.md`, `HISTORY.md`를 읽는다. `ralph/` 브랜치에서 작업하며 완료 조건은 유지한다. 커밋은 외부 컨트롤러가 변경 파일을 검토한 뒤 수행한다. 원격 푸시는 별도 승인이 필요하다. 기본 6라운드, 라운드당 900초, 전체 5400초, 최대 2회 시도를 늘리거나 자동으로 새 실행을 시작하지 않는다. 상세 실행 결과와 복구 해시는 `.ralph/runtime/`에 보관한다.

## README 유지 관리

루트 `README.md`를 작성하거나 수정하기 전에 [README 작성 및 유지 규칙](docs/README_RULES.md)을 반드시 읽고 준수한다.

섹션 구성, 프로젝트 주제 문장, 문체, 시각적 표현 방식은 사용자가 확정한 문서 규격이다. 이 규격을 변경하려면 사용자 승인을 받는다.

구현 변경으로 README를 갱신할 때는 관련 내용만 수정하고 나머지 본문은 보존한다.

문체 예시가 필요하면 사용자가 확정한 [README의 프로젝트 주제 문장](README.md#프로젝트-주제)과 현재 [프로젝트 동기](README.md#프로젝트-동기)의 설명 순서를 참고한다.
