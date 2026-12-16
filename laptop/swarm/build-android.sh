#!/bin/sh
# Builds llama-server + llama-bench for the worker phones (static, stripped). Run from Git Bash.
# Source: llama.cpp tag b13304 (commit 2dbf557c4), same as the laptop's C:\Tools\llama.cpp.
# RPC=1 builds only ggml-rpc-server (GGML_RPC=ON) into .build/<name>-rpc, for the split-model test.
set -e
J=${J:-4}
RPC=${RPC:-0}
NDK=/c/Android/sdk/ndk/27.0.12077973
CMAKE=/c/Android/sdk/cmake/3.22.1/bin/cmake.exe
NINJA=C:/Android/sdk/cmake/3.22.1/bin/ninja.exe
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$HERE/.build/src
[ -d "$SRC" ] || git clone --depth 1 --branch b13304 https://github.com/ggml-org/llama.cpp "$SRC"
mkdir -p "$HERE/bin"
for v in "armv8a:armv8-a" "dotprod:armv8.2-a+dotprod"; do
  name=${v%%:*}; arch=${v#*:}; B=$HERE/.build/$name
  TARGETS="llama-server llama-bench"; EXTRA=""
  if [ "$RPC" = 1 ]; then B=$B-rpc; TARGETS="ggml-rpc-server"; EXTRA="-DGGML_RPC=ON"; fi
  "$CMAKE" -S "$SRC" -B "$B" -G Ninja -DCMAKE_MAKE_PROGRAM=$NINJA \
    -DCMAKE_TOOLCHAIN_FILE=$NDK/build/cmake/android.toolchain.cmake \
    -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 -DANDROID_STL=c++_static \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF \
    -DGGML_CPU_ARM_ARCH=$arch -DLLAMA_CURL=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF $EXTRA
  "$CMAKE" --build "$B" -j "$J" --target $TARGETS
  for t in $TARGETS; do
    $NDK/toolchains/llvm/prebuilt/windows-x86_64/bin/llvm-strip.exe -o "$HERE/bin/$t-$name" "$B/bin/$t"
  done
done
ls -l "$HERE/bin"
