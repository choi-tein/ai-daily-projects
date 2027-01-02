cmake_minimum_required(VERSION 3.16)
project(quant_bench_cuda LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# CUDA Toolkit 헤더 및 런타임 라이브러리 탐색
set(CUDA_INCLUDE_DIR "/usr/local/cuda/include")
set(CUDA_LIB_DIR "/usr/local/cuda/lib64")

find_library(CUDART_LIB cudart HINTS ${CUDA_LIB_DIR})
find_library(NVML_LIB nvidia-ml HINTS /usr/lib/x86_64-linux-gnu ${CUDA_LIB_DIR}/stubs)

if(EXISTS "${CUDA_INCLUDE_DIR}/cuda_runtime.h" AND CUDART_LIB)
    set(HAS_CUDA_RUNTIME ON)
    message(STATUS "CUDA Runtime 발견: ${CUDART_LIB}")
else()
    set(HAS_CUDA_RUNTIME OFF)
    message(STATUS "CUDA Runtime 미발견: CPU 폴백 모드로 빌드합니다.")
endif()

if(EXISTS "${CUDA_INCLUDE_DIR}/nvml.h" AND NVML_LIB)
    set(HAS_NVML ON)
    message(STATUS "NVML 라이브러리 발견: ${NVML_LIB}")
else()
    set(HAS_NVML OFF)
    message(STATUS "NVML 미발견: VRAM 추정 폴백 모드로 빌드합니다.")
endif()

add_library(quant_bench_core STATIC
    src/gguf_reader.cpp
    src/cuda_timer.cpp
    src/nvml_monitor.cpp
    src/benchmark_runner.cpp
)

target_include_directories(quant_bench_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_compile_options(quant_bench_core PRIVATE -Wall -Wextra)

if(HAS_CUDA_RUNTIME)
    target_include_directories(quant_bench_core PUBLIC ${CUDA_INCLUDE_DIR})
    target_compile_definitions(quant_bench_core PUBLIC QUANT_BENCH_HAS_CUDA=1)
    target_link_libraries(quant_bench_core PUBLIC ${CUDART_LIB})
    set_target_properties(quant_bench_core PROPERTIES BUILD_RPATH "${CUDA_LIB_DIR}")
endif()

if(HAS_NVML)
    target_include_directories(quant_bench_core PUBLIC ${CUDA_INCLUDE_DIR})
    target_compile_definitions(quant_bench_core PUBLIC QUANT_BENCH_HAS_NVML=1)
    target_link_libraries(quant_bench_core PUBLIC ${NVML_LIB})
endif()

find_package(Threads REQUIRED)
target_link_libraries(quant_bench_core PUBLIC Threads::Threads)

add_executable(quant_bench src/main.cpp)
target_link_libraries(quant_bench PRIVATE quant_bench_core)
if(HAS_CUDA_RUNTIME)
    set_target_properties(quant_bench PROPERTIES BUILD_RPATH "${CUDA_LIB_DIR}")
endif()

enable_testing()
add_executable(test_quant_bench tests/test_quant_bench.cpp)
target_link_libraries(test_quant_bench PRIVATE quant_bench_core)
if(HAS_CUDA_RUNTIME)
    set_target_properties(test_quant_bench PROPERTIES BUILD_RPATH "${CUDA_LIB_DIR}")
endif()
add_test(NAME quant_bench_unit_tests COMMAND test_quant_bench)
