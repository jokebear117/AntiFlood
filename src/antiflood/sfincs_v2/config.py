"""Fixed parameters of the AntiFlood 2.0 model, each with the reason it was chosen.

Every value here is a modelling assumption or a numerical setting, not a calibrated or measured value for Seoul.
"""

from dataclasses import dataclass
from pathlib import Path

ENGINE = {
    "name": "SFINCS",
    "tag": "v2.5.0_Hautacam_release",
    "commit": "9491715c5b384c77350bd5f262f1a9afb7f33040",
    "license": "GPL-3.0 (upstream source: https://github.com/Deltares/SFINCS)",
    "preprocessor": "hydromt_sfincs 2.0.0",
}

CRS_EPSG = 5181
CELL_M = 30.0
SUBGRID_PIXELS = 12  # 30 m / 12 = 2.5 m detail pixels
DETAIL_M = CELL_M / SUBGRID_PIXELS
SUBGRID_LEVELS = 40
DOMAIN_BUFFER_M = 2000.0
INTERVAL_S = 600.0
SPINUP_S = 24 * 3600.0

# Numerical settings written to sfincs.inp (names as parsed by sfincs_input.f90 of the pinned release).
SOLVER = {
    "alpha": (0.5, "CFL factor, upstream default"),
    "huthresh": (0.001, "wet/dry depth threshold for flux computation (m); numerical, not a flood criterion"),
    "advection": (1, "momentum advection on"),
    "advection_scheme": ("upw1", "first-order upwind advection"),
    "advlim": (1.0, "cap on the advection term, upstream default"),
    "friction2d": (1, "friction at every u/v point"),
    "viscosity": (1, "horizontal viscosity on"),
}

FLOOD_THRESHOLD_M = 0.05  # operational display criterion, unrelated to huthresh
BUILDING_WALL_M = 6.0  # virtual obstacle height above terrain; not a building height

# Surface table of §6.3: Manning n (s/m^(1/3)), infiltration cap (mm/h), micro-storage (mm).
SURFACE_CLASSES = {
    "impervious": (0.015, 0.0, 1.0),
    "roof": (None, 0.0, 0.0),
    "bare": (0.030, 3.0, 2.0),
    "cropland": (0.040, 5.0, 3.0),
    "grassland": (0.045, 5.0, 3.0),
    "forest": (0.080, 10.0, 4.0),
    "wetland": (0.060, 2.0, 3.0),
    "water": (0.030, 0.0, 0.0),
    "unknown": (0.040, 0.0, 1.0),
}
SURFACE_ORDER = tuple(SURFACE_CLASSES)
FALLBACK_MANNING = 0.04  # §4.1: no land cover → n = 0.04, no infiltration

# Urban drainage (§8.3).
DESIGN_RAIN_MM_H = 78.7
ZONE_H_THRESHOLD_M = 0.01
ZONE_DH_DESIGN_MIN_M = 0.1
INTAKE_SEARCH_M = 90.0
OUTFALL_SEARCH_M = 500.0

# River stage (§7.2).
STAGE_MAX_GAP_S = 20 * 60
VIRTUAL_BED_OFFSET_M = 1.0

DEFAULT_THREADS = 8


def repo_root():
    return Path(__file__).resolve().parents[3]


def static_root(dataset):
    return Path(dataset) / "processed" / "sfincs_v2"


def raw_root(dataset):
    return Path(dataset) / "raw" / "sfincs_v2"


@dataclass(frozen=True)
class Quality:
    """Flags written to manifests and frames. A flag names a gap or an assumption, never a measurement."""

    terrain: str  # "dtm_5m" | "reconstructed_5m_provisional" | "coarse_fallback"
    buildings: str  # "footprints" | "unavailable"
    landcover: str  # "landcover" | "worldcover_10m" | "fallback_uniform"
    river: str  # "observed_boundary_replay" | "river_disabled_scenario" | "scenario_stage"
    drainage: str  # "experimental_zone_drainage" | "point_pumps_only" | "unavailable"
    roads: str = "unavailable"  # "road_polygons" | "unavailable"
    river_geometry: str = "unavailable"  # "real_width_polygons" | "unavailable"
    model_status: str = "fallback"  # "fallback" | "provisional" | "complete"

    @property
    def precise_mode(self):
        return self.terrain == "dtm_5m" and self.buildings == "footprints" and self.landcover == "landcover"

    def as_dict(self):
        return {**self.__dict__, "precise_terrain_mode": self.precise_mode}
