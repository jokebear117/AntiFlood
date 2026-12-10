#!/usr/bin/env bash
# Build SFINCS v2.5.0 (Hautacam) as a CLI and a shared library (libsfincs.so) for the XMI worker.
# Follows the upstream source/build_scripts/build_gfortran_cpu.sh, but enables shared builds with -fPIC.
# Usage (WSL Ubuntu, needs gfortran autoconf automake libtool m4 pkg-config libnetcdff-dev):
#   bash scripts/build-sfincs.sh [prefix]     # default prefix: ~/sfincs/install
set -euo pipefail

TAG="v2.5.0_Hautacam_release"
COMMIT="9491715c5b384c77350bd5f262f1a9afb7f33040"
ROOT="${SFINCS_ROOT:-$HOME/sfincs}"
PREFIX="${1:-$ROOT/install}"
SRC="$ROOT/src"

mkdir -p "$ROOT"
if [ ! -d "$SRC/.git" ]; then
  git clone --depth 1 --branch "$TAG" https://github.com/Deltares/SFINCS.git "$SRC"
fi
actual="$(git -C "$SRC" rev-parse HEAD)"
if [ "$actual" != "$COMMIT" ]; then
  echo "SFINCS source is at $actual, expected $COMMIT ($TAG)" >&2
  exit 1
fi

PATCHES="$(cd "$(dirname "$0")/.." && pwd)/engine/sfincs/patches"
BUILD="$ROOT/build"
rm -rf "$BUILD" "$ROOT/patched"
mkdir -p "$ROOT/patched"
cp -r "$SRC/source" "$ROOT/patched/source"
# AntiFlood patches (documented in engine/sfincs/README.md); they do not touch the numerical scheme.
for patch in "$PATCHES"/*.patch; do
  patch -d "$ROOT/patched" -p1 --forward < "$patch"
done
cp -r "$ROOT/patched/source" "$BUILD"
cd "$BUILD"
# Upstream uses dos2unix; sed does the same without an extra package.
find . \( -name '*.m4' -o -name '*.ac' -o -name '*.am' -o -name '*.f90' -o -name '*.F90' -o -name '*.sh' \) -print0 \
  | xargs -0 sed -i 's/\r$//'

autoreconf -if > "$ROOT/autoreconf.log" 2>&1
FLAGS="-fopenmp -O3 -fPIC -fallow-argument-mismatch -w"
./configure FCFLAGS="$FLAGS" FFLAGS="$FLAGS" CFLAGS="-O3 -fPIC" FC=gfortran \
  --enable-shared --prefix="$PREFIX" > "$ROOT/configure.log" 2>&1
# Serial make: the Fortran module dependencies are not declared, so -j breaks the build order.
make > "$ROOT/make.log" 2>&1
make install > "$ROOT/install.log" 2>&1

echo "SFINCS $TAG ($COMMIT) installed to $PREFIX"
find "$PREFIX" -name 'sfincs' -type f -o -name 'libsfincs*.so*' | sort
