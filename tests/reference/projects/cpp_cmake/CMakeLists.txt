cmake_minimum_required(VERSION 3.20)
project(shapes LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)

add_library(shapes src/shape.cpp)
target_include_directories(shapes PUBLIC include)

add_executable(app src/main.cpp)
target_link_libraries(app PRIVATE shapes)
