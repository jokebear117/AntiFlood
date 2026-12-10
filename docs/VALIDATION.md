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

재현 명령은 `python scripts/check-flood-windows.py`(Window 경계와 체크포인트, 밀집 이력 618개 Window)와 `python scripts/check-live-flood-windows.py <분석을 끈 실행> <분석을 켠 실행>`이다. 독립 TCP/API 검사에 쓴 일회성 스크립트는 저장소에 포함하지 않았고, 그 결과는 아래 결과 파일에 남겼다. 결과 파일은 [`comparison.json`](results/stream-mining/comparison.json)과 [`live.json`](results/stream-mining/live.json)이다.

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
| D-02 | 성능 기준선에 Loop Fusion과 Block 순서 배치가 빠짐 (높음) | 해소한 범위가 있음. 동결 입력의 대표 사건 다섯 개를 Fair Reference와 세 번씩 다시 측정해 대표 표를 바꿨다([최종 검토](audit/FINAL_REVIEW.md) 6장). 입력 속도와 배수능력은 동결 입력과 Fair Reference로 다시 측정했다([입력 속도](RESEARCH.md#46-입력-속도), [배수능력](RESEARCH.md#45-배수능력-가정)). Block 크기 실험은 다시 측정하지 않았다. |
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

- **성능 기준선.** 동결 입력과 Fair Reference로 다시 측정한 것은 대표 사건 다섯 개와 2022년 호우 후보 211개 전체의 4스레드 비교, 극한 호우 창의 입력 속도와 배수능력 실험이다([연구 기록](RESEARCH.md#2022년-호우-211개-전체), [입력 속도](RESEARCH.md#46-입력-속도), [배수능력](RESEARCH.md#45-배수능력-가정)). Block 크기별 결론은 이전 입력과 Original Reference 기준이고, OpenMP 스레드 실험은 정렬 수정 전 지형 기준이다(D-02, D-03).
- **높은 활성 비율의 손해.** 활성 Block이 대부분이면 Optimized가 Fair Reference보다 느리다(D-05). 2022년 호우 211개는 단계 가중 활성 비율이 최대 40.8%였고 느린 사건이 없었다. 배수를 줄인 극한 호우에서는 활성 비율 72.3%까지 올라도 단축이 1.0%로 0에 가까워졌을 뿐 음수가 되지 않았다(RESEARCH 4.5). 활성 비율이 그보다 높은 실제 사건의 손익분기는 측정하지 않았다.
- **시간 간격 식.** 시간 간격은 직전 단계 최고 수심으로 속도를 추정하는 경험식이며 엄밀한 CFL 조건이 아니다. 두 모드가 같은 식을 쓰므로 비교 공정성에는 영향이 없다.
- **지형 처리 버전.** FABDEM 정렬 수정(`7d51146`) 전에 계산한 실행은 `run.json` 조건에 `terrain`이 없다. 대시보드는 이 실행을 열 수 있지만 표고를 함께 쓰는 집계와 What-if 분기는 거부하고, 헤더에는 완충 영역을 포함한 전체 계산 영역 값임을 표시한다. History 목록은 두 버전을 구분해 보여 주지 않는다. OpenMP와 Block 크기 실험, 이전 입력 실험은 수정 전 지형의 기록이다.
- **격자 단위 수치 민감성.** 이미 물이 있는 프레임에서 원래 강우로 분기하면 원본 연속 계산과 일부 격자의 수심이 수 cm 다르다. 원인은 Snapshot을 float32로 저장하는 정밀도 손실이고, 모델이 그 크기의 차이를 키우기 때문이다. 서울 극한 호우 실행(`71bc1f38…`)을 처음부터 다시 계산하자 100번 프레임이 저장본과 바이트까지 같았다. 90번 프레임도 같았다. 그 float64 상태로 이어 계산하면 다음 세 구간의 차이가 2.2×10⁻⁷m 이하였지만, float32로 반올림한 상태에서는 최대 0.104m, 10⁻⁹m 무작위 섭동에서는 최대 0.194m까지 커졌다. 차이가 1mm를 넘은 격자는 552~2,601개(전체의 0.31% 이하)였고, 서울 5cm 침수 면적 차이는 0.0027km² 이하였다. 시간 간격 초기값을 직전 단계 값 대신 Snapshot 최댓값으로 바꿔도 결과가 같아 시간 간격 상태는 원인이 아니다. 이 민감성은 WCA2Dv1 물리 계산의 성질이라 고치지 않았고, What-if 비교가 차이를 잡음과 구분하게 했다([설계](ARCHITECTURE.md#what-if-실행기와-solar-연구-에이전트)). 같은 이유로 Fair Reference와 Optimized의 비트 단위 일치는 두 계산이 덧셈 순서까지 같다는 강한 증거다. 근거는 [`whatif-sensitivity/`](results/whatif-sensitivity/)이고 `python scripts/probes/whatif_sensitivity.py <실행 ID> --out <파일>`로 재현한다.
- **수면과 외부 배수.** 한강과 저수지 수면을 걸러 낼 신뢰할 만한 수체 마스크가 없어 수면도 침수 면적에 들어간다. 서울 밖 완충 영역의 배수율 5mm/h는 가정이며, 78.7mm/h로 바꾸면 극한 호우의 서울 누적 침수 면적이 54.80km²에서 48.97km²로 줄었다([경계 감사](audit/BOUNDARY.md)).
- **미검증 범위.** 실제 침수 관측과의 정확도, 정전과 디스크 손상 뒤 복구, 브라우저에서의 실제 마우스 조작, 반복 측정하지 않은 191개 호우의 실행 간 성능 분산, 4코어 외 CPU에서의 성능, Solar 응답의 반복 성공률.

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
| 입력 속도와 대기열 모형 | `ANTIFLOOD_OUTPUT=<출력> python scripts/rate-experiment.py run`, 같은 명령의 `report --out docs/results/input-rate` | [`results/input-rate/`](results/input-rate/) |
| 2022년 호우 211개 성능 | `ANTIFLOOD_OUTPUT=<출력> python scripts/all-storms-experiment.py run`, 같은 명령의 `repeat`, `report --out docs/results/all-storms` | [`results/all-storms/`](results/all-storms/) |
| 정렬 전후 대표 결과 | `PYTHONPATH=src python scripts/audit/final_results.py <수정 전 실행> <수정 후 실행>` | [`final-review/representative.json`](results/final-review/representative.json) |

Phase 2와 Phase 3의 서울 전역 실행 출력(수심 프레임)은 용량 때문에 Git에 넣지 않았다. 대조 기준이 필요하면 같은 실행 조건으로 다시 계산한다.


## 8. OpenMP 빌드 변형의 합성 검증

2026년 12월 7일(KST)에 일반 빌드와 실험용 `STUDY`, `PROFILE` 빌드가 같은 계산 결과를 내는지 합성 격자와 동결 입력 해시로 다시 확인했다. 실험용 빌드는 `schedule(runtime)` 스케줄 비교와 스레드별 작업량 계측에만 쓰고, 제품 빌드는 1절의 설정을 그대로 쓴다.

Windows 11 Home 빌드 26300의 WSL2 `AntiFlood-Probe`에서 실행했다. Ubuntu 24.04.5 LTS, 커널 `6.18.58.1-microsoft-standard-WSL2`, Python 3.12.3, NumPy 2.5.5, Affine 3.0.1, Rasterio 1.5.2를 사용했다. GCC 13.3.0, CMake 3.28.3, OpenMP 4.5(`_OPENMP=201511`), libgomp 패키지 `14.2.0-4ubuntu2~24.04.1`이었다. Release 컴파일 플래그는 `-O3 -DNDEBUG -fPIC -fopenmp`였다.

CPU는 Intel Core Ultra X7 358H(물리 16코어, 논리 16개)다. WSL에 소켓 1개, NUMA 노드 1개와 vCPU 0~15가 보였고 CPU quota 제한은 없었다. 기존 호스트 기록은 P 4개, E 8개, 저전력 E 4개이며 WSL vCPU에 대응하는 물리 코어 유형은 미확인이다. 이번 확인 시 `SAMSUNG MODE`, 배터리 상태(`BatteryStatus=1`), 잔량 82%였다. 수치 검사에 `OMP_DYNAMIC=FALSE`, `OPENBLAS_NUM_THREADS=1`을 지정했다. 스레드 수는 검사에서 직접 지정했고 코어 고정 없이 vCPU 0~15를 사용했다. 연구용 probe는 자식 프로세스에서 스케줄을 지정한다. 기존 시간 실험은 AC 연결과 `OMP_PLACES=cores`, `OMP_PROC_BIND=spread`, `OMP_WAIT_POLICY=ACTIVE`, `OMP_THREAD_LIMIT=16`을 사용했다. [기존 실험 환경](results/openmp/host.json), [실험 환경 원본](results/openmp/environment.jsonl).

| 실행한 검사 | 새로 확인한 결과 |
| --- | --- |
| `python scripts/check-frozen-inputs.py` | 8/8 SHA-256 일치. 강우 `dd29a864a4248c24213333fd8f08494fbe5d1f1dfcbceec877f61f87cc3e5aa7`, 관측소 표, DEM 두 타일, 격자별 관측소 배정, 배수 래스터, 행정경계 두 파일을 확인했다. [같은 8개 기준 해시](results/openmp/frozen-inputs.json). |
| `python scripts/check-blocks.py` | Block 8·16·32 × 1·4스레드 6/6 조합 통과. 세 모드의 스텝별 CFL 간격과 최고 수심, 구간별 전체 수심과 누적 최대 수심, 물수지, NoData, 열린 경계, Block 경계를 넘는 잔류 유동을 확인했다. |
| `python scripts/probes/openmp_verify.py` | 70/70 합성 계산 경로의 모든 단계에서 수심, 누적 최대 수심, CFL 지문이 Original Reference 1스레드와 비트 단위로 일치했다. 물수지와 계측 작업량 검사도 통과했다. 관측한 최대 절대 물수지 오차는 약 `9.75e-10 m³`이며 판정에는 기존 `max(1e-7 m³, 누적 유입 강우량 × 1e-10)`을 적용했다. 세 바이너리의 SHA-256과 전체 궤적 지문이 기존 원본과 일치했다. [기존 OpenMP 검증 원본](results/openmp/synthetic.json). |

재현할 때는 WSL에서 저장소 루트를 현재 디렉터리로 두고 실행한다. 아래 명령은 기존 빌드와 결과 파일에 손대지 않고 별도 임시 디렉터리에 출력한다.

```bash
export PYTHONPATH="$PWD/src" ANTIFLOOD_DATASET="$PWD/Dataset" PYTHONDONTWRITEBYTECODE=1
py=python
scratch=$(mktemp -d /tmp/antiflood-openmp.XXXXXX)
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

기본 바이너리 SHA-256은 `1e3392cb6960e1ff984a76e73afc0360667c1bd67b72b231db2ac0089465dbfd`다. 이 확인에서는 서울 전역 재생, Strong Scaling·스케줄·Triad 시간 실험, 스트림 복구, 대시보드와 Solar 실검증은 실행하지 않았다. 서울 세 모드 검증의 기존 근거는 1절에 있으며, 다시 필요할 때는 AC를 연결하고 새 `ANTIFLOOD_OUTPUT`을 지정한 뒤 `python scripts/stream-experiment.py fair-pilot extreme`을 사용한다.

## 9. NetCDF4 저장과 조회 검증

국지성 호우 완료 실행 `bfa299a9146b41f7bb5a93aa683cd65b`를 WSL Ubuntu에서 `netCDF4 1.7.5.1.post1`로 변환했다. 이 실행은 동결 입력의 2022년 8월 17일 13:10부터 18:30까지(KST, 끝 경계 제외)를 Optimized, 4스레드, 16×16 Block, 배수 계수 1.0, 열린 외곽, 10분 저장 조건으로 계산했다. 프레임 순서대로 이은 little-endian float32 수심의 SHA-256은 `de1fab21836a19fd53e974c67c1bc400bbfb731d37e0aa2e2844320f870af896`이다. 변환 전후에 원본 파일 71개의 SHA-256이 모두 같았다.

- 프레임 32개의 순서, ID, UTC 시각, `(1074, 1328)` float32 수심 바이트가 원본과 일치했다. 사건 최대 수심, 유효 마스크, EPSG:5181과 affine에서 얻은 셀 중심 좌표도 대조했다. NetCDF4의 자동 마스크와 스케일링을 끈 상태에서 값과 자료형을 확인했다.
- 기존 지역 통계 API에 프레임 `00016`의 자치구 통계를 요청했다. NetCDF4와 NPZ의 응답 본문이 같았고, NetCDF4 쪽은 기존 수심 읽기 함수를 차단한 상태에서도 응답했다. 같은 파일을 스레드 4개에서 조회해 배열을 읽었다.
- NetCDF4가 없거나 완료 표시가 없거나 손상됐을 때, 프레임 시각이 원본과 다를 때, 라이브러리를 불러올 수 없을 때 기존 NPZ로 조회했다. 실시간 상태로 표시한 복사본은 NetCDF4를 열지 않았고, 기존 NPY 수심도 읽었다. 같은 경로에 변환을 다시 요청하면 기존 파일을 보존하고 종료했다.

동일 격자 변수의 저장 크기와 대표 전체 프레임 읽기 시간은 [연구 기록](RESEARCH.md#412-완료-실행의-netcdf4-저장)에, 측정 원본은 [`results/netcdf4/localized.json`](results/netcdf4/localized.json)에 있다. 저장한 파일을 다시 열 때는 수심 변수가 `crs` 좌표계 변수를 가리키고 그 좌표계가 실행의 EPSG:5181과 같은지도 확인한다. 이번 검증은 저장 및 조회 경로와 대표 API를 대상으로 했다. 물리 엔진 빌드와 스트림 재생 및 복구, 전체 대시보드와 Solar 평가를 다시 실행하지 않았다. 기존 검증은 이 문서의 앞 절에 있다.

## 10. What-if 실행기와 Solar 연구 에이전트 확인

2026-12-07 WSL에서 현재 작업 트리의 Release 엔진으로 확인했다. 새 기능이 연결되는지 보는 최소 확인이며 성능 실험이 아니다.

`scripts/check-whatif.py`를 현재 엔진으로 새로 계산한 여의도 극한 호우 Optimized 실행(`c69e3910…`)의 95번 프레임에 실행해 네 항목 모두 통과했다.

- **원본 격리.** 검사 전체의 전후에 원본 실행 폴더의 모든 파일 바이트 해시가 같았다.
- **같은 조건 분기 일치.** 분기에 원본의 다음 세 구간 관측 강우를 넣으면 시각이 원본 프레임과 같았고, 격자별 최대 수심 차이는 2.6×10⁻⁸m, 5cm 침수 IoU는 1.0이었다. Snapshot을 float32로 저장하기 때문에 0이 아니다. 이 확인용 경로만 미래 프레임을 읽는다.
- **미래 데이터 차단.** Snapshot 이후 프레임을 지운 복사본에서 같은 요청을 계산하면 시간별 결과와 저장 수심이 원본 폴더에서 계산한 것과 비트 단위로 같았다.
- **재사용과 결정성.** 같은 요청은 저장 결과를 다시 썼고, 결과를 지우고 다시 계산하면 마지막 수심이 비트 단위로 같았다. 수량 오차는 -2.7×10⁻¹¹m³였다.

12월 2일에 계산한 서울 전역 실행(`03443a9c…`)의 80번 프레임에서 같은 확인을 하면 최대 수심 차이가 0.15~0.27m였다. 그 실행은 12월 6일 엔진 변경 전 빌드로 계산했기 때문에, 현재 엔진으로 이어 계산하면 원본과 같은 결과가 나오지 않는다. 기준 실험과 What-if는 같은 엔진으로 계산하므로 둘의 비교에는 영향이 없지만, 원본 프레임과 이어 보는 경우에는 이 차이가 남는다. 다만 12월 8일 현재 엔진과 수정 후 지형으로 계산한 서울 전역 실행에서도 습윤 프레임 분기가 최대 0.047m 달랐다. 이 차이는 float32 Snapshot의 반올림을 모델이 키운 결과다(6절).

그래서 12월 8일부터 `check-whatif.py`는 같은 조건 분기의 격자별 최대 차이를 기록만 하고, 서울 5cm 침수 면적과 최대 수심이 원본과 잡음 폭 안에서 같은지로 판정한다. 잡음 폭은 같은 경로에서 계산한 쌍둥이 3개로 구한다. 서울 극한 호우 실행(`71bc1f38…`)의 거의 마른 2번 프레임에서는 격자별 차이가 0이었다. 습윤한 100번 프레임에서는 격자별로 최대 0.047m 달랐지만, 서울 침수 면적 차이(0.0018~0.0090km²)가 잡음 폭(0.0018~0.0216km²) 안이었다. 원본 격리, 미래 데이터 차단, 재사용과 결정성 검사도 두 프레임에서 통과했다.

실제 Solar API(`solar-mini4`)로 세 세션을 끝까지 실행했다.

| 세션 | Snapshot | Solar 요청 | 실험 | 결과 |
| --- | --- | --- | --- | --- |
| 사용자 질문, 서울 전역 | `03443a9c…_00080` | 2 | 기준, 배수 x0.5 (120분, 현재 강우 지속) | 최종 침수 면적 14.31km²에서 17.93km². 결론 문장의 수치가 모두 근거와 맞음. 실험당 13.7초와 16.7초 |
| 사용자 질문, 여의도 | `c69e3910…_00095` | 4 | 기준, 배수 x0.5, 배수 x0.25 (60분) | 영등포구 분석 뒤 후속 실험 하나 추가 |
| 자율 시작, 여의도 실시간 실행 | 실행 중 90번 프레임 | 5 | 기준, 배수 x0.5, 비가 그치는 기준 (60분) | 1시간 사이 침수 면적 0에서 0.16km²로 늘어 시작. 마포구 분석 뒤 비가 그치는 조건을 후속 실험으로 추가 |

잡음 판정을 넣은 뒤 12월 8일에 서울 극한 호우 `71bc1f38…_00100`에서 "다음 1시간 동안 배수능력이 5% 줄면 어느 구의 침수가 늘어나는가"를 실제 Solar로 한 번 실행했다. Solar는 배수 0.95배 실험 하나를 골랐다. 서울 최종 침수 면적 차이 +0.029km²는 잡음 폭 0.0072km²보다 커서 효과로 보고했다. 자치구는 잡음 폭 0.0036km²를 넘은 구로구, 송파구, 금천구만 근거로 넘어갔고, 나머지 22개 구는 근거에서 빠졌다. 답변도 그 세 구만 언급했지만 한국어로 나왔다. 한 번 실행한 기록이며 반복 성공률은 재지 않았다.

자율 세션이 돈 실시간 실행(강우 구간당 1초 기한, 150구간)은 기한 초과가 0건이었고 종단 지연 최대는 0.31초였다. 계산 영역이 작은 여의도에서 잰 값이라 서울 전역에서 같은 결과를 보장하지 않는다.

처음 시험에서 Solar가 관찰 도구만 다섯 번 반복했고, 결론 검사가 실험 조건 수치(60분, 0.5배)를 근거 없는 수치로 버렸다. 관찰은 서버가 먼저 실행하고 이후 요청에는 관찰 도구를 주지 않도록 바꿨고, 실험 조건을 허용 수치로 넘겼다. 확인하지 않은 범위는 Solar 응답의 반복 성공률, 서울 전역 실시간 실행 중 분기 계산이 원본 지연에 주는 영향, 장시간 연속 운영이다.

## 11. 2022년 호우 211개 측정의 반복 집계 오류

211개 호우의 1차 측정은 사건마다 한 줄씩 정상 기록됐다. 211개 모두 두 방식의 단계 수가 같았고, 마지막 프레임과 사건 최대 수심이 바이트까지 같았다. 측정 내내 AC 전원이었다. 문제는 반복 측정에서 나왔다. 호우 후보 211개가 기간 번호 93개를 나눠 쓰는데, 처음 스크립트(`aef3169`)는 반복 대상을 기간 번호로 골랐다. 그래서 기간마다 마지막 호우 하나만 두 번 더 쟀고, 보고서는 그 중앙값을 같은 기간의 다른 호우에도 덮어썼다. 128번 기간의 짧은 호우 네 개가 8월 8일 극한 호우와 같은 199.1초로 나와서 오류를 발견했다. 이 상태의 총 단축은 62.3%였다.

`42a36ca`에서 사건을 시작 시각으로 구분하도록 고쳤다. 이미 잰 반복 24회에는 실제로 잰 호우의 시작 시각을 붙였고(고치기 전 기록은 `repeats-before-fix.jsonl`), 그 호우의 구간 수와 기록된 구간 수가 같은지 확인했다. 그다음 빠진 반복 16회를 더 쟀다. 스크립트 커밋은 바뀌었지만 시간을 잰 코드와 엔진의 해시(`source_sha256` `fdb97feb…`)는 1차 측정과 같다. 반복 측정은 이 해시가 같을 때만 실행되며, 두 커밋은 `summary.json`의 `harness_commits`에 남겼다. 원래 계획한 15개에 더해, 고치기 전에 잘못 고른 호우 5개도 세 번 측정한 기록으로 남아 20개가 세 번 측정됐다.

세 번 잰 20개 사건에서 Fair Reference 시간의 반복 간 차이는 1.3% 이하였다. Optimized는 1초 이상 걸린 사건에서 5.5% 이하였고, 0.4초 안팎의 짧은 사건 하나만 0.37초와 0.51초로 37% 차이가 났다. 고친 뒤의 총 단축은 67.2%, 사건별 중앙값은 82.7%다.

## 12. 입력 속도 실험의 대기열 모형 기각

입력 속도 실험(`d7f646a`)은 4초 주기 실행에서 잰 입력별 처리 시간으로 더 빠른 주기의 게시 시각을 예측하는 단일 서버 대기열 모형을 미리 정했다. 수용 기준은 모든 모드와 주기에서 반복 중앙값이 입력별 지연 오차 p95 max(0.1초, 주기의 25%) 이하, 기한 초과율 차이 3%p 이하, 지연 P95 상대 오차 15% 이하인 것이었다. 2초 주기만 기준을 통과했고, 1.5초 이하에서는 지연 오차 p95가 0.29~3.23초로 기준을 넘었다. 같은 입력의 계산 시간 합이 실행마다 4초 실행보다 1~22% 길었고, 이 차이가 밀린 대기열에서 누적됐다. 규칙대로 모형을 다시 맞추지 않았고 2022년 전체 입력에 대한 외삽도 보고하지 않는다. 이 실행 간 변동의 원인(발열, 전력 관리, WSL 스케줄링)은 확인하지 않았다. 기한 초과율 예측 자체는 실제와 2.7%p 안에서 맞았다.

## 13. 관측소 격자 배정 파일의 내용 검사

12월 8일 점검에서 `Dataset/processed/spatial_mapping/seoul_gauges_30m.npz`가 사라져 동결 입력 검사가 8개 중 7개만 통과했다. 이 파일은 감사 스크립트가 만든 파생 파일이고, 실행은 DEM과 관측소 위치로 같은 배정을 매번 다시 계산한다. 현재 NumPy 2.5.5로 다시 만들면 크기는 기록과 같은 35,042바이트지만 해시가 다르다. 현재 NumPy는 ZIP 항목 시각을 1980-01-01로 고정하므로, 원본을 쓸 때의 시각이 남아 있었다고 보고 2026년 1월 1일부터 12월 8일까지 2초 단위로 네 항목의 시각을 바꿔 기록 해시를 찾았다. 일치하는 조합은 없었다. 원본은 시각 외의 바이트도 달랐던 것으로 보이며, 원래 바이트는 복원할 수 없다.

그래서 `check-frozen-inputs.py`가 이 파일을 파일 해시 대신 내용으로 검사하도록 바꿨다. 실행이 쓰는 배정이 유효 격자마다 독립적으로 계산한 최근접 관측소와 같아야 한다. 그 배정을 정하는 관측소 위치 원본(`raw/rainfall/stations_epsg5181.zip`)은 해시 검사에 새로 넣었다. 기록된 해시 `bbf12974…`는 결과에 그대로 남긴다. 12월 9일 실행에서 해시 검사 8개가 모두 일치했고, 837,154개 격자 중 최근접 관측소와 다른 배정은 0개였다([근거](results/frozen-inputs/check-content-mapping.json)).

## 14. SFINCS subgrid 엔진의 합성 검증

AntiFlood 2.0의 SFINCS 연결(RESEARCH 3.8절)이 명세의 완료 조건을 지키는지 작은 합성 지형 10개로 확인했다. 각 사례는 HydroMT로 정적 모델을 만들고 실제 XMI 작업 프로세스로 계산한다. 엔진의 float32 저류량은 마른 셀에도 약 10⁻⁶m³의 표현 오차를 남기므로, 부피는 시작 시각과의 차이로 비교하고 허용 오차를 10⁻³m³로 두었다. 12월 11일 실행에서 10개가 모두 통과했다.

| 사례 | 확인한 성질 | 결과 |
| --- | --- | --- |
| 1. 닫힌 평지 | 강우, 침투, 미세 저류, 지표 저류의 수지 | 강우 1,440m³ = 침투 259.2 + 미세 저류 28.8 + 지표 저류 1,152, 잔차 0.0000% |
| 2. 경사면 | 강우 뒤 물이 낮은 쪽으로 빠짐 | 48셀 중 44셀이 5cm 미만, 최대 유속 0.123m/s |
| 3. 셀 안의 도랑 | subgrid가 30m 평균 지형이 못 담는 저류를 표현 | 같은 수위에서 도랑 셀 225m³, 균일 지형 0m³; 9,000m³ 중 8,674 저류, 551 유출 |
| 4. 건물 벽 | 막힌 면의 얇은 둑, 지붕 강우의 이동 | 막힌 면 6개에 둑 6개, 건너편 변화 0; 우회 642.9m³; 지붕 면적 1,950m² 모두 이동 |
| 5. 하천 수위 경계 | 경계가 시간에 따라 바뀌는 수위를 따름; 낮은 수위에서 도시→하천, 높은 수위에서 하천→도시 | 1시간 동안 9m에서 6m로 내린 수위를 30분 7.500m, 60분 6.000m로 따름; 6m 수위에서 +1,508.8m³ 유출, 11m 수위에서 −16,501.0m³ 유입 |
| 6. 배수 구역과 펌프 | 구역 한도, 펌프 한도, 역류 방지 | 구역→취수 1,255.6m³(한도 1,260), 펌프 1,251.1m³(한도 2,100), 역방향 0; 역류 방지가 없으면 664.46m³ 역류 |
| 7. 10분 스트림 | 목표 시각 정확도와 입력 부피 | 엔진 시각 600, 1,200, 1,800초; 지표 저류 변화 [162, 0, 97.2]m³ = 입력 |
| 8. 재생과 연속 계산 | `forcing.ndjson` 재생이 연속 계산과 같음 | 최대 차이 0 (비트 단위 일치) |
| 9. 하천 교환 단면 | 경계 띠를 둘러싼 단면의 유량 적분이 부피 수지와 같음 | 낮은 수위 부피 1,724.8m³, 단면 1,690.0m³; 높은 수위 부피 −16,501.0m³, 단면 −16,704.2m³ |
| 10. 가상 집수정 | 취수점보다 낮은 배수 구역이 집수정으로만 빠지고, 집수정은 지표와 직접 교환하지 않음 | 취수점이 둑(12m) 위에 있으면 구역(10m)에서 빠진 물 0, 대신 마른 취수점에서 1,440m³ 역류; 집수정을 두면 구역→집수정 1,255.6m³, 펌프 1,251.1m³, 집수정 저류는 음수가 되지 않음; 옆 웅덩이 720.0m³ 그대로; 전체 3,720.0m³ 보존 |

사례 6은 배수 구성 요소가 명세대로 동작하는지만 본 것이다. 7번 사례가 통과한 것은 `update_until` 패치 이후이며, 패치 전에는 600초 목표가 605.78초에서 멈췄다.

재현은 `python scripts/check-sfincs.py`이고 판정 원본은 [`sfincs-v2/checks.json`](results/sfincs-v2/checks.json)이다.

### 셀 마스크의 경계 코드가 사라진 문제

12월 10일 수정 전에 만든 SFINCS 모델은 모두 수위 경계(msk=2)와 유출 경계(msk=3) 없이 계산됐다. HydroMT의 `create_active`는 마스크를 참거짓 배열로 만드는데, `model.py`가 그 배열에 값을 덮어써서 2와 3이 모두 1(참)로 저장됐다. 엔진 로그에는 "no open boundary points found in mask!"가 남았지만 검사가 이를 보지 않았다. 수위를 일정하게 둔 처음의 사례 5도 통과했는데, 경계 띠가 시작 수위를 담은 닫힌 저수지처럼 동작해 교환 방향이 우연히 맞았기 때문이다.

강변 공원 진단에서 발견했다. 한강 시험 영역의 국지성 호우 실행에서 경계 띠, 수신 셀, 둔치 웅덩이의 수면이 29시간 동안 5.400m에 머물렀는데, `sfincs.bzs`의 관측 수위는 같은 기간 4.71m에서 3.50m로 내려갔다. 이제 `model.py`는 마스크를 정수형으로 넣고, 저장한 `sfincs.nc`의 마스크가 AntiFlood 마스크와 다르면 모델 생성을 멈춘다. 사례 5에는 수위가 시간에 따라 내려가는 사례를 더했다. 경계 띠 중 육지와 맞닿지 않은 바깥 열은 엔진이 경계점으로 쓰지 않아 시작 수위를 유지하므로, 판정은 육지 쪽 열의 수위로 한다.

따라서 RESEARCH 4.13절의 대체 구성 결과와 `seoul_integrated` 기준 실행(`integrated_*`)은 유출 경계와 하천 수위 경계가 없는 계산이다. 두 결과는 수정 전 비교 기준으로 보존한다.

### 관측소 하나의 수위를 하천 끝까지 쓴 문제

마스크를 고친 첫 최종 실행(`*-final-v1-*`)에서도 무강우 창의 5cm 이상 면적이 65.7km²로 남았고, 29시간 동안 하천 경계로 약 103억m³가 들어와 거의 같은 양이 가장자리 유출 경계로 나갔다. 원인은 수위 보간 규칙이었다. 두 관측소 사이가 아닌 하천 구간에는 가장 가까운 관측소의 수위를 그대로 썼는데, 하류로 갈수록 하천 바닥은 낮아지므로 경계 수위가 둑보다 높아졌다. 경계 셀의 중앙 수위와 맞닿은 육지의 가장 낮은 열린 화소를 비교하면 탄천 432셀 중 362셀이 0.3m 넘게 높았고(대곡교에서 3km 넘게 떨어진 곳은 5.5~6.7m), 중랑천 하류와 우이천은 약 4.9m, 한강 양 끝은 약 1.4m 높았다. 두 관측소 사이를 보간한 한강 구간에서는 이런 차이가 거의 없었다.

이제 관측 수위 경계는 같은 하천의 두 관측소 사이 구간에만 건다(`integrated.py`의 `river_boundaries`). 그 밖의 하천 구간은 일반 지형으로 계산하며, 관측소가 하나뿐인 탄천, 우이천, 양재천은 수위 경계가 없다. 수정 뒤 무강우 창의 하천 유입은 약 0.8억m³, 가장자리 유출은 약 1.1억m³로 줄었다.

### 취수점보다 낮은 배수 구역과 역류

수위 경계를 고친 뒤에도 무강우 창의 침수 59.8km²가 남았다. 이 물은 사건 시작 프레임에 이미 있었고 6시간 동안 거의 줄지 않았다. 스핀업 중 7월 31일 비 약 6,800만m³가 고인 것이다. 남은 물 3,140만m³ 중 1,810만m³가 배수 구역 안에 있었고, 젖은 구역 셀 28,080개 중 20,089개(72%)는 수위가 자기 취수점보다 낮았다. SFINCS urban drainage는 셀 수위가 출구 수위보다 높을 때만 배수하고, 반대면 역류시킨다. 취수점은 펌프장 옆 지표 셀이라 둑 위처럼 구역보다 높은 경우가 많았다.

사례 10이 이 상황을 재현한다. 취수점이 마른 상태여도 역류는 설계 유량만큼 일어나, 취수점 저류가 −1,440m³가 되고 구역에는 그만큼 물이 생겼다. 전체 합은 맞으므로 `budgets.csv`의 잔차로는 드러나지 않는다. 서울 계산에서 이 역류가 웅덩이를 얼마나 키웠는지는 따로 재지 않았다.

이제 취수점은 가상 집수정이다(RESEARCH 3.8절). 바닥을 구역의 가장 낮은 화소보다 0.1m 낮추고 thin dam으로 네 면을 막아, 구역 셀은 물이 있을 때만 배수하고 마른 집수정에서 역류가 생기지 않는다. 사례 10에서 집수정 저류는 음수가 되지 않았고, 옆 웅덩이와도 물을 주고받지 않았다.

서울 실행에서는 다음 두 가지를 따로 확인했다. 먼저 세부 지형 래스터가 계산 격자보다 반 칸(15m) 넓게 저장되어, 처음 구현에서 셀별 화소를 자를 때 반 칸씩 어긋났다. 비가 오지 않았는데도 강남 시험 영역에 1.7km²의 침수가 잡혀 발견했고, 래스터 좌표에서 위치를 계산하도록 고친 뒤 모든 셀의 초기 수위가 그 셀 최저 화소 표고와 정확히 같아졌다. 다음으로 엔진은 열린 경계(msk=3)로 나간 양을 경계별로 기록하지 않는다. 그래서 `budgets.csv`의 `unresolved_residual_m3`(엔진에 넣은 순유출 − 활성 셀 저류 변화)는 0으로 맞추지 않고 그대로 남긴다. 극한 창에서 이 값은 순유출의 2.5%였다(RESEARCH 4.13절).
