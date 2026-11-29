# 현재 상태

- 상태: DONE (2026-11-29 최종 개정, 2026-11-30 분석 에이전트 추가. 외부 세션에서 직접 구현)
- 계산 방식: Reference와 Optimized(Zero-flow Block Skipping, Receiver Boundary Skipping, Loop Fusion). Adaptive Time Stepping과 BFS 영역 관리는 제거했다.
- 서울 전역 실측: Reference 98.47초, Optimized 63.01초. 유출 커널 호출 62.6%, 수평 유량 반영 59.4% 감소, 모든 시각 RMSE 0mm. 근거와 조건은 docs/DECISIONS.md 14절.
- 저장 결과: Reference e0f3bfe9ecde4662bc64ab9e77dfdb2f, Optimized c66e3f28ccb94e37836ae93c8b3fa5b4.
- 분석 에이전트: src/antiflood/analysis.py(도구), src/antiflood/agent.py(Solar Loop). 실제 Solar API 호출은 키 정지(크레딧 부족)로 아직 확인하지 못했다. docs/DECISIONS.md 15절.
- 엔진 확인 명령(WSL, 저장소 루트): ~/.venvs/antiflood/bin/python scripts/check-blocks.py
- 과거 라운드 기록은 HISTORY.md와 runtime/에 남아 있다.
