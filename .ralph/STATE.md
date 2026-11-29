# 현재 상태

- 상태: DONE (2026-11-29 최종 개정, 외부 세션에서 직접 구현)
- 계산 방식: Reference와 Optimized(Zero-flow Block Skipping). Adaptive Time Stepping과 BFS 영역 관리는 제거했다.
- 서울 전역 실측: Reference 98.57초, Optimized 64.78초. 유출 커널 호출 62.6% 감소, 모든 시각 RMSE 0mm. 근거와 조건은 docs/DECISIONS.md 13절.
- 저장 결과: Reference 64ff04748e1d4431b4305b9b18d3bb2e, Optimized 4117c1536ce249c688460d40abcb44de.
- 엔진 확인 명령(WSL, 저장소 루트): ~/.venvs/antiflood/bin/python scripts/check-blocks.py
- 작업 브랜치: ralph/adaptive-time-stepping. 원격 푸시와 병합은 하지 않았다.
- 이전 G01–G16 상태 표는 폐기된 목표이므로 삭제했다. 과거 라운드 기록은 HISTORY.md와 runtime/에 남아 있다.
