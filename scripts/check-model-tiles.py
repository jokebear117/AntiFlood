"""Check that parallel Model requests return the same building tiles as serial reads."""
from concurrent.futures import ThreadPoolExecutor

from antiflood.sfincs_v2.twin import StaticLayers


def check():
    layers = StaticLayers()
    # Adjacent, populated tiles near Yongsin-dong in the frozen display archive.
    tiles = [(16, 55894, 25377), (16, 55895, 25377)]
    expected = {key: layers.building_tile(*key) for key in tiles}
    if not all(expected.values()) or len(set(expected.values())) != len(tiles):
        raise ValueError("Expected two distinct building tiles in the display archive")

    def read(key):
        if layers.building_tile(*key) != expected[key]:
            raise AssertionError(f"Unexpected building tile for {key}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, tiles * 50))


if __name__ == "__main__":
    check()
    print("Parallel building tile reads match the source tiles.")
