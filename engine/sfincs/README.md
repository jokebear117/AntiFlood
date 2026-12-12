# SFINCS 빌드와 패치

Copyright (C) Stichting Deltares, 2016-2026.

[빌드 스크립트](../../scripts/build-sfincs.sh)는 [Deltares 소스](https://github.com/Deltares/SFINCS/tree/9491715c5b384c77350bd5f262f1a9afb7f33040)를 받아 2026년 12월 10일 작성한 구간 종료 패치를 적용한다. 원본 소스와 바이너리는 저장소에 포함하지 않는다. 이 디렉터리의 [GPL-3.0 전문](LICENSE)은 SFINCS에 해당한다. 수정본을 배포할 때는 변경 사실과 날짜, 저작권 및 라이선스 고지를 유지하고 GPL에 따라 대응 소스를 제공해야 한다. 외부 구성 요소별 고지는 [원본 설명서](https://github.com/Deltares/SFINCS/blob/9491715c5b384c77350bd5f262f1a9afb7f33040/README.rst)에 있다.

| 항목 | 값 |
| --- | --- |
| upstream | https://github.com/Deltares/SFINCS |
| 태그 | `v2.5.0_Hautacam_release` |
| 커밋 | `9491715c5b384c77350bd5f262f1a9afb7f33040` |
| 빌드 | upstream `source/build_scripts/build_gfortran_cpu.sh`와 같은 configure 옵션에 `--enable-shared`, `-fPIC`를 더해 `bin/sfincs`와 `lib/libsfincs.so`를 같은 소스로 만든다. Fortran 모듈 의존성 때문에 `make`는 직렬로 실행한다. |
| 필요 패키지 | gfortran, autoconf, automake, libtool, m4, pkg-config, libnetcdff-dev |

## 패치

`patches/`의 패치는 빌드 전에 적용된다.

| 파일 | 내용과 이유 |
| --- | --- |
| `0001-update-until-exact-end-time.patch` | `sfincs_lib.f90`의 시간 루프는 목표 시각에서 마지막 간격을 자르지 않아 `update_until(600)`이 605.78초처럼 한 단계만큼 넘어간다. 그러면 10분 강우 부피(`qext`×시간)와 프레임 시각이 구간 경계와 맞지 않는다. XMI `update_until` 호출(`dtrange > 0`)에서만 마지막 간격을 `tend - t`로 줄이고 `t = tend`로 맞춘다. 간격을 줄이면 Courant 수가 낮아질 뿐이며, 실행 파일 경로(`dtrange < -999`)와 수치 기법은 바뀌지 않는다. |
