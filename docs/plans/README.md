# AntiFlood 최종 개발 지침 (개정판)

## 목표

현재 AntiFlood의 아키텍처를 확정하고, 각 구성 요소에 적합한 강의 기술을 최소한으로 적용한 뒤 프로젝트를 완료한다. 새로운 알고리즘 연구나 성능 경쟁이 목적이 아니다.

대상: `jokebear117/AntiFlood`. 기존 계획에서 확인한 main 커밋은 `190a98a344fd0283876e7d4cf6b3ba4a59ff7f15`이다. 실행 시 실제 HEAD와 로컬 변경을 확인하고 최신 구현을 기준으로 한다. 이 커밋으로 강제 복원하지 않는다.

## 진행 순서

| Phase | 지침 | 목표 |
| --- | --- | --- |
| 1 | [01-architecture-freeze.md](01-architecture-freeze.md) | 현재 아키텍처와 개발 범위 확정 |
| 2 | [02-scientific-storage.md](02-scientific-storage.md) | NetCDF4/HDF5 과학 데이터 저장 적용 |
| 3 | [03-finalization.md](03-finalization.md) | 최소 통합 검증 및 문서 정리, 개발 종료 |

이 개정판은 기존 Phase 0~4 지침 전체를 대체한다. 특히 CPU Optimization 및 Adaptive Processing 지침은 폐기한다. 이전 지침과 충돌하면 이 개정판을 우선하되 저장소의 안전 규칙과 사용자 변경은 보존한다.

## 공통 원칙

- 공공데이터, 기존 TCP 스트림, Sliding/Decaying Window, Exact Bit Buffer, WCA2D, Block Skipping, OpenMP, Reduction, 대시보드와 분석 기능을 유지한다.
- 명시적 SIMD, 메모리 레이아웃 재설계, Adaptive Processing, Parallel Scan, MPI, Spark/Hadoop, GPU/OpenACC, Xarray 신규 도입은 범위 밖이다. 기존 컴파일 옵션도 그대로 둔다.
- 신규 핵심 개발은 NetCDF4 저장 및 이를 읽는 최소 코드에 한정한다. NetCDF4의 HDF5 기반 Chunking과 무손실 압축을 활용하되 별도 HDF5 백엔드를 만들지 않는다.
- 부분 조회 최적화, 자동 Chunk 튜닝, 저장 추상화 프레임워크, 실시간 NetCDF 동시 읽기/쓰기는 개발하지 않는다.
- 코드 구현을 우선한다. 검증은 변경 사항의 정상 동작과 데이터 보존을 확인하기 위한 최소 범위로 제한한다. 기존 연구 실험을 다시 수행하지 않는다.
- 원본 데이터, 기존 결과, 사용자 변경을 삭제하거나 덮어쓰지 않는다. 별도 요청 없이 commit/push/PR을 하지 않는다.
- 한 번에 한 Phase만 수행한다. 완료 조건을 충족하면 보고하고 종료한다. 다음 Phase를 자동으로 시작하지 않는다.

## 사용 방법

이 폴더를 `docs/plans/`에 복사한다. 이전 지침은 작업 대상으로 사용하지 않는다. 기존 사용자 파일을 임의 삭제하지 말고 필요시 별도로 보관한다. [SEND-PROMPTS.md](SEND-PROMPTS.md)의 해당 Phase 프롬프트를 Codex에 순서대로 전달한다.

본 문서는 개발 지침이다. 실제 코드 변경 또는 신규 성능 검증을 완료했다는 의미가 아니다.
