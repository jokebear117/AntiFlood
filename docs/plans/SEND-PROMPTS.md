# Codex 전달용 프롬프트 (개정판)

`docs/plans/`에 개정 지침을 배치했다고 가정한다. 각 프롬프트는 해당 Phase를 시작할 때 별도로 전달한다. 기존 5단계 지침은 더 이상 사용하지 않는다.

## Phase 1

```text
AntiFlood의 최종 개발 범위를 확정한다. docs/plans/README.md와 docs/plans/01-architecture-freeze.md를 읽고 Phase 1만 수행해라.

최신 HEAD와 기존 구현을 확인하고 현재 아키텍처를 확정해라. 강의에서 배운 개념과 실제 구현을 대응시키고, 신규 개발은 NetCDF4 기반 과학 데이터 저장 및 최소 조회 연결로 제한해라. 기존 OpenMP, WCA2D, Block Skipping, 스트림 처리, 분석 및 대시보드는 유지한다.

새로운 최적화 연구, SIMD, Adaptive Processing, Parallel Scan, 리팩토링이나 성능 실험은 수행하지 마라. 기존 코드를 변경하지 않고 Phase 2에 필요한 최소 변경 범위와 사용할 저장 결과를 기록해라. 결과 보고 후 종료하고 다음 Phase를 시작하지 마라.
```

## Phase 2

```text
Phase 1 인계와 docs/plans/README.md, docs/plans/02-scientific-storage.md를 읽고 Phase 2만 수행해라.

기존 완료 실행의 NetCDF4 저장 기능을 구현하고 HDF5 기반 기본 Chunking, 무손실 압축, 시공간 좌표 및 메타데이터를 적용해라. 기존 공통 수심 조회 경로에 연결하여 실제 기존 기능에서 읽을 수 있게 해라. 기존 NPZ/NPY, 실시간 저장, 체크포인트, OpenMP 계산 엔진 및 분석 알고리즘은 유지한다.

별도 HDF5 백엔드, Xarray, 범용 저장 추상화, 부분 조회 전용 최적화, 자동 Chunk 튜닝, SIMD 등은 개발하지 마라. 원본과 수심 정합성 및 기존 기능을 확인하고, 동일 데이터의 저장 크기와 대표 프레임 조회 시간만 간단하게 비교해라. 기존 시뮬레이션과 성능 실험을 반복하지 마라.

완료 조건을 충족하면 구현, 사용 방법, 검증 결과와 한계를 보고하고 종료해라. Phase 3은 자동 시작하지 마라.
```

## Phase 3

```text
이전 Phase 결과와 docs/plans/README.md, docs/plans/03-finalization.md를 읽고 최종 마무리를 수행해라.

확정된 아키텍처, NetCDF4 저장 및 기존 조회 경로, 기존 기능의 대표 동작을 확인해라. 이전 검증과 OpenMP 실험 결과를 재사용하고 필요한 검사만 추가해라. 기존 README의 프로젝트 주제와 구조를 유지하며 실제 적용 기술과 검증 결과만 문서화해라. 5분 발표용 개요와 핵심 수치를 정리해라.

새 기능, 추가 최적화, 대규모 리팩토링이나 반복 실험을 하지 마라. 남은 한계와 미검증 항목을 명시하고 최종 결과를 보고한 뒤 개발을 종료해라.
```
