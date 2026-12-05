"""Basic physical constants, CODATA 2018.

The 2019 SI defines the elementary charge, the Boltzmann constant, the Planck
constant and the speed of light exactly; the vacuum permittivity and the
electron mass are their CODATA 2018 values. Modules that work in eV or in cm
keep the same numbers in the unit their formula uses.
"""

ELEMENTARY_CHARGE_C = 1.602176634e-19  # C
BOLTZMANN_J_PER_K = 1.380649e-23  # J/K
BOLTZMANN_EV_PER_K = 8.617333262e-5  # eV/K
PLANCK_J_S = 6.62607015e-34  # J s
LIGHT_SPEED_M_S = 2.99792458e8  # m/s
ELECTRON_MASS_KG = 9.1093837015e-31  # kg
VACUUM_PERMITTIVITY_F_PER_M = 8.8541878128e-12  # F/m
VACUUM_PERMITTIVITY_F_PER_CM = 8.8541878128e-14  # F/cm
