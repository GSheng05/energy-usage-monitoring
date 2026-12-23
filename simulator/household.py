"""A household is made up of appliances and reads them all together."""

from appliances import AirConditioner, Fridge, Kettle, Lights, WashingMachine


class Household:
    def __init__(self, appliances):
        names = [appliance.name for appliance in appliances]
        if len(names) != len(set(names)):
            raise ValueError("Each appliance needs a different name")
        self._appliances = list(appliances)

    def read_all(self, now):
        """Take one reading from every appliance, whatever type it is."""
        return [appliance.read(now) for appliance in self._appliances]


def default_household(seed=0):
    return Household([
        Fridge(),
        AirConditioner(seed=seed),
        Lights(seed=seed),
        WashingMachine(seed=seed),
        Kettle(seed=seed),
    ])
