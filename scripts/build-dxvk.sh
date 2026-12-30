#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 || $# == 2 ]] || { echo "usage: build-dxvk.sh OUTDIR [arm64ec|x86]" >&2; exit 2; }
arch=${2:-both}
[[ $arch == both || $arch == arm64ec || $arch == x86 ]] || { echo "Unknown DXVK architecture: $arch" >&2; exit 2; }
mkdir -p -- "$1"
out=$(realpath -- "$1")
helpers=$(cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/dxvk.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
upstream=https://github.com/doitsujin/dxvk
ref=${DXVK_REF:-master}
[[ $ref == master || $ref =~ ^[0-9a-f]{40}$ ]] || { echo "DXVK_REF must be master or a full commit SHA" >&2; exit 1; }
for tool in meson ninja pkg-config zstd arm64ec-w64-mingw32-clang i686-w64-mingw32-clang llvm-strip; do
  command -v "$tool" >/dev/null || { echo "Missing build dependency: $tool" >&2; exit 1; }
done

fetch() { curl --fail --location --silent --show-error --retry 3 --connect-timeout 20 --max-time 180 --proto '=https' --proto-redir '=https' "$1" -o "$2"; }
check() { printf '%s  %s\n' "$1" "$2" | sha256sum --check; }
glslang=16.7.0
fetch "https://github.com/KhronosGroup/glslang/releases/download/$glslang/glslang-$glslang-linux-x86_64-release.tar.gz" glslang.tar.gz
check d0b5b4e5c49555481787cbe609dc1852e5b3c2c077d2ff2c1c1286f2d8697b9c glslang.tar.gz
mkdir glsl
tar -xzf glslang.tar.gz -C glsl bin/glslang
export PATH="$work/glsl/bin:$PATH"
glslang --version

git clone --filter=blob:none --single-branch --branch master "$upstream.git" source
if [[ $ref != master ]]; then git -C source checkout --detach "$ref"; fi
sha=$(git -C source rev-parse HEAD)
SOURCE_DATE_EPOCH=$(git -C source show -s --format=%ct HEAD)
export SOURCE_DATE_EPOCH
tag=$(git -C source describe --tags --abbrev=0 --match 'v[0-9]*')
[[ $tag =~ ^v[0-9]+([.][0-9]+)+$ ]] || { echo "Unexpected DXVK upstream tag: $tag" >&2; exit 1; }
distance=$(git -C source rev-list --count "$tag..HEAD")
[[ $distance =~ ^[0-9]+$ ]]
version="$tag-$distance"
python3 "$helpers/overlays.py" dxvk source "$sha" "$work/overlays.md"
git -C source submodule update --checkout --init --recursive --depth=1 --jobs="$(nproc)"

build_arch() {
  local prefix=$1 family=$2 cpu=$3 dest=$4
  cat > "$dest.ini" <<EOF
[binaries]
c = '$prefix-w64-mingw32-clang'
cpp = '$prefix-w64-mingw32-clang++'
ar = 'llvm-ar'
strip = 'llvm-strip'
windres = '$prefix-w64-mingw32-windres'
widl = '$prefix-w64-mingw32-widl'
pkg-config = 'pkg-config'
[properties]
needs_exe_wrapper = true
[host_machine]
system = 'windows'
cpu_family = '$family'
cpu = '$cpu'
endian = 'little'
EOF
  meson setup --cross-file "$dest.ini" --buildtype release -Db_ndebug=if-release --wrap-mode nodownload "build-$dest" source
  meson compile -C "build-$dest" -j "${BUILD_JOBS:-$(nproc)}"
  mkdir -p "stage/$dest"
  local dll path
  for dll in d3d8 d3d9 d3d10core d3d11 dxgi; do
    path=$dll; [[ $dll != d3d10core ]] || path=d3d10
    install -m 0644 "build-$dest/src/$path/$dll.dll" "stage/$dest/$dll.dll"
    llvm-strip --strip-all "stage/$dest/$dll.dll"
  done
}
if [[ $arch != x86 ]]; then build_arch arm64ec aarch64 aarch64 system32; fi
if [[ $arch != arm64ec ]]; then build_arch i686 x86 i686 syswow64; fi

if [[ $arch == both ]]; then
  python3 "$helpers/package-wcp.py" dxvk --stage stage --version-name "$version" --out "$out"
else
  mv -- stage/* "$out/"
  printf '%s\n%s\n' "$version" "$(git -C source rev-parse 'HEAD^{tree}')" > "$out/build.txt"
fi
cat > "$out/dxvk.md" <<EOF
### DXVK
- Source: [doitsujin/dxvk @ \`${sha:0:7}\`]($upstream/commit/$sha), ref \`${ref:0:7}\`.
- Version: \`$version\` ($distance commits after \`$tag\`).
- Architectures: ARM64EC \`system32\`, x86 \`syswow64\`.
EOF
cat -- "$work/overlays.md" >> "$out/dxvk.md"
title=$(git -C source log -1 --format=%s "$sha" | tr '\140\r\n' '   ')
printf -- '- Upstream commit: <code>%s</code>\n' "${title% }" >> "$out/dxvk.md"
