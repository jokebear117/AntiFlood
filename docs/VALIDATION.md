# AntiFlood 검증 기록

이 문서는 AntiFlood의 계산과 스트림이 주장대로 동작하는지 확인한 범위, 독립 감사의 판정, 아직 남은 결함을 정리한다. 실험 수치와 해석은 [연구 기록](RESEARCH.md)에 있다.

판정 표기는 감사 문서의 용어를 따른다. **확인**은 직접 재현하거나 독립 계산으로 대조한 경우, **미검증**은 확인하지 못한 경우다. 정확성은 Reference와 Optimized 사이의 일치, 또는 저장 수심을 입력으로 한 집계의 일치를 뜻하며 실제 침수 관측과의 일치가 아니다.

## 1. 물리 계산의 수치 일치

**세 모드의 비트 단위 일치를 확인했다.** Original Reference, Fair Reference, Optimized는 같은 입력에서 매 단계의 수심, 누적 최대 수심, 시간 간격이 float64 비트 단위로 같았다. 강우량, 배수량 같은 물수지 진단 합계는 OpenMP reduction의 덧셈 순서 때문에 실행마다 단계당 약 2.1×10⁻¹¹m³ 이하로 달라지며, 수심 계산에는 쓰이지 않는다.

| 확인 범위 | 결과 | 근거 |
| --- | --- | --- |
| 프로젝트 검사, Block 8, 16, 32 × 스레드 1, 4 | 무강우, 부분 및 전체 활성, Block 경계 너머 유동, 잔류수, NoData, 열린 경계에서 세 모드 일치 | `scripts/check-blocks.py` |
| 반증 검사, 불규칙한 1,591셀 격자 | 1mm 직전, 정확히 1mm, 직후의 초기 수심과 오래된 유량, 배수, 열린 경계를 넣은 46단계에서 일치 | `scripts/probes/fair_kernel.py` |
| 서울 극한 호우 150구간, 837,154셀 | 세 모드의 입력 지문, 저장 float32 수심 150장, 사건 최대 수심 일치. 최대 수심 SHA-256 `46c516f0…` | [`REGRESSION_RESULTS.json`](results/system-audit/REGRESSION_RESULTS.json) |
| 독립 구현과의 대조 | 감사자가 공개 커널로 따로 짠 WCA2Dv1과 Original Reference가 반례 격자 6종의 모든 단계에서 일치 | [`engine_equivalence.json`](results/independent-audit/evidence/engine_equivalence.json) |
| Block과 스레드 조합 | Block 2, 3, 5, 8, 16, 32 × 스레드 1, 2, 3, 4, 7, 임계값을 Block 경계에 둔 경우, NoData 구멍에서 Optimized와 Reference 일치 | 같은 파일 |
| 이전 입력 실험 | 대표 사건 5개, Block 크기 3종, 배수 보정계수 4종, 스레드 1, 2, 4의 모든 프레임과 사건 최대 수심 일치 | [연구 기록 4.3~4.7절](RESEARCH.md#43-이전-입력-대표-사건의-계산-비용) |

Fair Reference가 Optimized와 같은 커널 경로를 공유하는지도 확인했다. 같은 바이너리에서 Fair는 `block_step<false>`, Optimized는 `block_step<true>`를 호출해 Block과 셀 순서, 전역 CFL 간격, 세 번의 순회와 OpenMP 스케줄, 최대 수심 기록 위치가 같다. 활성 판정과 이웃 유입 확인 비용은 Optimized 시간에만 들어간다.

Optimized 엔진을 고친 뒤에는 WSL에서 `python scripts/check-blocks.py`를 실행한다. 이 검사는 작은 격자 하나를 짧게 돌리므로, 커널 경로를 바꿨다면 서울 극한 호우 세 모드 대조(`python scripts/stream-experiment.py fair-pilot extreme`)까지 확인한다.

### Phase 5 OpenMP 구성 검증

서울 극한 호우의 Original Reference 1스레드 재실행은 Phase 2의 저장 수심 150장 및 사건 최대 수심과 float32 비트 단위로 일치했다. 강우 입력 지문도 같았고 20,691단계를 실행했다. 사건 최대 수심 배열의 SHA-256은 `46c516f0ac5d76908826e34750ef5b96f1b1afd7c18be1ca1f118ed56c0837f5`다. [실행 원본](results/openmp/runs.jsonl).

기존 `scripts/check-blocks.py`의 Block 크기 8, 16, 32와 1, 4스레드 조합 6개가 통과했다. Strong Scaling에 사용한 일반 빌드의 바이너리 해시도 Phase 2와 일치했다(`1e3392cb…`). 별도의 합성 검사에서는 Block 경계를 넘는 유동, 1mm 부근의 잔류수, 배수와 열린 경계를 넣었다. 일반 빌드와 실험용 빌드에서 실행한 70개 경로의 모든 단계에서 수심, 누적 최대 수심, CFL 간격이 Original Reference 1스레드와 float64 비트 단위로 같았다. 각 구간의 물수지와 부하 계측기의 셀·Block 합계도 통과했다. [합성 검사 원본](results/openmp/synthetic.json).

각 서울 재생 실행은 같은 사건의 Original Reference 1스레드와 입력 지문, 단계 수, 격자 마스크, 모든 구간의 float32 저장 수심, 마지막 수심과 사건 최대 수심의 float64 지문을 대조한다. 수신기는 프레임을 저장하기 전 허용 오차 `max(1e-7 m³, 누적 유입 강우량 × 1e-10)`를 적용한다. OpenMP reduction이 물수지 합계의 마지막 자릿수를 바꿀 수 있어 합계 자체의 비트 일치는 판정에 쓰지 않는다.

독립 검토에서 Strong Scaling 24개 조건의 3회 반복, 고정 시드로 정한 실행 순서, 실행이 겹치지 않았는지와 시작·종료 시 AC 상태를 확인했다. 수심 지문과 물수지를 각각 6,624건 다시 대조했고, 최대 물수지 오차는 약 4.03×10⁻⁶m³였다. 실행별 원본에서 엔진·물리 계산·TCP 전체 시간의 중앙값, 가속비, 병렬 효율, Block Skipping 단축률과 Karp-Flatt 값도 다시 계산했다. [실행 원본](results/openmp/runs.jsonl).

스케줄 시간 측정 24개 조건의 3회 반복에서도 원본 순번, 실행이 겹치지 않았는지, 시작·종료 시 AC 상태와 스케줄·스레드 설정을 대조했다. 저장 수심 지문과 물수지를 각각 6,552건 다시 계산했다. 최대 물수지 오차는 약 9.34×10⁻⁷m³였다. 도중에 중단했다 재개했으며 두 시점의 바이너리, 실행 스크립트, 빌드 옵션, Python 패키지, 입력 해시와 CPU 배정 설정이 같았다. [실행 원본](results/openmp/runs.jsonl), [실행 환경](results/openmp/environment.jsonl).

별도 부하 계측 24회에서도 수심 지문과 물수지 2,184건이 기준을 충족했다. 스레드별 배정 Block을 합한 값은 전체 Block 수와 스텝 수의 곱이었다. 실제 유출을 계산한 Block과 커널 호출 셀, 수심 갱신 셀의 합계는 엔진의 누적 카운터와 일치했다. 각 사건에서 1mm 이상 유출 셀 수는 모드, 스레드 수, 스케줄에 관계없이 같았다. 부하 계측 원본에서 최대/평균 작업량과 배리어 대기를 다시 계산했으며, 순수 시간 측정 집계에는 Strong Scaling과 스케줄 시간 측정 144회만 사용했다. [실행 원본](results/openmp/runs.jsonl), [집계](results/openmp/summary.json).

## 2. TCP 스트림 동작

**대시보드와 CLI가 같은 TCP 송수신 경로로 계산함을 확인했다.** 대시보드 Run은 범위와 입력을 검사한 뒤 Consumer가 연 로컬 포트에 Producer를 연결한다. 비교 실행은 Fair Reference와 Optimized를 차례로 시작하고 각각 저장한 같은 시각의 수심을 나중에 비교한다.

| 항목 | 확인한 내용 |
| --- | --- |
| 대시보드 실행 | 깨끗한 출력 폴더에서 Run API를 호출하자 두 모드가 서로 다른 포트와 실행 ID로 32개 프레임씩 만들었다. 송신 순번, 수신 기록, 저장 프레임이 일치했고 중복 시작은 HTTP 409였다. |
| 일시정지와 재개 | 송신을 멈추자 이미 받은 구간을 처리한 뒤 프레임이 멈췄고, 재개하면 같은 실행에서 다음 순번을 처리했다. 정지 시 자식 프로세스가 끝나고 체크포인트와 과거 프레임을 읽을 수 있었다. |
| 파일 직접 계산과의 일치 | 24구간의 TCP 결과가 파일을 직접 읽어 계산한 결과와 비트 단위로 같았다. |
| 현재 입력만 사용 | 강우 원본 배열과 연간 ZIP이 없는 정적 자료 폴더에서 감사자가 만든 송신기로 수신기를 구동했다. 첫 두 입력 뒤 송신을 멈추자 프레임이 2에 머물렀고, 이후 두 구간의 강우만 바꾼 실행은 처음 두 프레임의 바이트가 같았다. |
| 순서와 입력 검사 | Queue 용량 1에서 12구간을 누락 없이 처리했다. 동일 재전송은 한 번만 계산하고, 내용이 다른 재전송, 끊긴 순번, 구간과 맞지 않는 관측 시각은 오류로 끝났다. 모르는 관측소만 있는 구간은 강우 공백으로 처리했다. |
| 송신 시각 | 3,000배속 재생에서 TCP 수신 시각이 각 10분 누적 구간이 끝나는 예정 시각 이후였고, 세 메시지의 관측소별 값과 품질 표시가 입력 배열과 같았다. |
| 미확정 입력 | 두 번째 구간의 관측을 모두 지워 보내자 첫 구간 종료 수심(최대 0.08704m)이 체크포인트에 남고 이후 프레임은 생기지 않았다. |

재현 명령은 `python scripts/check-dashboard-stream.py`, `python scripts/check-stream.py`이고, 정적 자료만 있는 수신기 조건은 `python scripts/check-research-dataset.py --dataset <동결 Dataset> --check stream`이다. 송신기(`producer.py`), 수신기(`consumer.py`), 강우 읽기(`data.py`)를 고친 뒤에는 `check-stream.py`를 실행한다.

## 3. 체크포인트와 복구

**중단과 강제 종료 뒤의 재개가 중단 없는 실행과 같은 결과를 냄을 확인했다.**

- 정상 중단 뒤 24구간을 마친 실행의 프레임, 입력 지문, 집계 횟수가 연속 실행과 같았다. 재개한 실행의 지문은 Segment별 SHA-256 연쇄로 이어지며, Segment별 계산 시간은 그 구간의 합과 같다.
- 4구간 뒤 강제 종료하자 마지막 체크포인트 다음인 순번 1부터 다시 계산했고, 복구한 12프레임, 최대 수심, 침수 카운터가 연속 실행과 같았다.
- 감사자가 세 번째 프레임 저장에 오류를 주입하자 계산이 멈추고 프레임 2장이 남았으며, 체크포인트에는 첫 구간의 0보다 큰 수심이 남았다. 장애를 없앤 뒤 중복 순번을 확인하고 순번 1부터 다시 계산해 4구간을 마쳤다.
- 이전 코드에서도 소비자를 42구간 뒤 SIGKILL로 죽이고 재개한 72개 프레임, 최대 수심, 침수 기록이 연속 실행과 같았고 지표 72줄이 중복 없이 기록되었다.
- 대시보드가 시작한 Consumer를 첫 프레임 뒤 강제 종료했을 때 `5cbaf30`에서는 `/api/stream/state`가 `running`에 머물렀다. `0c643c7`에서 고친 뒤 같은 조건에서 실행 상태, 스트림 상태, 저장 기록이 모두 `error`였다(`scripts/probes/dashboard_child_exit.py`).

운영체제 정전, 디스크 손상 뒤의 복구는 미검증이다.

## 4. 스트림 마이닝 정확성

**Exact Bit Buffer의 6, 12, 24시간 질의가 저장 수심을 직접 센 값과 같음을 확인했다.**

| 확인 범위 | 결과 |
| --- | --- |
| 합성 이력 | 크기가 다른 5개 집단의 1,283셀, 315구간(침수 0셀 시각과 전체 침수 시각 포함)에서 완전한 Window 696개를 직접 합산과 비교했다. 정확한 비트 방식과 희소 방식 모두 Ring Buffer가 두 바퀴를 넘긴 뒤에도 일치했고 입력 배열을 바꾸지 않았다. |
| 표본 후보 | 균등 1%, 20%와 층화 20%를 세 seed에서 독립 계산한 6,264개 질의가 구현과 일치했다. |
| 보류 사건 | 광역 장시간 호우 166구간의 6, 12, 24시간 질의 131, 95, 23개 중 각 길이의 처음, 두 번째, 마지막 Window가 셀별 독립 합계와 일치했다. 보류 결과의 선택 파일 SHA-256이 원본 선택 결과(`d2ec1e4c…`)와 같았다. |
| 실제 수신기와 API | 서울 소격자 180셀에 합성 강우 40구간을 TCP로 보내 37구간 뒤 재시작했다. 35구간에서는 6시간 자료 부족을 반환했고, 37구간의 재시작 전후 응답이 같았다. 마지막 36프레임을 직접 센 값과 세 질의가 일치했고, 허용하지 않는 8시간 요청은 HTTP 422였다. |
| 물리 상태 보존 | 분석을 켠 서울 극한 호우 실행의 150개 프레임과 누적 최대 수심이 분석을 끈 기준 실행과 비트 단위로 같았다. 세 질의의 전체 비율과 426개 행정동 비율 및 순위를 저장 수심에서 다시 계산해 API와 대조했다. |
| 이전 침수 카운터 | 이전 입력 대표 사건 10개 실행에서 셀별 카운터 4개가 저장 프레임 사후 집계와 83만 7,154셀 모두 일치했다(`scripts/check-persistence.py`). |

재현 명령은 `python scripts/check-flood-windows.py`(Window 경계와 체크포인트, 밀집 이력 618개 Window)와 `python scripts/check-live-flood-windows.py <분석을 끈 실행> <분석을 켠 실행>`이다. 독립 TCP/API 검사의 원본은 WSL 배포판 `AntiFlood-Probe`의 `/root/antiflood-system-evidence-20261206/experiments/independent-mining-audit/tcp_api_probe.py`에 있다. 결과 파일은 [`comparison.json`](results/stream-mining/comparison.json)과 [`live.json`](results/stream-mining/live.json)이다.

## 5. 독립 감사 결과

구현에 참여하지 않은 감사가 네 차례 있었다. 앞의 두 감사는 같은 커밋 `d5f6ec0`(브랜치 `design/final-refinement`)을 평가했고, 그 결함을 고친 뒤 시스템과 스트림 마이닝을 다시 감사했다.

| 감사 | 대상 | 판정 |
| --- | --- | --- |
| 독립 최종 평가 | `d5f6ec0` | 100점 중 72점. 정확성은 통과, 성능 주장은 과장 |
| 최종 독립 검증 | `d5f6ec0` | 100점 중 68점. 조건부 제출 |
| 데이터셋 감사 | 동결 강우 입력 | 원본 대조, 복원 규칙, 공간 배정, 재생성, TCP 입력 확인 |
| Phase 2 시스템 감사 | `0c643c7` | 통과 |
| 스트림 마이닝 감사 | `34de301` 이후 | Exact Bit Buffer 선택과 실제 수신기 연결 확인 |
| 핵심 시스템 감사 | `2df76d9` | DEM 위치(P1)와 성능 비교 기준(P1), 완충대 표시(P2) 결함 발견. [감사 보고서](audit/CORE_SYSTEM_AUDIT.md) |

**데이터셋 감사.** 서울시 두 원본 ZIP을 별도 판독기로 읽어 47개 관측소 52,560구간의 실측값과 결측 표시가 동결 배열과 일치함을 확인했다. IDW 조건과 가중치를 다시 계산해 추정 위치와 값을 대조했고, 837,154셀의 최근접 관측소 배정이 모두 일치했다. 평가 기간이 아닌 11월의 양의 우량 393건으로 추가 검증한 IDW의 평균 절대 오차는 0.4253mm, 최대 5.2640mm였다. 처음 Windows와 WSL 대조에서는 추정값 320개의 부동소수점 끝자리가 달랐다(최대 1.78×10⁻¹⁵mm). 추정값을 소수 여섯 자리로 고정한 뒤 두 환경의 강우 배열, 관측소 매핑, 매니페스트, 평가 CSV가 바이트 단위로 같았고, 한 비트를 바꾼 사본은 입력 로더가 거부했다. 실험 전후 동결 강우 배열, 관측소 표, DEM 2개, 관측소 격자 배정, 배수, 행정경계 2개의 8개 파일 해시가 기준값과 같았다. 근거는 [`dataset-audit/`](../dataset-audit/)의 `independent_raw.json`, `independent_static.json`, `independent_stream.json`, `independent_rebuild.json`이며 `PYTHONPATH=src python scripts/check-research-dataset.py --check raw|static|stream|rebuild`와 `python scripts/check-frozen-inputs.py`로 재현한다.

**`d5f6ec0` 감사의 결함과 현재 상태.** 두 감사의 결함을 최종 독립 검증의 번호(D-01~D-15)로 묶었다. 판정 원본은 [`FINDINGS.json`](results/independent-audit/FINDINGS.json)과 [`evidence/`](results/independent-audit/evidence/)에 있고, 감사 보고서 전문과 감사 스크립트는 로컬 보존 커밋 `e5ccde6`의 `audit/`와 `docs/INDEPENDENT_EVALUATION.md`에 있다.

| 번호 | 결함 | 현재 상태 |
| --- | --- | --- |
| D-01 | 결측 한도를 넘으면 수심을 0으로 초기화 (높음). 호우 중 한 구간에 관측소 4곳을 빼자 자정의 5cm 이상 면적이 27.4km²에서 11.2km²로 줄었다. | 해소. 동결 입력에서 미확정 구간이면 상태를 저장하고 멈춘다(2, 3절). |
| D-02 | 성능 기준선에 Loop Fusion과 Block 순서 배치가 빠짐 (높음) | 해소한 범위가 있음. 동결 입력의 대표 사건 다섯 개를 Fair Reference와 세 번씩 다시 측정해 대표 표를 바꿨다([최종 검토](audit/FINAL_REVIEW.md) 6장). 입력 속도, 스레드, 배수, Block 크기 실험은 다시 측정하지 않았다. |
| D-03 | 대표 성능 표가 커밋되지 않은 코드에서 나옴 | 부분 해소. 현재 스크립트는 측정 중 소스 변경을 거부한다. 이전 표는 연구 기록에 그 사실을 적었다. |
| D-04 | 관측 시각을 검사하지 않음 | 해소. 구간과 맞지 않는 관측 시각은 오류로 끝난다. |
| D-05 | 활성 비율이 높으면 Optimized가 느림, 최소 배율을 한 반복으로 보고 | 미해결. 합성 100% 활성에서 Fair보다 약 13% 느렸다. 전환 규칙이 없다. |
| D-06 | README의 "수심 1mm 이상 구역 27~63%"가 활성 Block 비율을 가리킴 | 해소. README에 수심 1mm 이상 격자 비율(2.8~40.4%)과 활성 Block 비율(27~63%)을 나눠 적었다. |
| D-07 | 보고서 생성이 저장소에 없는 원시 기록을 요구하고 `outputs/`에 씀 | 미검증 |
| D-08 | 잘못된 메시지 하나로 체크포인트 없이 멈춤 | 확인한 범위에서 해소. 오류와 미확정 입력에서 직전 상태가 체크포인트에 남았다. |
| D-09 | 대시보드 Run이 스트림이 아닌 별도 재생 경로를 씀 | 해소(2절) |
| D-10 | 문서 수치 불일치와 오래된 절 | 이번 문서 정리에서 오래된 절을 지우고 4스레드 단축을 원시 기록의 27.7%로 맞췄다. |
| D-11 | 물수지 진단 합계가 실행마다 다름 | 남음. 수심에는 영향이 없는 진단값이다. |
| D-12 | 송신 시계가 관측이 존재하기 9분 전에 구간을 보냄 | 해소. 누적 구간이 끝나는 시각에 보낸다(2절). |
| D-13 | Solar 계획 실패 이유를 사용자에게 설명하지 않음 | 미검증 |
| D-14 | 연구 질문의 입력 규모 전제가 실제 입력과 맞지 않음 (위험) | 남음. 입력은 1년 230만 행으로 작고, 큰 것은 상태와 반복 계산이다. |
| D-15 | 소수의 DEM 함몰부가 전역 CFL 간격을 줄임 (의심) | 남음. 극한 사건 단계 수의 약 16%가 가장 깊은 격자 10개 때문으로 추정했다. |

독립 최종 평가는 이 밖에 답변 검증이 숫자 출처만 확인하고 다른 대상을 가리키는 같은 숫자는 통과시킨다는 점(F8)과, 화면과 Solar 응답 일부가 한국어라는 점(F6)을 지적했다. 두 항목의 현재 상태는 다시 확인하지 않았다.

**핵심 시스템 감사와 최종 통합.** 핵심 시스템 감사가 찾은 세 결함은 감사 뒤에 고쳤고, 최종 통합에서 수정 커밋과 판정 기준을 다시 점검했다. 이 점검은 수정에 참여한 쪽이 한 것이어서 독립 감사로 세지 않는다. 수정 전 판정은 감사 보고서에 그대로 두고, 수정 후 상태와 독립 검증이 필요한 항목은 [최종 검토](audit/FINAL_REVIEW.md)에 정리했다.

**Phase 2 시스템 감사.** 감사자는 제품 코드를 고치지 않고 커널(`493952a`)을 새로 빌드해 1~3절의 항목을 확인했다. 감사 중 찾은 대시보드 자식 프로세스 종료 상태 오류를 `0c643c7`에서 고친 뒤 같은 조건으로 다시 확인했다. 확인한 범위에서 남은 핵심 결함은 없었다.

**스트림 마이닝 감사.** 사전 기준(`85ff03d`)을 선택용 네 사건에 적용해 Exact Bit Buffer를 확정한 뒤에 보류 사건을 열었다. 4절의 항목을 확인했고, 물리 계산 시간 정정본에서 채택 판단에 쓰인 오차와 후보별 시간이 바뀌지 않았음을 확인했다.

## 6. 알려진 문제

- **성능 기준선.** 동결 입력과 Fair Reference로 다시 측정한 것은 대표 사건 다섯 개의 4스레드 비교다. 입력 속도별, 배수별, Block 크기별 결론은 이전 입력과 Original Reference 기준이고, OpenMP 스레드 실험은 정렬 수정 전 지형 기준이다(D-02, D-03).
- **높은 활성 비율의 손해.** 활성 Block이 대부분이면 Optimized가 Fair Reference보다 느리다(D-05).
- **시간 간격 식.** 시간 간격은 직전 단계 최고 수심으로 속도를 추정하는 경험식이며 엄밀한 CFL 조건이 아니다. 두 모드가 같은 식을 쓰므로 비교 공정성에는 영향이 없다.
- **지형 처리 버전.** FABDEM 정렬 수정(`7d51146`) 전에 계산한 실행은 `run.json` 조건에 `terrain`이 없다. 대시보드는 이 실행을 열 수 있지만 표고를 함께 쓰는 집계와 What-if 분기는 거부하고, 헤더에는 완충 영역을 포함한 전체 계산 영역 값임을 표시한다. History 목록은 두 버전을 구분해 보여 주지 않는다. OpenMP와 Block 크기 실험, 이전 입력 실험은 수정 전 지형의 기록이다.
- **What-if 습윤 스냅샷.** 이미 물이 있는 프레임에서 원래 강우로 분기하면 원본 연속 계산과 최대 수심이 수 cm 다르다. 수정 후 지형의 서울 극한 호우 실행(`71bc1f38…`) 프레임 00100에서 최대 0.047m였고 기준 1e-4m를 넘는다. 물이 거의 없는 프레임 00002에서는 차이가 0이었다. float32 Snapshot과 직전 단계의 시간 간격 상태를 복원하지 않는 것이 후보지만 확인하지 않았다.
- **수면과 외부 배수.** 한강과 저수지 수면을 걸러 낼 신뢰할 만한 수체 마스크가 없어 수면도 침수 면적에 들어간다. 서울 밖 완충 영역의 배수율 5mm/h는 가정이며, 78.7mm/h로 바꾸면 극한 호우의 서울 누적 침수 면적이 54.80km²에서 48.97km²로 줄었다([경계 감사](audit/BOUNDARY.md)).
- **미검증 범위.** 실제 침수 관측과의 정확도, 정전과 디스크 손상 뒤 복구, 브라우저에서의 실제 마우스 조작, 반복 실행 간 성능 분산, 4코어 외 CPU에서의 성능, Solar 응답의 반복 성공률.

## 7. 재현 방법과 근거 파일

검사는 WSL에서 Release 엔진과 프로젝트 Python 환경으로 실행한다. 다른 체크아웃을 검사할 때는 `PYTHONPATH`를 그 체크아웃의 `src`, `ANTIFLOOD_ENGINE`을 빌드한 바이너리, `ANTIFLOOD_DATASET`을 동결 `Dataset/`으로 지정한다.

| 확인 대상 | 명령 | 근거 파일 |
| --- | --- | --- |
| 세 모드 커널 일치 | `python scripts/check-blocks.py`, `python scripts/probes/fair_kernel.py` | [`REGRESSION_RESULTS.json`](results/system-audit/REGRESSION_RESULTS.json) |
| 서울 세 모드 대조 | `python scripts/stream-experiment.py fair-pilot extreme` | 출력 경로의 `experiments/fair-pilot.json` |
| Phase 5 OpenMP 합성 격자 | `python scripts/probes/openmp_verify.py --baseline build/openmp-default/antiflood_engine.so --study build/openmp-study/antiflood_engine.so --profile build/openmp-profile/antiflood_engine.so --output docs/results/openmp/synthetic.json` | [구성별 수치와 작업량 대조](results/openmp/synthetic.json) |
| TCP와 재개 | `python scripts/check-stream.py`, `python scripts/check-dashboard-stream.py` | 같은 파일 |
| 미래 입력 독립성과 복구 반증 | `python scripts/probes/stream_recovery.py` (강우 시계열이 없는 정적 자료 폴더 지정) | 같은 파일 |
| 대시보드 자식 종료 | `python scripts/probes/dashboard_child_exit.py` | 같은 파일 |
| 동결 입력 | `python scripts/check-frozen-inputs.py`, `python scripts/check-research-dataset.py --check raw` 등 | [`dataset-audit/`](../dataset-audit/) |
| 침수 Window | `python scripts/check-flood-windows.py`, `python scripts/check-live-flood-windows.py` | [`results/stream-mining/`](results/stream-mining/) |
| 실행 요약 | `python scripts/check-summary.py` | 출력만 확인 |
| 분석 계산 | `python scripts/check-analysis.py <실행 ID>` | `docs/results/solar/ui-refinement/check-analysis.txt` |
| What-if 분기 | `python scripts/check-whatif.py <실행 ID>_<프레임>` | [`final-review/regression/check-whatif.log`](results/final-review/regression/check-whatif.log) |
| 서울 경계와 완충 영역 | `python scripts/check-boundary.py`, `python scripts/boundary-sensitivity.py <5mm/h 실행> <78.7mm/h 실행> --frames <프레임 폴더> --out <새 폴더> --replay` | [`results/boundary/extreme-20220807-aligned/`](results/boundary/extreme-20220807-aligned/) |
| FABDEM 정렬 | `PYTHONPATH=src python scripts/audit/final_dem.py` | [`final-review/dem.json`](results/final-review/dem.json) |
| 최종 회귀 묶음 | `RUN=<실행> PAIR=<Reference/Optimized 실행> SMALL=<작은 실행> bash scripts/audit/final_regression.sh` | [`final-review/regression/`](results/final-review/regression/) |
| Fair Reference 반복 성능 | `python scripts/audit/final_timing.py run`, `python scripts/audit/final_timing.py report` | [`results/final-timing/`](results/final-timing/) |
| 정렬 전후 대표 결과 | `PYTHONPATH=src python scripts/audit/final_results.py <수정 전 실행> <수정 후 실행>` | [`final-review/representative.json`](results/final-review/representative.json) |

Phase 2와 Phase 3의 서울 전역 실행 출력은 WSL `AntiFlood-Probe`의 `/root/antiflood-system-evidence-20261206/`과 `/root/antiflood-mining-live-20261206/`에 있다. 수심 프레임은 Git에 넣지 않으므로 이 경로가 지워지면 대조 기준을 다시 만들어야 한다.


## 8. 최종 기술 적용 Phase 0 기준선

2026년 12월 7일(KST)에 기준선을 고정했다. 저장소에 `docs/plans/00-baseline.md`가 없어 첨부된 `00-baseline.md`의 Phase 0을 적용했다. 첨부 README의 전체 단계 중 이번 요청 범위는 Phase 0이다.

### 커밋과 작업 트리

- **실제 기준선**은 로컬 `cleanup/repository`의 HEAD `30e4e2262018d111a13469c783c7f15dd942c6ca`와 검증 당시의 미커밋 작업 트리다. 시작 시 스테이징된 변경은 없었다. 기존 수정 5개는 `docs/RESEARCH.md`, `docs/VALIDATION.md`, `engine/CMakeLists.txt`, `engine/wca2d.cpp`, `scripts/stream-experiment.py`였다. 미추적 파일 15개는 OpenMP 스크립트, 그래프와 실험 원본이다.
- **원격 비교점**은 `git ls-remote origin refs/heads/main`으로 확인한 `190a98a344fd0283876e7d4cf6b3ba4a59ff7f15`로 계획과 같다. 공통 조상은 `d5f6ec05df4851b10f2b018ed6d5e95435c143f8`이며 각 브랜치의 고유 커밋 수는 로컬 32개, 원격 6개다. 작업 트리의 엔진과 스트림 실험 스크립트는 원격과 Git 기준으로 일치하며 미추적 OpenMP 스크립트도 원격의 파일과 일치한다. 로컬과 원격의 제품 Python 코드 차이는 `drainage.py`의 검토된 배수 래스터 해시 확인 분기다. 로컬은 배수 입력의 수정 시각이 래스터보다 새로우면 다시 만든다. 이번 점검 시 두 배수 입력의 수정 시각은 래스터와 같거나 더 오래됐다.
- **소스 및 기본 엔진 지문**은 `scripts/stream-experiment.py`의 `source_digest()`로 계산한 SHA-256 `b60f567be8ab74e03c1fb2610296e81c39d75f38115b7b85f23b99d947aae1a9`다. 이 값에 Python 소스, 엔진 소스와 CMake 파일, 검증용으로 새로 빌드한 기본 바이너리, 실험 스크립트가 들어간다. 시작 시 변경 파일 20개의 바이트 지문은 `git status --porcelain=v1 -uall` 출력 순서로 각 줄을 `<파일 SHA-256 소문자><공백 2개><상대 경로><LF>`로 만든 UTF-8 텍스트의 SHA-256 `ad9bb3f24b37fba1106e744b569b3d15da662861d1d07111f236f2fd173e713e`다.

### 적용 범위

| 상태 | 기술과 근거 |
| --- | --- |
| 제품에 적용 | WCA2Dv1, 서울 30m 격자, 전체 격자 공통 CFL 간격(최대 15초), 기본 16×16 Block과 1mm 기준의 Zero-flow Block Skipping. Original Reference는 독립 경로이며 Fair Reference와 Optimized는 같은 C++ 템플릿을 쓴다. [엔진](../engine/wca2d.cpp), [시뮬레이션](../src/antiflood/simulation.py). |
| 제품에 적용 | OpenMP 스텝 내 단일 병렬 영역에서 스레드 팀을 재사용하고, 물수지·작업량 합산과 최대 수심에 reduction을 사용한다. Fair와 Optimized는 강우·배수를 같은 루프에서 반영하며, 그 루프와 유출·수심 갱신 루프 사이에는 데이터 의존성에 따른 배리어가 있다. 일반 빌드는 강우·배수에 `static`, 유출과 수심 갱신에 `dynamic,4`를 쓴다. [엔진](../engine/wca2d.cpp), [빌드 옵션](../engine/CMakeLists.txt). |
| 제품에 적용 | TCP Producer/Consumer, bounded queue와 backpressure, 60분 Sliding Window, Decaying Window, 증분 집계 및 6·12·24시간 Exact Bit Buffer. 필수 강우가 미확정이면 중단하며, 체크포인트 재개 때 입력과 실행 조건을 확인한다. FastAPI와 MapLibre가 지도·저장 실행을 열고, Python이 계산한 분석 결과를 Solar가 해석한다. [아키텍처](ARCHITECTURE.md), [Consumer](../src/antiflood/consumer.py). |
| 제품에 적용 | 저장 주기별 float32 수심과 Block 상태를 압축 NPZ로, 프레임과 실행 메타데이터를 JSON으로 저장한다. `history.load_depth`는 NPZ를 우선 읽고 기존 NPY를 mmap으로 읽는다. 분석과 비교에는 NPZ 직접 읽기 경로도 있다. CSV·GeoTIFF 등 내보내기는 별도 경로다. [저장](../src/antiflood/frame_records.py), [조회](../src/antiflood/history.py), [분석](../src/antiflood/analysis.py), [비교](../src/antiflood/comparison.py), [내보내기](../src/antiflood/exports.py). |
| 실험에 적용 | `STUDY` 빌드의 `schedule(runtime)`을 이용한 `static,4`·`dynamic,4`·`guided,4` 비교, `PROFILE` 빌드의 스레드별 작업량·배리어 대기 계측, Triad 대역폭과 Strong Scaling(최대 16스레드). 사건에 따라 가장 빠른 스케줄이 달랐고 기존 제품 설정을 유지했다. [연구 기록 6.1절](RESEARCH.md#61-동결-입력의-openmp-실험), [실험 코드](../scripts/openmp-experiment.py), [Triad](../scripts/probes/openmp_triad.cpp). |
| 후속 적용 우선순위 | NetCDF4/HDF5 저장 및 부분 읽기 계층. 현재 의존성과 제품 코드에서 이 저장 경로는 확인되지 않았다. 동일한 NPZ 수심을 기준으로 시간·공간 chunk와 무손실 압축을 비교하고, 전체 프레임, 부분 영역, 지점 시계열의 읽기 비용과 파일 크기를 잰다. 기존 NPZ/NPY 조회, 메타데이터, 체크포인트 호환성과 저장된 float32 바이트를 검증한다. |
| 후속 실험 후보 | CPU 접근 지역성과 반복 순회 비용 개선은 기존 배리어의 데이터 의존성과 계산 순서를 검토한 뒤 후보를 고른다. 단일 병렬 영역, reduction, 기존 루프 결합 및 스케줄 실험은 재구현 대상에서 제외한다. 사건별 부하에 따른 적응형 처리는 선택 후보이며 수치 일치와 고정 정책 대비 이득이 필요하다. |
| 범위 밖 | MPI, Spark/Hadoop, GPU/OpenACC, 병렬 HDF5, 실시간 NetCDF 동시 읽기·쓰기, LLM 기능 확장. |

### 검증 환경과 결과

Windows 11 Home 빌드 26300의 WSL2 `AntiFlood-Probe`에서 실행했다. Ubuntu 24.04.5 LTS, 커널 `6.18.58.1-microsoft-standard-WSL2`, Python 3.12.3(`/opt/antiflood-probe/bin/python`), NumPy 2.5.5, Affine 3.0.1, Rasterio 1.5.2를 사용했다. GCC 13.3.0, CMake 3.28.3, OpenMP 4.5(`_OPENMP=201511`), libgomp 패키지 `14.2.0-4ubuntu2~24.04.1`이었다. Release 컴파일 플래그는 `-O3 -DNDEBUG -fPIC -fopenmp`였다.

CPU는 Intel Core Ultra X7 358H(물리 16코어, 논리 16개)다. WSL에 소켓 1개, NUMA 노드 1개와 vCPU 0~15가 보였고 CPU quota 제한은 없었다. 기존 호스트 기록은 P 4개, E 8개, 저전력 E 4개이며 WSL vCPU에 대응하는 물리 코어 유형은 미확인이다. 이번 확인 시 `SAMSUNG MODE`, 배터리 상태(`BatteryStatus=1`), 잔량 82%였다. 수치 검사에 `OMP_DYNAMIC=FALSE`, `OPENBLAS_NUM_THREADS=1`을 지정했다. 스레드 수는 검사에서 직접 지정했고 코어 고정 없이 vCPU 0~15를 사용했다. 연구용 probe는 자식 프로세스에서 스케줄을 지정한다. 기존 시간 실험은 AC 연결과 `OMP_PLACES=cores`, `OMP_PROC_BIND=spread`, `OMP_WAIT_POLICY=ACTIVE`, `OMP_THREAD_LIMIT=16`을 사용했다. [기존 실험 환경](results/openmp/host.json), [실험 환경 원본](results/openmp/environment.jsonl).

| 실행한 검사 | 새로 확인한 결과 |
| --- | --- |
| `python scripts/check-frozen-inputs.py` | 8/8 SHA-256 일치. 강우 `dd29a864a4248c24213333fd8f08494fbe5d1f1dfcbceec877f61f87cc3e5aa7`, 관측소 표, DEM 두 타일, 격자별 관측소 배정, 배수 래스터, 행정경계 두 파일을 확인했다. [같은 8개 기준 해시](results/openmp/frozen-inputs.json). |
| `python scripts/check-blocks.py` | Block 8·16·32 × 1·4스레드 6/6 조합 통과. 세 모드의 스텝별 CFL 간격과 최고 수심, 구간별 전체 수심과 누적 최대 수심, 물수지, NoData, 열린 경계, Block 경계를 넘는 잔류 유동을 확인했다. |
| `python scripts/probes/openmp_verify.py` | 70/70 합성 계산 경로의 모든 단계에서 수심, 누적 최대 수심, CFL 지문이 Original Reference 1스레드와 비트 단위로 일치했다. 물수지와 계측 작업량 검사도 통과했다. 관측한 최대 절대 물수지 오차는 약 `9.75e-10 m³`이며 판정에는 기존 `max(1e-7 m³, 누적 유입 강우량 × 1e-10)`을 적용했다. 세 바이너리의 SHA-256과 전체 궤적 지문이 기존 원본과 일치했다. [기존 OpenMP 검증 원본](results/openmp/synthetic.json). |

재현할 때는 WSL에서 저장소 루트를 현재 디렉터리로 두고 실행한다. 아래 명령은 기존 빌드와 결과 파일에 손대지 않고 별도 임시 디렉터리에 출력한다.

```bash
export PYTHONPATH="$PWD/src" ANTIFLOOD_DATASET="$PWD/Dataset" PYTHONDONTWRITEBYTECODE=1
py=/opt/antiflood-probe/bin/python
scratch=$(mktemp -d /tmp/antiflood-phase0.XXXXXX)
"$py" scripts/check-frozen-inputs.py --evidence "$scratch/frozen-inputs.json"
for variant in default study profile; do
    study=OFF
    profile=OFF
    if [ "$variant" != default ]; then study=ON; fi
    if [ "$variant" = profile ]; then profile=ON; fi
    cmake -S engine -B "$scratch/$variant" -DCMAKE_BUILD_TYPE=Release \
        -DANTIFLOOD_OPENMP_STUDY="$study" -DANTIFLOOD_OPENMP_PROFILE="$profile"
    cmake --build "$scratch/$variant"
done
export OMP_DYNAMIC=FALSE OPENBLAS_NUM_THREADS=1
ANTIFLOOD_ENGINE="$scratch/default/antiflood_engine.so" "$py" scripts/check-blocks.py
"$py" scripts/probes/openmp_verify.py \
    --baseline "$scratch/default/antiflood_engine.so" \
    --study "$scratch/study/antiflood_engine.so" \
    --profile "$scratch/profile/antiflood_engine.so" \
    --output "$scratch/synthetic.json"
```

이번 검증의 `scratch`는 `/tmp/antiflood-phase0.kWhhqO`였다. 기본 바이너리 SHA-256은 `1e3392cb6960e1ff984a76e73afc0360667c1bd67b72b231db2ac0089465dbfd`다. 이번 단계에서 서울 전역 재생, Strong Scaling·스케줄·Triad 시간 실험, 스트림 복구, 대시보드와 Solar 실검증은 실행하지 않았다. 서울 세 모드 검증의 기존 근거는 1절에 있으며, 다시 필요할 때는 AC를 연결하고 새 `ANTIFLOOD_OUTPUT`을 지정한 뒤 `python scripts/stream-experiment.py fair-pilot extreme`을 사용한다.

### Phase 1에 전달할 저장 결과

입력은 [동결 사건 목록](../EXPERIMENT_WINDOWS.json)의 사건을 사용한다. 목록의 SHA-256은 `92dbf5e12648a64ba4306a5cc6d4ee99fee51864132976a77591374a7fb97bc6`다. WSL `/root/antiflood-system-evidence-20261206/frames/<실행 ID>/`에서 다음 Optimized 실행을 읽을 수 있다. 세 실행은 4스레드, 기본 16×16 Block, 배수 계수 1.0, 열린 경계, 10분마다 저장 조건이다.

| 사건 | KST 기간(끝 경계 제외) | Optimized 실행 ID | 프레임 |
| --- | --- | --- | ---: |
| 극한 `extreme` | 2022-08-07 22:10 ~ 08-08 23:10 | `1137541bb64f4fb9ba3342544dc51216` | 150 |
| 국지성 `localized` | 2022-08-17 13:10 ~ 18:30 | `bfa299a9146b41f7bb5a93aa683cd65b` | 32 |
| 무강우 `dry` | 2022-08-01 10:50 ~ 16:50 | `01b20c24f60c4ee2b6e5160f96069595` | 36 |

각 실행의 모든 프레임에 JSON 짝이 있고, 처음·중간·마지막 프레임 및 `maximum.npz`를 읽어 `(1074, 1328)` float32 수심을 확인했다. 극한 사건 Optimized의 `run.json` 내 `conditions.input_sha256`은 `851f2e905404e513df6b79122eb9b30d977f99ef11081c6a3e41f0a8a6469fc9`다. 같은 폴더에 극한 Fair `164171cad7504125a10f5dbdad59ddde`와 Original `d5f9120f19a847f6b4aa5021e14cfc18`의 150장도 있다. 저장 형식 비교는 이 NPZ 배열에서 시작하고 모든 프레임의 dtype·shape·float32 바이트와 시각·공간 메타데이터를 확인한다. 저장 출력은 Git 밖에 있다. 경로가 유실되면 같은 설정으로 새 출력 경로에 필요한 사건만 재생한다.

**완료.** 제품 코드, 원본 데이터 및 실험 결과에는 변경을 가하지 않았다. 후속 성능 비교에서만 변경 전후를 같은 입력·모드·스레드·빌드·전원 조건으로 짝지어 측정하고, 반복 중앙값과 최소·최대 및 측정 경계를 기록한다. 이번 검증은 합성 격자와 기존 저장 결과 확인 범위이며 Phase 1은 시작하지 않았다.

## 9. NetCDF4 저장과 조회 검증

Phase 1에서 고른 국지성 호우 완료 실행 `bfa299a9146b41f7bb5a93aa683cd65b`를 WSL Ubuntu에서 `netCDF4 1.7.5.1.post1`로 변환했다. 변환 전후에 원본 파일 71개의 SHA-256이 모두 같았다.

- 프레임 32개의 순서, ID, UTC 시각, `(1074, 1328)` float32 수심 바이트가 원본과 일치했다. 사건 최대 수심, 유효 마스크, EPSG:5181과 affine에서 얻은 셀 중심 좌표도 대조했다. NetCDF4의 자동 마스크와 스케일링을 끈 상태에서 값과 자료형을 확인했다.
- 기존 지역 통계 API에 프레임 `00016`의 자치구 통계를 요청했다. NetCDF4와 NPZ의 응답 본문이 같았고, NetCDF4 쪽은 기존 수심 읽기 함수를 차단한 상태에서도 응답했다. 같은 파일을 스레드 4개에서 조회해 배열을 읽었다.
- NetCDF4가 없거나 완료 표시가 없거나 손상됐을 때, 프레임 시각이 원본과 다를 때, 라이브러리를 불러올 수 없을 때 기존 NPZ로 조회했다. 실시간 상태로 표시한 복사본은 NetCDF4를 열지 않았고, 기존 NPY 수심도 읽었다. 같은 경로에 변환을 다시 요청하면 기존 파일을 보존하고 종료했다.

동일 격자 변수의 저장 크기와 대표 전체 프레임 읽기 시간은 [연구 기록](RESEARCH.md#412-완료-실행의-netcdf4-저장)에 있다. 이번 검증은 저장 및 조회 경로와 대표 API를 대상으로 했다. 물리 엔진 빌드와 스트림 재생 및 복구, 전체 대시보드와 Solar 평가를 다시 실행하지 않았다. 기존 검증은 이 문서의 앞 절에 있다.

## 10. What-if 실행기와 Solar 연구 에이전트 확인

2026-12-07 WSL에서 현재 작업 트리의 Release 엔진으로 확인했다. 새 기능이 연결되는지 보는 최소 확인이며 성능 실험이 아니다.

`scripts/check-whatif.py`를 현재 엔진으로 새로 계산한 여의도 극한 호우 Optimized 실행(`c69e3910…`)의 95번 프레임에 실행해 네 항목 모두 통과했다.

- **원본 격리.** 검사 전체의 전후에 원본 실행 폴더의 모든 파일 바이트 해시가 같았다.
- **같은 조건 분기 일치.** 분기에 원본의 다음 세 구간 관측 강우를 넣으면 시각이 원본 프레임과 같았고, 격자별 최대 수심 차이는 2.6×10⁻⁸m, 5cm 침수 IoU는 1.0이었다. Snapshot을 float32로 저장하기 때문에 0이 아니다. 이 확인용 경로만 미래 프레임을 읽는다.
- **미래 데이터 차단.** Snapshot 이후 프레임을 지운 복사본에서 같은 요청을 계산하면 시간별 결과와 저장 수심이 원본 폴더에서 계산한 것과 비트 단위로 같았다.
- **재사용과 결정성.** 같은 요청은 저장 결과를 다시 썼고, 결과를 지우고 다시 계산하면 마지막 수심이 비트 단위로 같았다. 수량 오차는 -2.7×10⁻¹¹m³였다.

12월 2일에 계산한 서울 전역 실행(`03443a9c…`)의 80번 프레임에서 같은 확인을 하면 최대 수심 차이가 0.15~0.27m였다. 그 실행은 12월 6일 엔진 변경 전 빌드로 계산했기 때문에, 현재 엔진으로 이어 계산하면 원본과 같은 결과가 나오지 않는다. 기준 실험과 What-if는 같은 엔진으로 계산하므로 둘의 비교에는 영향이 없지만, 원본 프레임과 이어 보는 경우에는 이 차이가 남는다. 다만 12월 8일 현재 엔진과 수정 후 지형으로 계산한 서울 전역 실행에서도 습윤 프레임 분기가 최대 0.047m 달랐으므로, 엔진 빌드 차이만으로 이 차이를 설명할 수는 없다(6절).

실제 Solar API(`solar-mini4`)로 세 세션을 끝까지 실행했다.

| 세션 | Snapshot | Solar 요청 | 실험 | 결과 |
| --- | --- | --- | --- | --- |
| 사용자 질문, 서울 전역 | `03443a9c…_00080` | 2 | 기준, 배수 x0.5 (120분, 현재 강우 지속) | 최종 침수 면적 14.31km²에서 17.93km². 결론 문장의 수치가 모두 근거와 맞음. 실험당 13.7초와 16.7초 |
| 사용자 질문, 여의도 | `c69e3910…_00095` | 4 | 기준, 배수 x0.5, 배수 x0.25 (60분) | 영등포구 분석 뒤 후속 실험 하나 추가 |
| 자율 시작, 여의도 실시간 실행 | 실행 중 90번 프레임 | 5 | 기준, 배수 x0.5, 비가 그치는 기준 (60분) | 1시간 사이 침수 면적 0에서 0.16km²로 늘어 시작. 마포구 분석 뒤 비가 그치는 조건을 후속 실험으로 추가 |

자율 세션이 돈 실시간 실행(강우 구간당 1초 기한, 150구간)은 기한 초과가 0건이었고 종단 지연 최대는 0.31초였다. 계산 영역이 작은 여의도에서 잰 값이라 서울 전역에서 같은 결과를 보장하지 않는다.

처음 시험에서 Solar가 관찰 도구만 다섯 번 반복했고, 결론 검사가 실험 조건 수치(60분, 0.5배)를 근거 없는 수치로 버렸다. 관찰은 서버가 먼저 실행하고 이후 요청에는 관찰 도구를 주지 않도록 바꿨고, 실험 조건을 허용 수치로 넘겼다. 확인하지 않은 범위는 Solar 응답의 반복 성공률, 서울 전역 실시간 실행 중 분기 계산이 원본 지연에 주는 영향, 장시간 연속 운영이다.

