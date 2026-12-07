"""Read-only estimate of row-strip MPI partitioning on saved Seoul frames (proxy, not a measurement of MPI)."""
import glob, json, sys
import numpy as np

run = sys.argv[1]
valid = np.load(f"{run}/valid.npy")
block_map = np.load(f"{run}/block_map.npy")
H, W = valid.shape
B = 16
block_rows = -(-H // B)
row_valid = valid.sum(axis=1)
brow_valid = np.add.reduceat(row_valid, np.arange(0, H, B))

frames = sorted(f for f in glob.glob(f"{run}/[0-9]*.npz"))
first = np.load(frames[0]); key = [k for k in first.files][0]
print("npz keys", first.files, "frames", len(frames))

def strips(P):
    target = brow_valid.sum() / P
    cuts, acc = [0], 0
    for i, v in enumerate(brow_valid):
        acc += v
        if len(cuts) < P and acc >= target * len(cuts) and i + 1 < block_rows:
            cuts.append(i + 1)
    cuts.append(block_rows)
    return cuts

# Active-block proxy: a block is active when any of its cells holds >= 1 mm at the saved interval end.
steps_prev, records = 0, []
cell_brow = (np.arange(H) // B)
for f in frames:
    meta = json.load(open(f[:-4] + ".json"))
    steps = meta.get("step_count", 0)
    d = np.load(f)[key]
    wet = (d >= 0.001) & valid
    blk = block_map[wet]
    active = np.zeros(block_map.max() + 1, bool); active[blk] = True
    records.append((steps - steps_prev, active)); steps_prev = steps

ids = np.unique(block_map[block_map >= 0])
first_cell_row = np.full(block_map.max() + 1, -1)
rr, cc = np.nonzero(block_map >= 0)
first_cell_row[block_map[rr, cc]] = rr // B
cells_per_block = np.bincount(block_map[block_map >= 0])

print(f"grid {H}x{W}, valid {valid.sum()}, blocks {ids.size}, block rows {block_rows}")
for P in (1, 2, 4, 8, 16):
    c = strips(P)
    owner = np.searchsorted(c, first_cell_row, side="right") - 1
    rank_valid = np.array([brow_valid[c[r]:c[r + 1]].sum() for r in range(P)])
    halo = [int(row_valid[c[r] * B]) + int(row_valid[c[r] * B - 1]) for r in range(1, P)] if P > 1 else []
    num_full = den_full = 0.0
    num_opt = den_opt = 0.0
    for steps, active in records:
        if steps <= 0: continue
        kernel = np.bincount(owner[active], weights=cells_per_block[active], minlength=P)
        work = rank_valid + 2 * kernel  # source pass on all valid cells + outflow and flux on active cells
        num_opt += steps * work.max(); den_opt += steps * work.mean()
        num_full += steps * rank_valid.max(); den_full += steps * rank_valid.mean()
    print(f"P={P:2d} rows/strip(block rows)={np.diff(c).tolist()}")
    print(f"     valid max/mean={rank_valid.max()/rank_valid.mean():.3f}  halo cells per boundary (both sides)={halo}"
          f"  per-step halo bytes per boundary (depth+outflow, 8B each, both directions)={[h*16 for h in halo]}")
    print(f"     step-weighted imbalance max/mean: fair={num_full/den_full:.3f}  optimized-proxy={num_opt/den_opt:.3f}")
