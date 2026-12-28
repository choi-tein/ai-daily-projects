cmake_minimum_required(VERSION 3.16)
project(media_digest_gpu LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# 경고 옵션을 켜서 초심자가 실수를 빠르게 찾을 수 있도록 합니다.
add_compile_options(-Wall -Wextra -Wpedantic)

find_package(ZLIB REQUIRED)

add_library(media_digest_core
    src/media_writers.cpp
    src/scene_detector.cpp
    src/mp4_parser.cpp
)
target_include_directories(media_digest_core PUBLIC src)
target_link_libraries(media_digest_core PUBLIC ZLIB::ZLIB)

add_executable(media_digest src/main.cpp)
target_link_libraries(media_digest PRIVATE media_digest_core)

enable_testing()
add_executable(test_media_digest tests/test_media_digest.cpp)
target_link_libraries(test_media_digest PRIVATE media_digest_core)
add_test(NAME media_digest_unit_tests COMMAND test_media_digest)
