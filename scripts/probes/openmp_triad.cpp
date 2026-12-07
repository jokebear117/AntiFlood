// Triad-only bandwidth probe following the Course410 Lab 10 experiment.
#include <charconv>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <string_view>
#include <vector>

#include <omp.h>

int main(int argc, char** argv) {
    std::int64_t elements = 20'000'000;
    int samples = 10;
    auto positive_integer = [](std::string_view value, auto& target) {
        const auto end = value.data() + value.size();
        const auto [next, error] = std::from_chars(value.data(), end, target);
        return error == std::errc{} && next == end && target > 0;
    };
    if (argc > 3 || (argc > 1 && !positive_integer(argv[1], elements)) ||
        (argc > 2 && !positive_integer(argv[2], samples)) ||
        static_cast<std::uint64_t>(elements) > std::numeric_limits<std::size_t>::max() / (3 * sizeof(double))) {
        std::cerr << "Usage: openmp-triad [elements-per-array] [timed-samples]\n";
        return 2;
    }

    const std::unique_ptr<double[]> array_a(new double[elements]);
    const std::unique_ptr<double[]> array_b(new double[elements]);
    const std::unique_ptr<double[]> array_c(new double[elements]);
    auto* a = array_a.get();
    auto* b = array_b.get();
    auto* c = array_c.get();
    int threads = 0;
    omp_set_dynamic(0);
    #pragma omp parallel
    {
        #pragma omp single nowait
        threads = omp_get_num_threads();
        #pragma omp for schedule(static)
        for (std::int64_t i = 0; i < elements; ++i) {
            a[i] = 0.0;
            b[i] = 1.0 + (i % 32) * 0.125;
            c[i] = 2.0 + (i % 16) * 0.125;
        }
    }

    auto triad = [&] {
        const double start = omp_get_wtime();
        #pragma omp parallel for schedule(static)
        for (std::int64_t i = 0; i < elements; ++i) {
            a[i] = b[i] + 3.0 * c[i];
        }
        return omp_get_wtime() - start;
    };
    const double warmup = triad();
    std::vector<double> seconds(samples);
    for (auto& time : seconds) {
        time = triad();
    }

    std::int64_t mismatches = 0;
    #pragma omp parallel for schedule(static) reduction(+:mismatches)
    for (std::int64_t i = 0; i < elements; ++i) {
        const double expected = 7.0 + ((i % 32) + 3 * (i % 16)) * 0.125;
        mismatches += a[i] != expected;
    }

    // The nominal traffic counts two double reads and one double write per element.
    std::cout << std::setprecision(17)
              << "{\"threads\":" << threads << ",\"elements\":" << elements
              << ",\"bytes_per_sample\":" << 3 * sizeof(double) * elements
              << ",\"warmup_seconds\":" << warmup << ",\"mismatches\":" << mismatches
              << ",\"sample_seconds\":[";
    for (int i = 0; i < samples; ++i) {
        if (i) std::cout << ',';
        std::cout << seconds[i];
    }
    std::cout << "]}\n";
    return mismatches != 0;
}
