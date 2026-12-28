#!/usr/bin/env bash
set -euo pipefail

[[ $# = 1 ]] || { echo "usage: $0 OUT_DIR" >&2; exit 2; }
ref=${FEX_REF:-main}
[[ $ref == main || $ref =~ ^[0-9a-f]{40}$ ]] || { echo 'FEX_REF must be main or a full commit SHA' >&2; exit 2; }
jobs=${FEX_JOBS:-$(nproc)}
[[ $jobs =~ ^[1-9][0-9]*$ ]] || { echo 'FEX_JOBS must be a positive integer' >&2; exit 2; }
scripts=$(cd -- "$(dirname -- "$0")" && pwd)
mkdir -p -- "$1"
out=$(cd -- "$1" && pwd)
for cmd in git cmake ninja python3 gzip xz llvm-strip arm64ec-w64-mingw32-clang aarch64-w64-mingw32-clang; do
    command -v "$cmd" >/dev/null || { echo "Missing: $cmd (use the pinned LLVM-MinGW setup and CMake/Ninja)" >&2; exit 1; }
done
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/build-fex.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
src=$work/source
url=https://github.com/FEX-Emu/FEX
git clone --filter=blob:none --single-branch --branch main --no-checkout "$url.git" "$src"
if [[ $ref != main ]]; then
    git -C "$src" fetch --filter=blob:none --tags origin "$ref"
fi
commit=$(git -C "$src" rev-parse --verify "${ref}^{commit}")
git -C "$src" checkout --detach "$commit"
SOURCE_DATE_EPOCH=$(git -C "$src" show -s --format=%ct HEAD)
export SOURCE_DATE_EPOCH
base=$(git -C "$src" describe --tags --match 'FEX-[0-9]*' --abbrev=0 HEAD)
[[ $base =~ ^FEX-[0-9][A-Za-z0-9._-]*$ ]] || { echo "Unexpected release tag: $base" >&2; exit 1; }
distance=$(git -C "$src" rev-list --count "$base..HEAD")
version="$base-$distance"

python3 "$scripts/overlays.py" fex "$src" "$commit" "$work/overlays.md"
git -C "$src" submodule update --checkout --init --depth 1 --jobs="$(nproc)" -- \
    External/rpmalloc External/unordered_dense External/xxhash External/fmt External/range-v3 Source/Common/cpp-optparse

stage=$work/stage
mkdir -p "$stage/system32"
for triple in arm64ec aarch64; do
    if [[ $triple == arm64ec ]]; then target=arm64ecfex; else target=wow64fex; fi
    build=$work/$triple
    cmake -S "$src" -B "$build" -G Ninja -DTUNE_CPU=cortex-a78 \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_TOOLCHAIN_FILE="$src/Data/CMake/toolchain_mingw.cmake" \
        -DMINGW_TRIPLE="$triple-w64-mingw32" -DCMAKE_INSTALL_PREFIX=/usr \
        -DCMAKE_INSTALL_LIBDIR=/usr/lib/wine/aarch64-windows -DENABLE_JEMALLOC_GLIBC_ALLOC=OFF \
        -DENABLE_ASSERTIONS=OFF -DENABLE_LTO=OFF -DBUILD_TESTING=OFF
    cmake --build "$build" --target "$target" --parallel "$jobs"
    dll="lib${target}.dll"
    cp -- "$build/Bin/$dll" "$stage/system32/$dll"
    llvm-strip --strip-all "$stage/system32/$dll"
done

python3 "$scripts/package-wcp.py" fex --stage "$stage" --version-name "$version" \
    --version-code "${GITHUB_RUN_NUMBER:-1}" --out "$out"
printf '### FEXCore\n- Source: [FEX-Emu/FEX @ `%s`](%s/commit/%s), ref `%s`.\n- Version: `%s` (%s commits after `%s`).\n- Wine modules: ARM64EC + AArch64 WOW64.\n' \
    "${commit:0:7}" "$url" "$commit" "${ref:0:7}" "$version" "$distance" "$base" > "$out/fex.md"
cat -- "$work/overlays.md" >> "$out/fex.md"
subject=$(git -C "$src" log -1 --format=%s "$commit" | python3 -c 'import html,sys; print(html.escape(" ".join(sys.stdin.read().split())[:220]))')
printf -- '- Upstream commit: <code>%s</code>\n' "$subject" >> "$out/fex.md"
