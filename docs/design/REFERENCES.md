# Reference evidence

원칙: 실제 제품 화면을 수집하고 결과와 비교한다. 웹사이트 랜딩 페이지, Dribbble 컨셉, AI 생성 이미지는 상용 UI의 품질 근거가 아니다. 공식 문서 내 실제 제품 스크린샷은 사용 가능하다. 사이트의 인증/이용조건을 우회하지 않는다. 이미지 저장 및 재배포 조건을 확인하고 허용되지 않으면 URL 및 개인 검토용 캡처 위치만 기록한다.

| ID | 출처 | 분석 대상 | 비교 기준 |
|---|---|---|---|
| F01 | https://help.felt.com/getting-started/tour-the-interface | toolbar, legend, detail panel, table, map | 최우선. 폰트/여백/경계/정렬/선택 상태 |
| F02 | https://felt.com/gallery | 실제 지도 갤러리, 접근 가능한 화면 | 지도와 UI의 조형적 균형 |
| C01 | https://academy.carto.com/building-interactive-maps/introduction-to-carto-builder | 지도, 레이어, 위젯 | 정보 구조/화면 비율/밀도 |
| C02 | https://docs.carto.com/carto-user-manual/maps/layers | 레이어 UI | 복잡한 레이어 구성과 제어 |
| K01 | https://kepler.gl/demo | 실제 지도/레이어 편집 | 범례/지도 대비/툴바/레이어 |
| K02 | https://docs.kepler.gl/docs/user-guides/h-playback | 재생 UI | 시간축/상태/속도 표시 |
| G01 | https://play.grafana.org/ | 실제 성능 패널 | 그래프/수치/축/테이블 |
| G02 | https://grafana.com/developers/saga | 공식 디자인 시스템 | 토큰/컴포넌트/상태 |
| W01 | https://www.windy.com/ | 지도와 시간축 | 강우/시간 탐색의 연결 |
| M01 | https://www.floodmapp.com/respond-solution | 침수 표현 사례 | 수심/침수 범위/위험 정보의 의미 |

공개 소스 참고: https://github.com/keplergl/kepler.gl , https://github.com/grafana/grafana . 공개 코드의 라이선스를 확인한다. 스타일 코드를 무단 복제하지 않는다.

## Evidence record (각 화면마다 복제해 작성)

- ID / URL / 접근일 / 제품 상태 / viewport / 캡처 파일:
- 직접 관찰한 시각적 특성 (정렬, 위계, 여백, 대비, 상태):
- DOM 실측값과 측정 대상 (접근 가능한 경우):
- 스크린샷 기반 추정치 (실측값과 구분):
- 현재 AntiFlood의 비교 대상:
- 발견한 품질 차이와 구체적인 변경:
- 채택하지 않는 요소와 이유:

실측 예: 요소의 getBoundingClientRect()와 getComputedStyle()에서 fontFamily, fontSize, fontWeight, lineHeight, letterSpacing, padding, gap, borderRadius, backgroundColor를 기록한다. 실제 폰트 렌더링은 별도로 확인한다. 전체 화면뿐 아니라 툴바/Inspector/범례/테이블/시간축의 동일 유형 crop을 비교한다. 최소 Felt, CARTO, Grafana, Kepler의 각 관련 화면을 확보하되 접근이 막힌 경우 사유와 공식 대체 화면을 남긴다. 다른 제품의 색과 장식을 무조건 혼합하지 않는다.

캡처는 references/<ID>-<state>.png 형태로 보관한다. 이번 배포본에는 제3자 스크린샷을 포함하지 않았다. 실제 수집 전까지 레퍼런스 분석이 완료된 것으로 간주하지 않는다.
