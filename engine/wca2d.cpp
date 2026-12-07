#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <omp.h>

namespace {
// Adapt the CADDIES cell/edge calls to a four-neighbour square raster.
// Ghost elevations are only available at exterior boundaries with real DEM coverage.
struct Cell {
    int id;
    const int32_t* adjacent;
    const double* exterior;
    const double* elevation;
    double length;
};

using CA_GRID = Cell;
using CA_REAL = double;
using CA_STATE = unsigned;
using CA_CELLBUFF_REAL_I = const double*;
using CA_CELLBUFF_STATE_I = unsigned;
using CA_EDGEBUFF_REAL_IO = double*;
using CA_GLOB_REAL_I = double;
using CA_ALARMS_O = int;
constexpr int caNeighbours = 4;

#define CA_FUNCTION static void
#define CA_GRID_INIT(grid)
#define CA_ARRAY_CREATE(grid, type, name, size) std::array<type, size> name

unsigned caReadCellBuffState(Cell, unsigned valid, int) { return valid; }
unsigned caReadBitsState(unsigned mask, int, int) { return mask & 1U; }
double caReadCellBuffReal(Cell cell, const double* values, int k) {
    if (k == 0) return values[cell.id];
    const int neighbour = cell.adjacent[k - 1];
    if (neighbour >= 0) return values[neighbour];
    const double edge_height = cell.exterior[k - 1];
    if (std::isfinite(edge_height)) return values == cell.elevation ? edge_height : 0.0;
    return values[cell.id];
}
void caReadCellBuffRealCellArray(Cell cell, const double* values, std::array<double, 5>& result) {
    for (int k = 0; k <= caNeighbours; ++k) {
        result[k] = caReadCellBuffReal(cell, values, k);
    }
}
double caMinReal(double a, double b) { return std::min(a, b); }
double caSqrtReal(double a) { return std::sqrt(a); }
double caLength(Cell cell, int, int) { return cell.length; }
double caArea(Cell cell, int) { return cell.length * cell.length; }
int caUpdateEdges(Cell) { return 4; } // Each donor owns its four outgoing slots.
void caWriteEdgeBuffReal(Cell, double* edges, int k, double flux) { edges[k - 1] = flux; }
int caBoxStatus(Cell) { return 0; } // The adapter supplies valid neighbouring cells and exterior elevations.
void caActivateAlarm(Cell, int, int) {}

#include "vendor/wca2d/outflowWCA2Dv1.ca"

// ignore_wd of the unchanged WCA2Dv1 call: a cell below it returns before writing any flux.
constexpr double IGNORE_WD = 0.001;
constexpr double TOL_DELWL = 0.0001;

inline void source_cell(double* depth, const double* rain, const double* drain, int id, double dt,
                        double& rainfall_depth, double& drained_depth) {
    if (rain[id] == 0.0 && depth[id] == 0.0) return;
    const double added = rain[id] * dt;
    const double available = depth[id] + added;
    const double removed = std::min(available, drain[id] * dt);
    depth[id] = available - removed;
    rainfall_depth += added;
    drained_depth += removed;
}

inline void outflow_cell(const double* elevation, const double* exterior, const double* depth,
                         const int32_t* neighbours, int id, double length, double dt, double manning,
                         double* outflow) {
    double* flux = outflow + id * 4;
    std::fill_n(flux, 4, 0.0);
    outflowWCA2Dv1(
        Cell{id, neighbours + id * 4, exterior + id * 4, elevation, length},
        flux, elevation, depth, 1U, 0, IGNORE_WD, TOL_DELWL, dt, 1.0 / manning
    );
}
}

// Reference: every valid cell runs source/drain, outflow and the flux update in every step.
extern "C" int wca_reference_step(
    const double* elevation, const double* exterior, double* depth, const double* rain, const double* drain,
    const int32_t* neighbours, const int32_t* valid, int valid_count,
    double length, double dt, double manning, int threads, double* outflow, double* budget, double* maximum
) {
    double rainfall_depth = 0.0;
    double drained_depth = 0.0;
    double boundary_outflow = 0.0;
    double deepest = 0.0;
    int team_size = 0;
    if (valid_count > 0) {
        #pragma omp parallel num_threads(threads) reduction(+:rainfall_depth, drained_depth, boundary_outflow)
        {
            #pragma omp single
            team_size = omp_get_num_threads();

            #pragma omp for schedule(static)
            for (int index = 0; index < valid_count; ++index) {
                source_cell(depth, rain, drain, valid[index], dt, rainfall_depth, drained_depth);
            }

            #pragma omp for schedule(static)
            for (int index = 0; index < valid_count; ++index) {
                outflow_cell(elevation, exterior, depth, neighbours, valid[index], length, dt, manning, outflow);
            }

            // The same donor volume is subtracted from the donor and added to the receiver.
            // Reading only fluxes (never another cell's depth) makes this update race-free.
            #pragma omp for schedule(static)
            for (int index = 0; index < valid_count; ++index) {
                const int id = valid[index];
                const double* outgoing = outflow + id * 4;
                double net = 0.0;
                for (int k = 0; k < 4; ++k) {
                    const double flux = outgoing[k];
                    net -= flux;
                    const int neighbour = neighbours[id * 4 + k];
                    if (neighbour < 0) {
                        boundary_outflow += flux;
                    } else {
                        net += outflow[neighbour * 4 + (k + 2) % 4];
                    }
                }
                depth[id] += net / (length * length);
            }

            #pragma omp for schedule(static) reduction(max:deepest)
            for (int index = 0; index < valid_count; ++index) {
                const int id = valid[index];
                if (depth[id] > maximum[id]) maximum[id] = depth[id];
                if (depth[id] > deepest) deepest = depth[id];
            }
        }
    }
    budget[0] = rainfall_depth * length * length;
    budget[1] = drained_depth * length * length;
    budget[2] = boundary_outflow;
    budget[3] = valid_count;
    budget[4] = deepest;
    budget[5] = budget[6] = 0.0;
    return team_size;
}

namespace {
#ifdef ANTIFLOOD_OPENMP_PROFILE
thread_local double* profile_totals = nullptr;
constexpr int PROFILE_COLUMNS = 8;
#endif

// A block whose cells are all below IGNORE_WD after source/drain emits no flux.
// The skipping specialization does not compute its outflow and reads it as zero.
// Only active blocks and their four edge neighbours can change by flow in this step, and flow
// reaches a receiver block only through its cells that touch another block (boundary_cells).
// block_active: scratch flag per block. block_state: 0 skipped, 1 receiver, 2 active.
template <bool SkipZeroFlowBlocks>
int block_step(
    const double* elevation, const double* exterior, double* depth, const double* rain, const double* drain,
    const int32_t* neighbours, const int32_t* block_cells, const int32_t* block_start,
    const int32_t* boundary_cells, const int32_t* boundary_start,
    const int32_t* block_neighbours, const int32_t* cell_block, int block_count,
    double length, double dt, double manning, int threads, double* outflow, double* budget,
    uint8_t* block_active, uint8_t* block_state, double* maximum
) {
    double rainfall_depth = 0.0;
    double drained_depth = 0.0;
    double boundary_outflow = 0.0;
    double deepest = 0.0;
    long long kernel_cells = 0;
    long long flux_cells = 0;
    int active_blocks = 0;
    int receiver_blocks = 0;
    int team_size = 0;
    const double area = length * length;
#ifdef ANTIFLOOD_OPENMP_PROFILE
    double* const totals = profile_totals;
#endif
    if (block_count > 0) {
        #pragma omp parallel num_threads(threads) \
            reduction(+:rainfall_depth, drained_depth, boundary_outflow, kernel_cells, flux_cells, \
                      active_blocks, receiver_blocks) \
            reduction(max:deepest)
        {
            #pragma omp single
            team_size = omp_get_num_threads();

            // Source/drain for every valid cell; the block is classified in the same pass.
            // A cell below IGNORE_WD emits nothing, so flow can only raise its depth further:
            // its maximum is recorded here and again after any inflow.
            #pragma omp for schedule(static)
            for (int block = 0; block < block_count; ++block) {
                bool wet = false;
                for (int index = block_start[block]; index < block_start[block + 1]; ++index) {
                    const int id = block_cells[index];
                    source_cell(depth, rain, drain, id, dt, rainfall_depth, drained_depth);
                    if constexpr (SkipZeroFlowBlocks) {
                        const double h = depth[id];
                        if (h >= IGNORE_WD) {
                            wet = true;
                        } else {
                            if (h > maximum[id]) maximum[id] = h;
                            if (h > deepest) deepest = h;
                        }
                    }
                }
                if constexpr (SkipZeroFlowBlocks) {
                    block_active[block] = wet;
                    active_blocks += wet;
                }
            }

            // Outflow reads neighbouring depths, so it starts only after every source update.
#ifdef ANTIFLOOD_OPENMP_PROFILE
            int outflow_assigned_blocks = 0;
            int outflow_executed_blocks = 0;
            int wet_kernel_cells = 0;
            int flux_assigned_blocks = 0;
            #pragma omp for schedule(runtime) nowait
#elif defined(ANTIFLOOD_OPENMP_STUDY)
            #pragma omp for schedule(runtime)
#else
            #pragma omp for schedule(dynamic, 4)
#endif
            for (int block = 0; block < block_count; ++block) {
#ifdef ANTIFLOOD_OPENMP_PROFILE
                ++outflow_assigned_blocks;
#endif
                if constexpr (SkipZeroFlowBlocks) {
                    if (!block_active[block]) {
                        uint8_t state = 0;
                        for (int k = 0; !state && k < 4; ++k) {
                            const int other = block_neighbours[block * 4 + k];
                            if (other >= 0 && block_active[other]) state = 1;
                        }
                        block_state[block] = state;
                        receiver_blocks += state;
                        continue;
                    }
                    block_state[block] = 2;
                }
#ifdef ANTIFLOOD_OPENMP_PROFILE
                ++outflow_executed_blocks;
#endif
                for (int index = block_start[block]; index < block_start[block + 1]; ++index) {
                    const int id = block_cells[index];
#ifdef ANTIFLOOD_OPENMP_PROFILE
                    wet_kernel_cells += depth[id] >= IGNORE_WD;
#endif
                    outflow_cell(elevation, exterior, depth, neighbours, id, length, dt, manning, outflow);
                }
                kernel_cells += block_start[block + 1] - block_start[block];
            }

#ifdef ANTIFLOOD_OPENMP_PROFILE
            const double outflow_arrival = omp_get_wtime();
            #pragma omp barrier
            const double outflow_wait = omp_get_wtime() - outflow_arrival;

            #pragma omp for schedule(runtime) nowait
#elif defined(ANTIFLOOD_OPENMP_STUDY)
            #pragma omp for schedule(runtime)
#else
            #pragma omp for schedule(dynamic, 4)
#endif
            for (int block = 0; block < block_count; ++block) {
#ifdef ANTIFLOOD_OPENMP_PROFILE
                ++flux_assigned_blocks;
#endif
                const uint8_t state = SkipZeroFlowBlocks ? block_state[block] : 2;
                if (state == 2) {
                    for (int index = block_start[block]; index < block_start[block + 1]; ++index) {
                        const int id = block_cells[index];
                        const double* outgoing = outflow + id * 4;
                        double net = 0.0;
                        for (int k = 0; k < 4; ++k) {
                            const double flux = outgoing[k];
                            net -= flux;
                            const int neighbour = neighbours[id * 4 + k];
                            if (neighbour < 0) {
                                boundary_outflow += flux;
                            } else if (!SkipZeroFlowBlocks || block_active[cell_block[neighbour]]) {
                                net += outflow[neighbour * 4 + (k + 2) % 4];
                            }
                        }
                        depth[id] += net / area;
                        if (depth[id] > maximum[id]) maximum[id] = depth[id];
                        if (depth[id] > deepest) deepest = depth[id];
                    }
                    flux_cells += block_start[block + 1] - block_start[block];
                } else if (SkipZeroFlowBlocks && state == 1) {
                    // A receiver emits nothing; only inflow from active neighbouring blocks is added.
                    for (int index = boundary_start[block]; index < boundary_start[block + 1]; ++index) {
                        const int id = boundary_cells[index];
                        double net = 0.0;
                        for (int k = 0; k < 4; ++k) {
                            const int neighbour = neighbours[id * 4 + k];
                            if (neighbour >= 0 && block_active[cell_block[neighbour]]) {
                                net += outflow[neighbour * 4 + (k + 2) % 4];
                            }
                        }
                        depth[id] += net / area;
                        if (depth[id] > maximum[id]) maximum[id] = depth[id];
                        if (depth[id] > deepest) deepest = depth[id];
                    }
                    flux_cells += boundary_start[block + 1] - boundary_start[block];
                }
            }
#ifdef ANTIFLOOD_OPENMP_PROFILE
            const double flux_arrival = omp_get_wtime();
            #pragma omp barrier
            const double flux_wait = omp_get_wtime() - flux_arrival;

            if (totals) {
                double* const row = totals + omp_get_thread_num() * PROFILE_COLUMNS;
                row[0] += outflow_assigned_blocks;
                row[1] += outflow_executed_blocks;
                row[2] += static_cast<double>(kernel_cells);
                row[3] += wet_kernel_cells;
                row[4] += flux_assigned_blocks;
                row[5] += static_cast<double>(flux_cells);
                row[6] += outflow_wait;
                row[7] += flux_wait;
            }
#endif
        }
    }
    budget[0] = rainfall_depth * area;
    budget[1] = drained_depth * area;
    budget[2] = boundary_outflow;
    budget[3] = static_cast<double>(kernel_cells);
    budget[4] = deepest;
    budget[5] = SkipZeroFlowBlocks ? active_blocks : block_count;
    budget[6] = receiver_blocks;
    budget[7] = static_cast<double>(flux_cells);
    return team_size;
}
}

#ifdef ANTIFLOOD_OPENMP_STUDY
extern "C" int wca_openmp_get_schedule(int* chunk_size) {
    omp_sched_t kind;
    omp_get_schedule(&kind, chunk_size);
    return static_cast<int>(kind);
}
#endif

#ifdef ANTIFLOOD_OPENMP_PROFILE
// Pass caller-owned storage for threads x PROFILE_COLUMNS doubles, or nullptr to detach it.
extern "C" void wca_openmp_set_profile(double* totals) {
    profile_totals = totals;
}
#endif

// Fair Reference executes all blocks with the same three passes and scheduling policy.
extern "C" int wca_fair_step(
    const double* elevation, const double* exterior, double* depth, const double* rain, const double* drain,
    const int32_t* neighbours, const int32_t* block_cells, const int32_t* block_start, int block_count,
    double length, double dt, double manning, int threads, double* outflow, double* budget, double* maximum
) {
    return block_step<false>(elevation, exterior, depth, rain, drain, neighbours, block_cells, block_start,
                            nullptr, nullptr, nullptr, nullptr, block_count, length, dt, manning,
                            threads, outflow, budget, nullptr, nullptr, maximum);
}

extern "C" int wca_block_step(
    const double* elevation, const double* exterior, double* depth, const double* rain, const double* drain,
    const int32_t* neighbours, const int32_t* block_cells, const int32_t* block_start,
    const int32_t* boundary_cells, const int32_t* boundary_start,
    const int32_t* block_neighbours, const int32_t* cell_block, int block_count,
    double length, double dt, double manning, int threads, double* outflow, double* budget,
    uint8_t* block_active, uint8_t* block_state, double* maximum
) {
    return block_step<true>(elevation, exterior, depth, rain, drain, neighbours, block_cells, block_start,
                           boundary_cells, boundary_start, block_neighbours, cell_block, block_count,
                           length, dt, manning, threads, outflow, budget, block_active, block_state, maximum);
}
