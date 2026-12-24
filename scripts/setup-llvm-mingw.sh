#!/usr/bin/env bash
set -euo pipefail

version=${LLVM_MINGW_VERSION:-20261215}
case "$version" in
    20261215) sha256=7f4e94c4c3a22644d55d161c15c3c0cb4aae2373a83af87e460bb8c0af7058be ;;
    20251104) sha256=3aed6fa47be909884cb3e5634d6b7254604d7104832d6312f8435fb23d5a9bab ;;
    *) echo "Unsupported LLVM-MinGW version: $version" >&2; exit 2 ;;
esac
name=llvm-mingw-$version-ucrt-ubuntu-22.04-x86_64
dir=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/llvm-mingw.XXXXXXXX")
url="https://github.com/mstorsjo/llvm-mingw/releases/download/$version/$name.tar.xz"
curl --fail --location --silent --show-error --retry 4 --proto '=https' --proto-redir '=https' \
    "$url" -o "$dir/download.tar.xz"
(cd "$dir" && printf '%s  %s\n' "$sha256" download.tar.xz | sha256sum --check >&2)
tar -xJf "$dir/download.tar.xz" -C "$dir"
unlink "$dir/download.tar.xz"
bin="$dir/$name/bin"
for arch in arm64ec aarch64 i686; do
    for tool in clang clang++ widl windres; do
        test -x "$bin/$arch-w64-mingw32-$tool"
    done
done
for tool in llvm-ar llvm-strip; do
    test -x "$bin/$tool"
done
if [[ -n ${GITHUB_PATH:-} ]]; then
    printf '%s\n' "$bin" >> "$GITHUB_PATH"
fi
printf '%s\n' "$bin"
