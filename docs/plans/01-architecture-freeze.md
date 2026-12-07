# Phase 1. Architecture Freeze

## 목적

현재 구현을 최종 아키텍처로 확정한다. 추가 연구나 코드 리팩토링을 수행하지 않고, 과목의 개념과 기존 시스템의 대응 관계를 정리한다. 이후 Phase의 변경 범위를 과학 데이터 저장에 한정한다.

공통 규칙은 같은 폴더의 `README.md`를 따른다.

## 확정할 아키텍처

```text
Public Data / Preprocessing
    ↓
TCP Producer / Consumer, Stream Processing
    ↓
WCA2D + Block Skipping + OpenMP
    ↓
Scientific Data Storage (기존 저장 + NetCDF4 완료 결과)
    ↓
Analysis / FastAPI / MapLibre Dashboard
```

| 구성 요소 | 강의 개념 및 기존 기술 | 결정 |
| --- | --- | --- |
| 수집·전처리 | 공공데이터, 시공간 데이터 정렬 | 유지 |
| 스트림 | Sliding Window, Decaying Window, 제한된 Queue, Exact Bit Buffer | 유지 |
| 물리 계산 | WCA2D, Block Skipping | 유지 |
| 병렬 계산 | OpenMP 공유 메모리, Reduction, 기존 Scheduling | 유지 |
| 과학 데이터 관리 | NetCDF4/HDF5, 다차원 배열, 메타데이터, Chunking, 압축 | Phase 2에서 추가 |
| 분석·시각화 | 기존 Python 분석, FastAPI, MapLibre | 저장 조회 연결 외 유지 |
| 성능 평가 | 기존 Strong Scaling, Speedup, Efficiency, Scheduling 비교 | 기존 결과 활용 |

## 작업

1. `git status`, `git rev-parse HEAD`로 실제 작업 상태를 확인한다. 이전 계획의 SHA는 참고용이며 강제로 되돌리지 않는다.
2. 저장소의 작업 규칙과 `README.md`, `docs/ARCHITECTURE.md`, `docs/RESEARCH.md`, `docs/VALIDATION.md`, `docs/RUNNING.md`를 확인한다.
3. 저장 경로 (`frame_records.py`, `history.py`, `consumer.py`, `analysis.py` 등 실제 존재하는 파일)를 확인한다. 최신 구현에 NetCDF4가 이미 있다면 중복 구현하지 않고 필요한 연결만 식별한다.
4. 위 아키텍처와 실제 구현이 다른 경우 최신 코드에 맞춰 간단히 정리한다. 기존 기능과 신규 기능을 구분하고 Phase 2에서 수정할 최소 파일 및 재사용할 완료 실행 하나를 식별한다.
5. 기존 실험 결과를 확인한다. OpenMP 관련 새로운 실험, 빌드, 최적화 작업은 수행하지 않는다. 실제 동작에 영향을 주는 코드는 수정하지 않는다.

## 완료 조건

- 실제 기준선 SHA 및 로컬 변경 상태를 기록했다.
- 최종 데이터 흐름과 각 계층의 적용 기술을 정리했다.
- Phase 2의 최소 변경 범위와 검증용 기존 저장 결과를 확인했다. 결과가 없다면 작은 대표 실행 하나만 생성할 계획을 기록한다.
- 기존 엔진, 스트림 및 대시보드에 변경을 가하지 않았다.

산출물은 기존 문서 또는 짧은 Phase 인계 기록으로 충분하다. 별도의 대규모 감사 보고서를 만들지 않는다. 결과를 보고하고 종료한다. Phase 2는 자동 시작하지 않는다.
