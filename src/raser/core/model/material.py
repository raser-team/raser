#!/usr/bin/env python3
# -*- encoding: utf-8 -*-
'''
Description:  Define physical models for different materials   
@Date       : 2021/09/06 18:46:00
@Author     : Tao Yang
@version    : 1.0
'''

import os

try:
    import matplotlib.pyplot as plt
except ImportError:
    plt = None  # type: ignore[assignment]

from raser.supports.output import output

from .constants import ELECTRON_MASS_KG
from .impact_ionization import OKUTO
from .impact_ionization import THORNBER
from .impact_ionization import VAN_OVERSTRAETEN
from .impact_ionization import hatakeyama
from .mobility import MOBILITY

# Relative permittivity. Si: Sze and Ng, Physics of Semiconductor Devices,
# 3rd ed. (2007), appendix G; 4H-SiC: 9.76, along the c axis; diamond: 5.7.
RELATIVE_PERMITTIVITY = {"Si": 11.9, "SiC": 9.76, "Diamond": 5.7}

# The impact ionization models each material can select, each name the two
# Formula of its electrons and its holes.
AVALANCHE_MODELS = {
    "Si": {"vanOverstraeten": VAN_OVERSTRAETEN, "Okuto": OKUTO},
    "SiC": {
        "Hatakeyama": {"electron": hatakeyama("electron"), "hole": hatakeyama("hole")},
        "Thornber": THORNBER,
    },
    "Diamond": {},
}

class Material:

    def __init__(self,mat_name,mobility_model=None,avalanche_model=None):
        self.mat_name = mat_name
        self.mat_database()
        if mobility_model is not None:
            self.mobility_model = mobility_model
        if avalanche_model is not None:
            self.avalanche_model = avalanche_model
        mobility = MOBILITY.get((self.mat_name, self.mobility_model))
        if mobility is None:
            raise ValueError("Mobility model {} is not defined for {}".format(self.mobility_model, self.mat_name))
        self.mobility = mobility
        if self.avalanche_model is None:
            self.impact_ionization = None
        elif self.avalanche_model not in AVALANCHE_MODELS[self.mat_name]:
            raise ValueError("Avalanche model {} is not defined for {}".format(self.avalanche_model, self.mat_name))
        else:
            self.impact_ionization = AVALANCHE_MODELS[self.mat_name][self.avalanche_model]

    def mat_database(self):
        m_e = ELECTRON_MASS_KG
        if self.mat_name == "Si":
            self.permittivity=RELATIVE_PERMITTIVITY["Si"]
            self.hole_mass = 0.386*m_e
            self.electron_mass = 0.26*m_e
            self.avalanche_model = "vanOverstraeten"
            self.mobility_model = 'Selberherr'
        if self.mat_name == "SiC":
            # 4H-SiC, use the longitudinal effective mass
            self.permittivity=RELATIVE_PERMITTIVITY["SiC"]
            self.hole_mass = 1.0*m_e
            self.electron_mass = 0.29*m_e
            self.avalanche_model = 'Hatakeyama'
            self.mobility_model = 'Das'

        if self.mat_name == "Diamond":
            # no avalanche model: an undoped MIM device has no gain
            self.permittivity=RELATIVE_PERMITTIVITY["Diamond"]
            self.avalanche_model = None
            self.mobility_model = 'Pernegger'

    def cal_mobility(self, temperature, input_doping, charge, electric_field):
        """ Define Mobility Model """
        if electric_field < 0:
            raise ValueError("electric_field must be non-negative, got {}".format(electric_field))
        carrier = "hole" if charge > 0 else "electron"
        return self.mobility[carrier].value(T=temperature, N=input_doping, E=electric_field)
    
    def draw_velocity(self, temperature, Neff):
        if plt is None:
            raise RuntimeError("matplotlib is required for draw_velocity")

        x_field = []
        y_electron_mob = []
        y_hole_mob = []

        for i in range(1001):
            x_step = 1000
            x = i * x_step
            y_e = x*self.cal_mobility(temperature,Neff,-1,x)
            y_h = x*self.cal_mobility(temperature,Neff,+1,x)
            x_field.append(x)
            y_electron_mob.append(y_e)
            y_hole_mob.append(y_h)

        fig = plt.figure()
        ax = fig.add_subplot(111)
        ax.plot(x_field,y_electron_mob,label="electron")
        ax.plot(x_field,y_hole_mob,label="hole")
        ax.legend(loc='upper left')
        plt.xscale("log")
        plt.yscale("log")
        plt.xlabel("ElectricField  [V/cm]")
        plt.ylabel("Velocity [cm/s]")
        plt.title("Mobility Model")
        plt.grid(True,ls = '--',which="both")
        fig.show()
        output_directory = output(__file__, "model")
        path = os.path.join(output_directory, self.mat_name+"Mobility"+self.mobility_model+".png", )
        fig.savefig(path)

    def cal_coefficient(self, electric_field, charges, temperature):
        """ Define Avalanche Model """

        if self.impact_ionization is None:
            raise ValueError("Material {} has no avalanche model".format(self.mat_name))

        if electric_field < 0:
            raise ValueError("electric_field must be non-negative, got {}".format(electric_field))

        if charges < 0:
            return self.impact_ionization["electron"].value(E=electric_field, T=temperature)
        if charges > 0:
            return self.impact_ionization["hole"].value(E=electric_field, T=temperature)
        return 0.


def main():
    mob = Material("Si")
    mob.draw_velocity(300,5e12)
    mob = Material("SiC")
    mob.draw_velocity(300,5e13)

if __name__ == "__main__":
    main()
