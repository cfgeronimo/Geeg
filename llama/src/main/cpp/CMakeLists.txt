cmake_minimum_required(VERSION 3.22)
project(geeg_llama C CXX)

# llama.cpp at a fixed release tag, fetched at build time from GitHub.
include(FetchContent)
set(LLAMA_BUILD_COMMON OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_APP OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_HTML OFF CACHE BOOL "" FORCE)
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
if(GEEG_ARM_BASELINE)
    # Farm build only: the oldest worker phones (Snapdragon 835, ARMv8.0) have no dot-product or
    # fp16 instructions, and the N30 build below dies on them with an illegal instruction.
    set(GGML_CPU_ARM_ARCH "armv8-a" CACHE STRING "" FORCE)
else()
    # Snapdragon 695 (Cortex-A78/A55): dot-product and fp16 instructions.
    set(GGML_CPU_ARM_ARCH "armv8.2-a+dotprod+fp16" CACHE STRING "" FORCE)
endif()
FetchContent_Declare(
    llama_cpp
    GIT_REPOSITORY https://github.com/ggml-org/llama.cpp.git
    GIT_TAG b13298
    GIT_SHALLOW TRUE
)
FetchContent_MakeAvailable(llama_cpp)

add_library(geeg_llama SHARED geeg_llama.cpp)
target_link_libraries(geeg_llama PRIVATE llama android log)
