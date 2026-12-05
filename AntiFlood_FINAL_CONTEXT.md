# AntiFlood 데이터셋 작업 맥락

AntiFlood는 2022년 서울 강우를 순서대로 받아 30m 격자의 침수 상태를 갱신한다. WCA2D, 전체 격자 공통 CFL 시간 간격, Zero-flow Block Skipping, Reference 비교의 기준은 [최종 개발 명세](docs/DEVELOPMENT_SPEC.md)에 있다.

데이터셋 정비는 위치가 확인된 서울시 관측소 47곳을 대상으로 한다. OA-1168 정규 관측을 우선하고 OA-22715에서 같은 관측소와 시각에 해당하는 실제 관측을 보완한다. 관측으로 해결할 수 없는 결측은 오프라인에서 추정 가능 여부를 판단한다. 수신기는 이미 확정된 10분 강우와 이전 물리 상태로 계산하며, 필요한 입력이 없으면 직전 상태를 저장하고 멈춘다.

진행 상태와 확인 근거는 [DATASET_STATUS.md](DATASET_STATUS.md)에, 저장 경로와 재생성 방법은 [데이터셋 안내](Dataset/README.md)에 있다. 이전 입력으로 실행한 성능 결과는 [실험과 결과](docs/EXPERIMENTS.md)에 있다.
