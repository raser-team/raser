"""Carrier mobility in cm^2/(V s), of the temperature T in K, the signed net
doping N in cm^-3 (donors positive) and the field E in V/cm."""

from .formula import Formula

# Selberherr 1990
_SELBERHERR_HOLE = {
    "mu_LIF_p": "mu_LI_p / (1.0 + mu_LI_p * E / v_sat_p)",
    "mu_LI_p": "mu_min_p + (mu_L_p - mu_min_p) / (1.0 + pow(abs(N) / C_ref_p, alpha_p))",
    "v_sat_p": "9.05e6 * pow(tanh(312.0 / T), 0.5)",
    "mu_L_p": "460.0 * pow(t, -2.18)",
    "mu_min_p": "45.0 * pow(t, -0.45)",
    "alpha_p": "0.72 * pow(t, 0.065)",
    "C_ref_p": "2.23e17 * pow(t, 3.2)",
}
_SELBERHERR_ELECTRON = {
    "mu_LIF_n": "2 * mu_LI_n / (1.0 + pow(1.0 + pow(2 * mu_LI_n * E / vsatn, beta_n), 1.0 / beta_n))",
    "mu_LI_n": "mu_min_n + (mu_L_n - mu_min_n) / (1.0 + pow(abs(N) / C_ref_n, alpha_n))",
    "vsatn": "1.45e7 * pow(tanh(155.0 / T), 0.5)",
    "mu_L_n": "1430.0 * pow(t, -2.0)",
    "mu_min_n": "80.0 * pow(t, -0.45)",
    "beta_n": 2,
    "alpha_n": "0.72 * pow(t, 0.065)",
    "C_ref_n": "1.12e17 * pow(t, 3.2)",
}

# Reggiani, Valdinoci, Colalongo and Rudan, VLSI Design 10 (2000) 467 and IEDM
# 1999: the second-stage drop at ultra-high doping has the exponent -2 in
# u = N_D / C_s_d + N_A / C_s_a, so both terms tend to mu_L as u goes to 0 and
# mu_LI is continuous at N = 0. Written as the equivalent - mu_1 * u^2 /
# (1 + u^2) it avoids the 0^-2 singularity of u = 0.
_REGGIANI_HOLE = {
    "mu_LIF_p": "mu_LI_p / pow(1.0 + pow(mu_LI_p * E / v_sat_p, beta_p_1 + beta_p_2), 1.0 / beta_p_1)",
    "mu_LI_p": (
        "mu_0_p + (mu_L_p - mu_0_p) / (1.0 + pow(N_D / C_r_p_d, alpha_p_d) + pow(N_A / C_r_p_a, alpha_p_a))"
        " - mu_1_p * pow(u_s_p, 2) / (1.0 + pow(u_s_p, 2))"
    ),
    "u_s_p": "N_D / C_s_p_d + N_A / C_s_p_a",
    "v_sat_p": "9.1e6 * pow(t, -0.4)",
    "beta_p_1": (
        "2 * pow(t, -0.2) + 0.6 * pow(N_A, 2) / (pow(N_A, 2) + pow(8e17, 2))"
        " + 0.6 * pow(N_D, 2) / (pow(N_D, 2) + pow(1e19, 2))"
    ),
    "beta_p_2": (
        "0.15 * pow(t, 1) + 0.8 * pow(N_A, 2) / (pow(N_A, 2) + pow(8e17, 2))"
        " + 0.8 * pow(N_D, 2) / (pow(N_D, 2) + pow(1e19, 2))"
    ),
    "mu_0_p": "ifelse(N >= 0, mu_0_p_d, mu_0_p_a)",
    "mu_1_p": "ifelse(N >= 0, mu_1_p_d, mu_1_p_a)",
    "mu_L_p": "470.50 * pow(t, -2.16)",
    "mu_0_p_d": "90.0 * pow(t, -1.3)",
    "mu_0_p_a": "44.0 * pow(t, -0.8)",
    "mu_1_p_d": "28.2 * pow(t, -2.0)",
    "mu_1_p_a": "28.2 * pow(t, -0.2)",
    "alpha_p_d": 0.77,
    "alpha_p_a": 0.719,
    "C_r_p_d": "1.30e18 * pow(t, 2.2)",
    "C_r_p_a": "2.45e17 * pow(t, 3.1)",
    "C_s_p_d": "1.10e18 * pow(t, 6.2)",
    "C_s_p_a": 6.10e20,
    "N_D": "ifelse(N >= 0, N, 0)",
    "N_A": "ifelse(N < 0, -N, 0)",
}
_REGGIANI_ELECTRON = {
    "mu_LIF_n": "mu_LI_n / pow(1.0 + pow(mu_LI_n * E / v_sat_n, beta_n), 1.0 / beta_n)",
    "mu_LI_n": (
        "mu_0_n + (mu_L_n - mu_0_n) / (1.0 + pow(N_D / C_r_n_d, alpha_n_d) + pow(N_A / C_r_n_a, alpha_n_a))"
        " - mu_1_n * pow(u_s_n, 2) / (1.0 + pow(u_s_n, 2))"
    ),
    "u_s_n": "N_D / C_s_n_d + N_A / C_s_n_a",
    "v_sat_n": "2.4e7 / (1 + 0.8 * exp(t / 2))",
    "beta_n": (
        "2.1 * pow(t, -0.2) + 2 * pow(N_A, 2) / (pow(N_A, 2) + pow(1e19, 2))"
        " + 3 * pow(N_D, 2) / (pow(N_D, 2) + pow(1e19, 2))"
    ),
    "mu_0_n": "ifelse(N >= 0, mu_0_n_d, mu_0_n_a)",
    "mu_1_n": "ifelse(N >= 0, mu_1_n_d, mu_1_n_a)",
    "mu_L_n": "1441.0 * pow(t, -2.45 + 0.07 * t)",
    "mu_0_n_d": "62.2 * pow(t, -1.3)",
    "mu_0_n_a": "132.0 * pow(t, -1.3)",
    "mu_1_n_d": "48.6 * pow(t, -0.7)",
    "mu_1_n_a": "73.5 * pow(t, -1.25)",
    "alpha_n_d": 0.68,
    "alpha_n_a": 0.72,
    "C_r_n_d": "8.30e16 * pow(t, 3.65)",
    "C_r_n_a": "1.22e17 * pow(t, 2.65)",
    "C_s_n_d": 4e20,
    "C_s_n_a": 7e20,
    "N_D": "ifelse(N >= 0, N, 0)",
    "N_A": "ifelse(N < 0, -N, 0)",
}

# Das and Duttagupta 2015; the doping parameters are those of Schaffer et al.
# 1994 for 4H-SiC perpendicular to the c axis, as tabulated by Burin et al.,
# arXiv:2410.06798.
_DAS_HOLE = {
    "mu_LIF_p": "mu_LI_p / pow(1.0 + pow(mu_LI_p * E / v_sat_p, beta_p), 1.0 / beta_p)",
    "mu_LI_p": "mu_min_p + mu_L_p / (1.0 + pow(abs(N) / C_ref_p, alpha_p))",
    "beta_p": "1.213 * pow(t, 0.17)",
    "v_sat_p": "2e7 * pow(t, 0.52)",
    "mu_L_p": "124 * pow(t, -2)",
    "mu_min_p": 15.9,
    "alpha_p": 0.34,
    "C_ref_p": 1.76e19,
}
_DAS_ELECTRON = {
    "mu_LIF_n": "mu_LI_n / pow(1.0 + pow(mu_LI_n * E / v_sat_n, beta_n), 1.0 / beta_n)",
    "mu_LI_n": "mu_min_n + mu_L_n / (1 + pow(abs(N) / C_ref_n, alpha_n))",
    "beta_n": "1 * pow(t, 0.66)",
    "v_sat_n": "2e7 * pow(t, 0.87)",
    "mu_L_n": "947 * pow(t, -2)",
    "mu_min_n": 0,
    "alpha_n": 0.61,
    "C_ref_n": 1.94e17,
}

# Pernegger et al., J. Appl. Phys. 97 (2005) 073704, doi:10.1063/1.1863417,
# Eq. (7): a 470 um single-crystal CVD diamond at room temperature, Am-241
# alpha, 0.2-1.5 V/um.
_PERNEGGER = {
    "hole": {"mu_0": 2064.0, "v_sat": 1.41e7},
    "electron": {"mu_0": 1714.0, "v_sat": 0.96e7},
}

# (material, model) -> the Formula of each carrier.
MOBILITY = {
    ("Si", "Selberherr"): {
        "electron": Formula("mu_LIF_n", ["T", "N", "E"], **_SELBERHERR_ELECTRON, t="T/300"),
        "hole": Formula("mu_LIF_p", ["T", "N", "E"], **_SELBERHERR_HOLE, t="T/300"),
    },
    ("Si", "Reggiani"): {
        "electron": Formula("mu_LIF_n", ["T", "N", "E"], **_REGGIANI_ELECTRON, t="T/300"),
        "hole": Formula("mu_LIF_p", ["T", "N", "E"], **_REGGIANI_HOLE, t="T/300"),
    },
    ("SiC", "Das"): {
        "electron": Formula("mu_LIF_n", ["T", "N", "E"], **_DAS_ELECTRON, t="T/300"),
        "hole": Formula("mu_LIF_p", ["T", "N", "E"], **_DAS_HOLE, t="T/300"),
    },
    ("Diamond", "Pernegger"): {
        "electron": Formula("mu_0 / (1.0 + mu_0 * E / v_sat)", ["T", "N", "E"], **_PERNEGGER["electron"]),
        "hole": Formula("mu_0 / (1.0 + mu_0 * E / v_sat)", ["T", "N", "E"], **_PERNEGGER["hole"]),
    },
}
