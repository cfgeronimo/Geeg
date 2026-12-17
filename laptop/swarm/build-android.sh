#!/bin/sh
# Builds llama-server + llama-bench for the worker phones (static, stripped). Run from Git Bash.
# Source: llama.cpp tag b13304 (commit 2dbf557c4), same as the laptop's C:\Tools\llama.cpp.
# RPC=1 builds only ggml-rpc-server (GGML_RPC=ON) into .build/<name>-rpc, for the split-model test.
# Speed plan step E (research/SWARM_SPEED_RESEARCH.md), both separate binaries; the two default ones never change:
#   FP16=1  also builds bin/*-dotprodfp16 (armv8.2-a+dotprod+fp16, as the N30 app) for the A76/A78 phones (P5-P8).
#   OCL=1   builds only bin/llama-server-ocl and bin/llama-bench-ocl (GGML_OPENCL, Adreno kernels, no Qualcomm
#           binary kernel library) for the GPU test on P7/P5. Needs the Khronos OpenCL headers and ICD loader
#           (Apache-2.0), cloned into .build/ocl on first use; the NDK itself is not modified. On the phone run it
#           with LD_LIBRARY_PATH=/vendor/lib64 and check the log names the Adreno, not "llvmpipe".
set -e
J=${J:-4}
RPC=${RPC:-0}
FP16=${FP16:-0}
OCL=${OCL:-0}
NDK=/c/Android/sdk/ndk/27.0.12077973
CMAKE=/c/Android/sdk/cmake/3.22.1/bin/cmake.exe
NINJA=C:/Android/sdk/cmake/3.22.1/bin/ninja.exe
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$HERE/.build/src
[ -d "$SRC" ] || git clone --depth 1 --branch b13304 https://github.com/ggml-org/llama.cpp "$SRC"
mkdir -p "$HERE/bin"
VARIANTS="armv8a:armv8-a dotprod:armv8.2-a+dotprod"
[ "$FP16" = 1 ] && VARIANTS="$VARIANTS dotprodfp16:armv8.2-a+dotprod+fp16"
SUFFIX=""
if [ "$OCL" = 1 ]; then
  O=$HERE/.build/ocl
  [ -d "$O/OpenCL-Headers" ] || git clone --depth 1 https://github.com/KhronosGroup/OpenCL-Headers "$O/OpenCL-Headers"
  [ -d "$O/OpenCL-ICD-Loader" ] || git clone --depth 1 https://github.com/KhronosGroup/OpenCL-ICD-Loader "$O/OpenCL-ICD-Loader"
  "$CMAKE" -S "$O/OpenCL-ICD-Loader" -B "$O/icd" -G Ninja -DCMAKE_MAKE_PROGRAM=$NINJA \
    -DCMAKE_TOOLCHAIN_FILE=$NDK/build/cmake/android.toolchain.cmake -DANDROID_ABI=arm64-v8a \
    -DANDROID_PLATFORM=android-28 -DCMAKE_BUILD_TYPE=Release -DOPENCL_ICD_LOADER_HEADERS_DIR="$O/OpenCL-Headers"
  "$CMAKE" --build "$O/icd" -j "$J"
  VARIANTS="dotprod:armv8.2-a+dotprod"; SUFFIX="-ocl"
fi
for v in $VARIANTS; do
  name=${v%%:*}; arch=${v#*:}; B=$HERE/.build/$name
  TARGETS="llama-server llama-bench"; EXTRA=""
  if [ "$RPC" = 1 ]; then B=$B-rpc; TARGETS="ggml-rpc-server"; EXTRA="-DGGML_RPC=ON"; fi
  if [ "$OCL" = 1 ]; then
    B=$B-ocl
    EXTRA="-DGGML_OPENCL=ON -DGGML_OPENCL_USE_ADRENO_KERNELS=ON -DGGML_OPENCL_USE_ADRENO_BIN_KERNELS=OFF \
      -DGGML_OPENCL_ADRENO_BIN_KERNELS_FETCH=OFF -DOpenCL_INCLUDE_DIR=$O/OpenCL-Headers -DOpenCL_LIBRARY=$O/icd/libOpenCL.so"
  fi
  "$CMAKE" -S "$SRC" -B "$B" -G Ninja -DCMAKE_MAKE_PROGRAM=$NINJA \
    -DCMAKE_TOOLCHAIN_FILE=$NDK/build/cmake/android.toolchain.cmake \
    -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 -DANDROID_STL=c++_static \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF \
    -DGGML_CPU_ARM_ARCH=$arch -DLLAMA_CURL=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF $EXTRA
  "$CMAKE" --build "$B" -j "$J" --target $TARGETS
  for t in $TARGETS; do
    if [ "$OCL" = 1 ]; then OUT="$HERE/bin/$t$SUFFIX"; else OUT="$HERE/bin/$t-$name"; fi
    $NDK/toolchains/llvm/prebuilt/windows-x86_64/bin/llvm-strip.exe -o "$OUT" "$B/bin/$t"
  done
done
ls -l "$HERE/bin"
