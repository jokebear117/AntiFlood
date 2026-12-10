# SFINCS (AntiFlood 2.0 engine)

AntiFlood 2.0은 Deltares SFINCS를 수정 없이 빌드해 쓰는 것을 원칙으로 한다. 소스와 바이너리는 저장소에 넣지 않고, 아래 고정 태그를 받아 `scripts/build-sfincs.sh`로 WSL에서 빌드한다.

| 항목 | 값 |
| --- | --- |
| upstream | https://github.com/Deltares/SFINCS |
| 태그 | `v2.5.0_Hautacam_release` |
| 커밋 | `9491715c5b384c77350bd5f262f1a9afb7f33040` |
| 라이선스 | GPL-3.0. 배포할 때는 upstream 라이선스·저작권 고지와 대응 소스, 아래 패치를 함께 제공해야 한다. 별도 worker 프로세스 구조는 기술적 격리일 뿐 라이선스 의무를 면제하지 않는다. |
| 빌드 | upstream `source/build_scripts/build_gfortran_cpu.sh`와 같은 configure 옵션에 `--enable-shared`, `-fPIC`를 더해 `bin/sfincs`와 `lib/libsfincs.so`를 같은 소스로 만든다. Fortran 모듈 의존성 때문에 `make`는 직렬로 실행한다. |
| 필요 패키지 | gfortran, autoconf, automake, libtool, m4, pkg-config, libnetcdff-dev |

## 패치

`patches/`의 패치는 빌드 전에 적용된다.

| 파일 | 내용과 이유 |
| --- | --- |
| `0001-update-until-exact-end-time.patch` | `sfincs_lib.f90`의 시간 루프는 목표 시각에서 마지막 간격을 자르지 않아 `update_until(600)`이 605.78초처럼 한 단계만큼 넘어간다. 그러면 10분 강우 부피(`qext`×시간)와 프레임 시각이 구간 경계와 맞지 않는다. XMI `update_until` 호출(`dtrange > 0`)에서만 마지막 간격을 `tend - t`로 줄이고 `t = tend`로 맞춘다. 간격을 줄이면 Courant 수가 낮아질 뿐이며, 실행 파일 경로(`dtrange < -999`)와 수치 기법은 바뀌지 않는다. |
