# 최종 완성도 작업 재개 기록

2026년 12월 1일 사용자 요청으로 작업을 중단했다. 작업 브랜치는 `research/final-completion`이며 원격에 푸시하지 않았다. 이 파일은 작업이 끝나면 지운다.

## 끝난 것

- Phase 1: 수치적, 비트 단위 동일성 분리(`comparison.verify_runs`), IoU 미정의 통일, 활성 Block 비율 두 지표. 기존 다섯 사건을 저장 프레임으로 재검증해 `docs/results/stream/summary.json`에 반영했다.
- Phase 2: 고정 크기 실행 요약(`stream.StreamStats`, `LogHistogram`), Segment 디스크 기록(`segments.ndjson`), checkpoint 형식 2. `scripts/check-summary.py`, `scripts/check-stream.py` 통과.
- Phase 3: `--block-cells`(8, 16, 32), `--drainage-scale`(0 초과 1 이하). `scripts/check-blocks.py`로 세 크기 모두 Reference와 비트 단위 동일.
- Phase 5 코드: 같은 호출 반복 시 도구 없이 답하게 하는 종료 규칙, 필드 이름과 단위 정리, 스트림 실행 설정 복원, `comparable_runs`, 스키마 압축(커밋 `5fa895f`). 실제 Solar 재평가는 아직 하지 않았다.
- CPU 스레드 실험(전원 연결, 18개 실행 완료): `docs/results/resource-scaling/runs.jsonl`. 문서 초안은 `docs/EXPERIMENTS.md` RQ3 보완 실험 절에 있다. 보고서(`summary.json`, `threads.png`)는 아직 만들지 않았고, 초안의 "비트 단위 동일" 문장은 보고서 결과로 확인해야 한다.
- 배터리 상태에서 측정한 기록은 `docs/results/battery-aborted/`에 보관했다(D-65).

## 중단된 것

- Block 크기 실험: 1회차 8개 실행과 2회차 일부(총 11개)를 마쳤다. 기록은 `docs/results/block-size/runs.partial.jsonl`. 반복 순서가 끊겼으므로 처음부터 다시 실행한다.
- 12월 1일 02:11에 Block 실험을 처음부터 다시 시작했으나 극한 Reference 1회차(147.97초) 하나만 마치고 사용자 요청으로 다시 멈췄다. 이 한 줄과 프레임은 worktree의 `docs/results/block-size/runs.jsonl`과 `outputs/frames`에 남아 있으니, 재개할 때 지우고 Block 실험을 처음부터 실행한다.
- 배수 민감도 실험, 연간 메모리 검증, Solar 최종 평가, clean checkout 검증, README와 EXPERIMENTS 최종 정리는 시작하지 않았다.

## 다시 시작하는 방법

전원을 연결한 상태에서(스크립트가 배터리면 기다린다) 다른 작업을 띄우지 않고 실행한다. 실험은 커밋한 코드를 꺼낸 worktree에서 돌린다.

```bash
git worktree add --detach <worktree 경로> a0dce18   # 실험 코드 커밋. 엔진 .so를 build/engine-linux/에 복사
# WSL 가상환경에서
export PYTHONPATH=<worktree>/src ANTIFLOOD_DATASET=<저장소>/Dataset ANTIFLOOD_OUTPUT=<저장소>/outputs
cd <worktree>
mkdir -p docs/results/resource-scaling && cp <저장소>/docs/results/resource-scaling/runs.jsonl docs/results/resource-scaling/
python scripts/stream-experiment.py blocks      # 약 45분
python scripts/stream-experiment.py drainage    # 약 1시간
python scripts/stream-experiment.py report
python scripts/stream-experiment.py memory      # 약 1시간, 이 동안 Solar 평가와 clean checkout 검증
python scripts/stream-experiment.py report
```

보고서 단계는 이 저장소의 최신 `scripts/stream-experiment.py`로 다시 돌려도 된다(측정이 아니라 집계다). 이후 worktree의 `docs/results/{resource-scaling,block-size,drainage-sensitivity,stream}`을 저장소로 복사한다.

Solar 평가: `python scripts/solar-cases.py 00068f3409834941b21e6d1b39ba826e --out final` (배수 실험이 끝난 뒤. `comparable_runs`가 그 실행들을 근거로 쓴다).

## 확인된 중간 결과

- CPU 스레드(극한 정점 8시간, 2초 주기, 중앙값): 계산 시간 Reference/Optimized 1스레드 150.85/121.42초, 2스레드 96.01/73.08초, 4스레드 59.08/42.71초. 단축 19.5%, 23.9%, 27.8%. 2초 기한을 모두 지킨 조건은 4스레드 Optimized뿐.
- Block 크기 1회차(전원 연결): 극한 Reference 153.8초, 8×8 100.59초, 16×16 102.99초, 32×32 115.6초. 국지 Reference 11.64초, 8×8 2.71초, 16×16 2.28초, 32×32 2.22초.
