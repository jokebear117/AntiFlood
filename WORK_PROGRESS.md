# AntiFlood 작업 인계

현재 단계는 Phase 2다. 세 계산 모드와 TCP 통합의 독립 검증을 통과한 뒤 Phase 3의 알고리즘 실험을 시작한다. 완료 상태와 증거는 [SYSTEM_STATUS.md](SYSTEM_STATUS.md)에 적는다.

- 통합 브랜치 `codex/antiflood-system`, 체크아웃 `C:/Users/seong/.codex/worktrees/antiflood-system/AntiFlood`
- 사용자 원본 `C:/Users/seong/Documents/ChatGPT/AntiFlood`. 기준 HEAD `d5f6ec05df4851b10f2b018ed6d5e95435c143f8`의 미커밋 데이터셋 관련 변경을 통합 브랜치의 `5d3db58`에 복제했다. 원본 브랜치·작업 트리와 로컬 입력을 그대로 두고 원격에 푸시하지 않는다.
- 구현 브랜치 `codex/antiflood-engine`, `codex/antiflood-dashboard`, `codex/antiflood-consumer`. 중단 뒤에는 각 브랜치의 마지막 커밋과 미커밋 변경부터 확인한다.
- WSL 배포판 `AntiFlood-Probe`, Python `/root/.venvs/antiflood/bin/python`. 통합 트리의 `src`를 `PYTHONPATH`에 지정하고 `ANTIFLOOD_DATASET`은 원본 체크아웃의 `Dataset`을 읽도록 지정한다. 출력은 새 경로를 쓴다.
- Phase 2의 서울 극한 3모드 출력은 WSL `/root/antiflood-system-evidence-20261206/`에 있다. 합성·대시보드·입력·재개 검사와 전체 극한 비교는 통과했고, 고정 코드에 대한 독립 통합 감사가 남았다. [실행 증거](system-audit/REGRESSION_RESULTS.json)
- 실험 단계는 극한 기간의 Optimized 프레임을 재사용한다. 무강우와 국지성 호우를 비교에 쓰고 광역 장시간 호우는 별도 최종 확인용으로 남긴다. 관측이 짧아 완성할 수 없는 Window는 결과에서 구간 부족으로 표시한다.

요청 원문은 `C:/Users/seong/.codex/attachments/7921db08-86c2-4b10-8d7a-d5c1912fb730/붙여넣은 텍스트.txt`와 `C:/Users/seong/.codex/attachments/da090868-c133-4e3e-9c54-d42134e534a6/붙여넣은 텍스트.txt`에 있다.

