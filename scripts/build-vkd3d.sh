#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 ]] || { echo 'usage: build-vkd3d.sh OUT_DIR' >&2; exit 2; }
ref=${VKD3D_REF:-master}
[[ $ref == master || $ref =~ ^[0-9a-f]{40}$ ]] || { echo 'VKD3D_REF must be master or a full commit SHA' >&2; exit 2; }
jobs=${VKD3D_JOBS:-$(nproc)}
[[ $jobs =~ ^[1-9][0-9]*$ ]] || { echo 'VKD3D_JOBS must be positive' >&2; exit 2; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
mkdir -p -- "$1"
out=$(cd -- "$1" && pwd)
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/build-vkd3d.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
src=$work/source/vkd3d-proton
cross=$work/cross
mkdir -p "$cross" "$work/stage"

for tool in meson ninja glslangValidator pkg-config zstd; do
    command -v "$tool" >/dev/null || { echo "Missing build dependency: $tool" >&2; exit 1; }
done
for arch in arm64ec i686; do
    for tool in clang clang++ widl windres; do
        command -v "$arch-w64-mingw32-$tool" >/dev/null || { echo "Missing $arch-$tool; run setup-llvm-mingw.sh first" >&2; exit 1; }
    done
done
for tool in llvm-ar llvm-strip; do command -v "$tool" >/dev/null; done
toolpath=$(cd "$(dirname "$(command -v arm64ec-w64-mingw32-clang)")/.." && pwd -P)
toolversion=${LLVM_MINGW_VERSION:-20261215}
if [[ ${toolpath##*/} =~ ^llvm-mingw-([0-9]{8})- ]]; then
    toolversion=${BASH_REMATCH[1]}
    [[ ${LLVM_MINGW_VERSION:-$toolversion} == "$toolversion" ]] || { echo 'Selected LLVM-MinGW does not match PATH' >&2; exit 1; }
fi

url=https://github.com/HansKristian-Work/vkd3d-proton
git clone --single-branch --branch master --filter=blob:none "$url.git" "$src"
if [[ $ref != master ]]; then
    git -C "$src" fetch --filter=blob:none origin "$ref"
    git -C "$src" switch --detach "$ref"
fi
sha=$(git -C "$src" rev-parse HEAD)
tag=$(git -C "$src" describe --abbrev=0 --tags --match 'v[0-9]*')
[[ $tag =~ ^v[0-9][A-Za-z0-9._+-]*$ ]] || { echo "Unexpected version tag: $tag" >&2; exit 1; }
distance=$(git -C "$src" rev-list --count "$tag..HEAD")
version="${tag#v}-$distance"
SOURCE_DATE_EPOCH=$(git -C "$src" show -s --format=%ct HEAD)
export SOURCE_DATE_EPOCH
python3 "$here/overlays.py" vkd3d "$src" "$sha" "$work/overlays.md"
git -C "$src" submodule update --checkout --init --recursive --depth 1 --jobs="$(nproc)"

cross_file() {
    local arch=$1 family=$2 cpu=$3
    cat > "$cross/$arch.ini" <<CROSS
[binaries]
c = '$arch-w64-mingw32-clang'
cpp = '$arch-w64-mingw32-clang++'
ar = 'llvm-ar'
strip = 'llvm-strip'
windres = '$arch-w64-mingw32-windres'
widl = '$arch-w64-mingw32-widl'
pkg-config = 'pkg-config'
[host_machine]
system = 'windows'
cpu_family = '$family'
cpu = '$cpu'
endian = 'little'
CROSS
}
cross_file arm64ec aarch64 aarch64
cross_file i686 x86 i686

for spec in 'arm64ec system32' 'i686 syswow64'; do
    read -r arch folder <<< "$spec"
    build=$work/build-$arch
    dest=$work/stage/$folder
    meson setup "$build" "$src" --cross-file "$cross/$arch.ini" --buildtype release --strip
    ninja -C "$build" -j "$jobs" libs/d3d12/d3d12.dll libs/d3d12core/d3d12core.dll
    mkdir -p "$dest"
    for lib in d3d12 d3d12core; do
        install -m 0644 "$build/libs/$lib/$lib.dll" "$dest/$lib.dll"
        llvm-strip --strip-all "$dest/$lib.dll"
    done
done

python3 "$here/package-wcp.py" vkd3d --stage "$work/stage" --version-name "$version" --out "$out"
printf '### VKD3D-Proton\n- Source: [HansKristian-Work/vkd3d-proton @ `%s`](%s/commit/%s), ref `%s`.\n- Version: `%s` (%s commits after `%s`).\n- Architectures: ARM64EC `system32`, x86 `syswow64`.\n' \
    "${sha:0:7}" "$url" "$sha" "${ref:0:7}" "$version" "$distance" "$tag" > "$out/vkd3d.md"
cat -- "$work/overlays.md" >> "$out/vkd3d.md"
subject=$(git -C "$src" log -1 --format=%s "$sha" | python3 -c 'import html,sys; print(html.escape(" ".join(sys.stdin.read().split())[:220]))')
printf -- '- Upstream commit: <code>%s</code>\n' "$subject" >> "$out/vkd3d.md"
