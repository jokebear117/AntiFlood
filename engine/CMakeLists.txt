cmake_minimum_required(VERSION 3.20)
project(antiflood_engine LANGUAGES CXX)
find_package(OpenMP REQUIRED COMPONENTS CXX)
add_library(antiflood_engine SHARED wca2d.cpp)
target_compile_features(antiflood_engine PRIVATE cxx_std_17)
target_link_libraries(antiflood_engine PRIVATE OpenMP::OpenMP_CXX)

option(ANTIFLOOD_OPENMP_STUDY "Use OMP_SCHEDULE for the block outflow and flux loops" OFF)
option(ANTIFLOOD_OPENMP_PROFILE "Record per-thread work and barrier times for the OpenMP study" OFF)
if(ANTIFLOOD_OPENMP_PROFILE AND NOT ANTIFLOOD_OPENMP_STUDY)
    message(FATAL_ERROR "ANTIFLOOD_OPENMP_PROFILE requires ANTIFLOOD_OPENMP_STUDY")
endif()
if(ANTIFLOOD_OPENMP_STUDY)
    target_compile_definitions(antiflood_engine PRIVATE ANTIFLOOD_OPENMP_STUDY)
endif()
if(ANTIFLOOD_OPENMP_PROFILE)
    target_compile_definitions(antiflood_engine PRIVATE ANTIFLOOD_OPENMP_PROFILE)
endif()

set_target_properties(antiflood_engine PROPERTIES
    PREFIX ""
    WINDOWS_EXPORT_ALL_SYMBOLS ON
)
