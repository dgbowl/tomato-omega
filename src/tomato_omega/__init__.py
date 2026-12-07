import logging
import time
from datetime import UTC, datetime
from functools import wraps
from threading import RLock

import pint
import serial
import xarray as xr
from tomato.driverinterface_3_0 import Attr, ModelComponent, ModelInterface, Settings

SERIAL_DELAY = 0.02
SERIAL_TIMEOUT = 2.0
logger = logging.getLogger(__name__)


def serial_delay(func):
    @wraps(func)
    def wrapper(self: "Component", **kwargs):
        if time.perf_counter() - self.last_action < SERIAL_DELAY:
            time.sleep(SERIAL_DELAY)
        ret = func(self, **kwargs)
        self.last_action = time.perf_counter()
        return ret

    return wrapper


class Settings(Settings):
    action_interval: float = 1.0
    idle_measurement_interval: int | None = 10


class DriverInterface(ModelInterface):
    def ComponentFactory(self, name, **kwargs):
        if kwargs.get("channel", None) is not None:
            raise ValueError("channel must be None")
        return Component(self, name, **kwargs)


class Component(ModelComponent):
    s: serial.Serial
    portlock: RLock
    last_action: float
    units: str
    pressure: pint.Quantity

    def __init__(self, driver: ModelInterface, name: str, address: str, **kwargs: dict):
        self.s = serial.Serial(
            port=address,
            baudrate=115200,
            bytesize=8,
            stopbits=1,
            write_timeout=None,
            timeout=SERIAL_TIMEOUT,
            exclusive=True,
        )

        self.last_action = time.perf_counter()
        self.portlock = RLock()
        snr = self._comm(b"SNR\r\n")
        _ser, _num, snum, _ = snr.split()
        enq = self._comm(b"ENQ\r\n")
        _usb, _fw, _minv, _to, _maxv, unit, ag, _ = enq.split()

        super().__init__(driver, name, **kwargs)
        self.constants["serial"] = snum
        self.constants["gauge"] = ag == "G"
        self.units = unit
        self.task_list.put("measure")

    def action_idle(self) -> None:
        ret = self._comm(b"P\r\n")
        val, unit, _ag, _ = ret.split()
        self.pressure = pint.Quantity(f"{val} {unit}")

    def attrs(self, **kwargs: dict) -> dict[str, Attr]:
        attrs_dict = {
            "pressure": Attr(type=pint.Quantity, units=self.units, status=True),
        }
        return attrs_dict

    def capabilities(self, **kwargs: dict) -> set:
        capabs = {"measure_pressure"}
        return capabs

    def do_measure(self, **kwargs: dict) -> None:
        coords = {"uts": (["uts"], [datetime.now(UTC).timestamp()])}
        ret = self._comm(b"P\r\n")
        val, unit, _ag, _ = ret.split()
        self.pressure = pint.Quantity(f"{val} {unit}")
        data_vars = {
            "pressure": (["uts"], [float(val)], {"units": unit}),
        }
        self.last_data = xr.Dataset(
            data_vars=data_vars,
            coords=coords,
        )

    def quit(self, **kwargs: dict) -> None:
        if self.s.is_open:
            logger.debug("%s: closing Socket", self.name)
            self.s.close()

    @serial_delay
    def _comm(self, command: bytes) -> str:
        with self.portlock:
            logger.debug("%s: sending %s", self.name, command.rstrip())
            self.s.write(command)
            time.sleep(SERIAL_DELAY)
            ret = self.s.read_until(expected=b">")
        data = ret.decode().strip()
        logger.debug("%s: read %s", self.name, data)
        return data
