# AntiFlood 개선 체크포인트

[개선 지침](EVOLUTION_GUIDE.md)에 따른 작업 상태다. 상세 근거는 연구 기록, 검증 기록, 커밋에 있고 여기에는 재개에 필요한 것만 둔다. 작업 브랜치는 `evolution/cycle-1`이며 main 병합과 push는 하지 않았다.

## 기준선 (2026-12-08, 커밋 77b2546)

구현에 참여하지 않은 감사 에이전트가 루브릭으로 매긴 예상 점수는 약 78/100이다(질문 19, 방법 20, 버린 것 22, 재현 10, 전달 7). 교수의 실제 평가와 같지 않다.

확인된 강점: README의 핵심 수치(성능 표, 7.8%, 2.8~40.4%, Solar 12/6/4, NetCDF4)가 `docs/results/`의 원시 파일과 맞는다. Block Skipping이 Fair Reference 대비 무손실이라는 주장은 커널 코드에서 성립한다.

감점 요인과 우선순위:

1. 대표 사건 다섯 개 중 네 개가 활성 Block 4% 이하라 80% 단축이 쉬운 조건에 치우쳤다. 배수를 낮추면 단축이 5.6%로 떨어진다.
2. 연구 질문의 직접적인 답인 입력 속도 실험(RESEARCH 4.6)과 배수, Block 크기 실험이 아직 이전 입력과 Original Reference 기준이다.
3. 입력이 1년 230만 행으로 작아 빅데이터 전제가 약하다(D-14).
4. 재현성: 데이터가 Git 밖에 있고, 4.3절과 4.6절은 커밋되지 않은 코드로 측정했다. `seoul_gauges_30m.npz`는 ZIP 시각이 들어가 다시 만들면 해시가 달라져 동결 검사 8개 중 하나를 재생성으로 통과할 수 없다.
5. Solar 답변과 표 문구가 한국어라 화면 영어 규칙과 맞지 않는다. Solar 평가는 질문당 한 번이다.

## 사이클 1: What-if 수치 잡음 판정 (완료)

문제: 습윤 프레임에서 같은 조건 분기가 원본과 최대 4.7cm 달랐고 원인이 미확인이었다. 처음부터 다시 계산해 원인을 가렸다. float64 상태로 이으면 2.2×10⁻⁷m 이하로 같고, float32 반올림이나 10⁻⁹m 섭동만으로 552~2,601개 격자가 최대 0.19m 달라진다. 서울 5cm 침수 면적 차이는 0.0027km² 이하였다. 이는 모델의 격자 단위 민감성이므로, 고치지 않고 작은 시나리오 차이를 잡음과 구분하게 했다.

변경: `whatif.py` 기준 실험에 섭동 쌍둥이 3개(`sensitivity`), `compare()`의 `noise`, `resolved`, `unresolved_districts`, `research.py`는 잡음보다 큰 자치구만 근거로 등록, 대시보드 도크에 잡음 안 표시, `check-whatif.py`는 격자별 1e-4m 대신 쌍둥이 잡음 폭으로 판정, `scripts/probes/whatif_sensitivity.py`와 [`results/whatif-sensitivity/`](results/whatif-sensitivity/).

검증: `check-whatif.py`가 `71bc1f38…`의 00002(차이 0)와 00100(면적 차이가 잡음 안)에서 PASS. 배수 0.9, 0.5배는 잡음의 16배 이상으로 효과 판정, 0.99배는 100번 프레임에서 잡음 판정. 실제 Solar 세션 1회에서 잡음을 넘은 세 구만 근거로 쓰였다. 브라우저 화면 확인은 하지 않았다.

한계: 2배 계수는 습윤 Snapshot 두 개의 시드 16개에서 정한 경험값이다. 기준 실험 시간이 약 3배다.

환경 메모: `Dataset/raw/dem`의 FABDEM 두 타일이 사라져 있어 WSL `/root/eval/repo/Dataset/raw/dem`에서 동결 해시가 같은 파일을 복사했다. WSL 명령은 Git Bash에서 `MSYS_NO_PATHCONV=1 wsl -d AntiFlood-Probe -- bash <wrapper>`로 실행한다.

## 다음 후보

1. 동결 입력의 호우 후보 211개 전체(또는 측정 전에 정한 층화 표본)를 Fair Reference와 Optimized로 계산해 단축률과 활성 Block 비율의 관계를 분포로 보고한다. 감점 1을 직접 다룬다.
2. 입력 속도 실험을 동결 입력과 Fair Reference로 반복 측정해 RQ3의 답을 현재 기준으로 바꾼다.
3. 활성 비율이 높을 때 Fair 경로로 전환하는 규칙(D-05). Block Skipping 변경이라 사용자 승인이 필요하다.
4. Solar 답변을 영어로 바꾸고 질문 반복 평가를 한다.
