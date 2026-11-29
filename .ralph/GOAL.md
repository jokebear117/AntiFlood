# AntiFlood 완료 조건

2026년 11월 29일 사용자의 최종 개정 지침에 따른 목표다. 기준은 [최종 개발 명세](../docs/DEVELOPMENT_SPEC.md)다. 이전 G01–G16(지역별 Adaptive Time Stepping)과 A1–A7(선택적 영역 계산)은 폐기된 목표이며 완료 근거로 쓰지 않는다.

연구 질문: 대규모 시공간 강우 데이터가 지속적으로 유입되는 상황에서, 입력에 의해 변화하는 서울 전역의 침수 상태를 제한된 계산 자원으로 얼마나 빠르게 갱신 가능한가?

다음이 실제로 작동하면 완료다.

- Adaptive Time Stepping과 BFS 기반 영역 관리를 제거하고, 기존 Reference를 보존한다.
- Optimized 모드가 C++와 OpenMP 엔진에서 Zero-flow Block Skipping으로 계산한다.
- 대시보드에서 두 모드를 실행, 비교, 조회, 재생할 수 있다.
- 서울 전역의 Reference와 Optimized 실측 결과가 README와 의사결정 기록에 있다.

상태 문서의 항목별 VERIFIED 표기나 증빙 파일 생산은 완료 조건이 아니다. 성능이 기대보다 낮아도 결과를 그대로 기록하고 종료한다.
