# AntiFlood 작업 인계

Phase 2와 Phase 3을 완료했다. Phase 2는 `0c643c7`에서 독립 검증을 통과했다. Phase 3은 `34de301`의 실제 수신기에 Exact Bit Buffer를 연결하고 별도 사건 검증, TCP 재시작, 서울 전역 물리 상태 대조를 마쳤다. 확인 범위와 선택 기준은 [시스템 상태](SYSTEM_STATUS.md)와 [스트림 마이닝 상태](STREAM_MINING_STATUS.md)에 있다.

- 통합 브랜치 `codex/antiflood-system`, 체크아웃 `C:/Users/seong/.codex/worktrees/antiflood-system/AntiFlood`
- 사용자 원본 `C:/Users/seong/Documents/ChatGPT/AntiFlood`. 기준 HEAD `d5f6ec05df4851b10f2b018ed6d5e95435c143f8`의 미커밋 데이터셋 관련 변경을 통합 브랜치의 `5d3db58`에 복제했다. 원본 브랜치·작업 트리와 로컬 입력을 그대로 두고 원격에 푸시하지 않는다.
- 구현 브랜치 `codex/antiflood-engine`, `codex/antiflood-dashboard`, `codex/antiflood-consumer`. 중단 뒤에는 각 브랜치의 마지막 커밋과 미커밋 변경부터 확인한다.
- WSL 배포판 `AntiFlood-Probe`, Python `/root/.venvs/antiflood/bin/python`. 통합 트리의 `src`를 `PYTHONPATH`에 지정하고 `ANTIFLOOD_DATASET`은 원본 체크아웃의 `Dataset`을 읽도록 지정한다. 출력은 새 경로를 쓴다.
- Phase 2의 서울 극한 3모드 출력은 WSL `/root/antiflood-system-evidence-20261206/`에 있다. 추가 4개 기간의 Optimized 프레임도 같은 경로에 저장했다. 기간과 실행을 묶은 기록은 그 안의 `experiments/captures`에 있다. [실행 증거](system-audit/REGRESSION_RESULTS.json)
- Phase 3 정확한 버퍼는 `217b086`, 희소 슬롯 대안은 `e9dbffb`에 있다. `scripts/check-flood-windows.py`가 밀집 이력의 618개 Window와 재시작을 대조했다. 실험 스크립트의 별도 브랜치는 `codex/antiflood-mining-experiment`다.
- Phase 3의 새 실운영 서울 극한 실행은 WSL `/root/antiflood-mining-live-20261206/`에 있다. 실행 환경과 검증 경로는 [재현 명령](docs/STREAM_MINING.md#재현)과 [결과 파일](docs/results/stream-mining/live.json)에 있다.

요청 원문은 `C:/Users/seong/.codex/attachments/7921db08-86c2-4b10-8d7a-d5c1912fb730/붙여넣은 텍스트.txt`와 `C:/Users/seong/.codex/attachments/da090868-c133-4e3e-9c54-d42134e534a6/붙여넣은 텍스트.txt`에 있다.

