# Fair Reference 검증

Original Reference(`reference`)를 독립 수치 비교 경로로 보존했다. Fair Reference(`fair`)와 Optimized(`optimized`)는 `engine/wca2d.cpp`의 같은 Block 커널을 사용한다. 두 모드의 강우·배수와 최대 수심 갱신, 세 패스 순서, Block 목록, `float64`, OpenMP 스케줄을 맞췄다. Fair Reference는 모든 유효 셀의 유출 및 수평 유량을 계산한다. Optimized는 활성·수신 Block을 분류해 생략할 계산을 고르고, 분류 비용도 실행 시간에 포함한다.

통합 코드의 `scripts/check-blocks.py`로 Block 8·16·32와 스레드 1·4의 여섯 조합을 확인했다. 무강우, 부분 및 전체 활성, 경계 너머 유동, 잔류수, NoData, 열린 경계에서 CFL 시간 간격과 모든 비교 시점의 수심·최대 수심이 세 모드에서 같았다. 별도 세션의 독립 검증에서도 불규칙한 합성 지형의 46개 물리 단계가 일치했다. 병렬 합산 순서 때문에 수량 진단값에는 작은 차이가 있었다.

## 합성 예비 측정

WSL, GCC 13.3 Release, OpenMP, 유효 셀 147,441개, 16×16 Block, 실제 스레드 4개에서 `scripts/check-blocks.py --pilot`을 실행했다. 모드별로 한 구간 준비 뒤 두 구간을 연속 측정했다. 표는 측정 구간 전체의 엔진 실행 시간이다.

| 조건 | Original Reference | Fair Reference | Optimized |
| --- | ---: | ---: | ---: |
| 무강우, 활성 Block 0% | 0.02370초 | 0.03388초 | 0.00741초 |
| 구간 강우 30mm, 활성 Block 100% | 0.05908초 | 0.06136초 | 0.06914초 |

활성 Block이 모두 필요한 예에서는 Optimized가 Fair Reference보다 약 13% 오래 걸렸다. 해당 합성 입력의 단회 측정이다.



## 서울 극한 호우 TCP 검증

유효 셀 837,154개에서 2022년 8월 7일 22:10부터 8일 23:10 직전까지 실측 강우 150구간을 처리했다. 세 모드의 입력 지문이 같았고, 매 구간의 저장 수심과 사건 최대 수심이 비트 단위로 일치했다. 최대 절대 수심 차이는 0m다.

| 모드 | 단회 계산 시간 |
| --- | ---: |
| Original Reference | 99.11초 |
| Fair Reference | 83.81초 |
| Optimized | 58.49초 |

Fair Reference 대비 Optimized의 계산 시간은 이 실행에서 30.2% 짧았다. 동일한 16×16 Block, 4스레드, 시설 배수, 열린 외곽, 매 구간 수심 저장을 적용했다. 표의 계산 시간은 저장·렌더링과 분리한다. 예비 측정이므로 반복 간 변동은 확인하지 않았다. Original은 `39174ff`에서 시작했고, Fair와 Optimized는 수신기 종료 상태 처리 변경을 적용한 `5cbaf30`에서 실행했다. 세 모드가 사용한 엔진 바이너리는 동일했다. [입력·실행 지문과 검증 결과](REGRESSION_RESULTS.json)
