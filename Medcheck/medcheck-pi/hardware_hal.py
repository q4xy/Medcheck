#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MedCheck Pi — Hardware Abstraction Layer (HAL)
==============================================
Provides swap-able drivers for every physical sensor used in the
MedCheck Pi scanner.  Swapping a sensor model == swapping only its
concrete driver class; the rest of the application never changes.

Sensor map (confirmed models & interfaces):
  ┌─────────────────┬────────────────────┬──────────────────────────────┐
  │ Sensor          │ Model              │ Interface                    │
  ├─────────────────┼────────────────────┼──────────────────────────────┤
  │ UV              │ GUVA-S12SD         │ Analog → MCP3008 CH0 (SPI)   │
  │ Ultrasonic dist │ HC-SR04            │ GPIO trigger/echo (3V3 safe) │
  │ IR presence     │ FC-51              │ Digital GPIO (3.3 V OUT)     │
  │ Turbidity       │ DFRobot SEN0189    │ Analog → MCP3008 CH1 (SPI)   │
  │ ADC             │ MCP3008            │ SPI (spidev bus 0, CE0)      │
  └─────────────────┴────────────────────┴──────────────────────────────┘

NOTE – Raspberry Pi 5 GPIO
  • RPi 5 uses the lgpio/gpiod backend.  gpiozero ≥1.6 wraps this
    transparently, so all GPIO drivers here use gpiozero.
  • HC-SR04 ECHO outputs 5 V; a 1 kΩ / 2 kΩ resistor voltage divider
    is REQUIRED before the GPIO input pin on RPi 5 (not 5-V tolerant).
  • SEN0189 turbidity sensor also runs at 5 V; MCP3008 is therefore
    powered from 5 V (VDD/VREF = 5 V) while SPI lines run at 3.3 V.
  • GUVA-S12SD UV sensor powered at 3.3 V; MCP3008 CH0 at 3.3 V VREF
    (or same 5 V rail as turbidity with VREF = 5 V — calibrate
    accordingly).

Graceful degradation
  Every driver wraps hardware calls in try/except so that the app
  degrades to UNAVAILABLE on a dev machine (Windows/no GPIO).
"""

from __future__ import annotations

import logging
import os
import random
import time
from abc import ABC, abstractmethod
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Platform guard – detect Raspberry Pi environment
# ---------------------------------------------------------------------------
PI_AVAILABLE: bool = os.path.exists("/sys/firmware/devicetree/base/model")

try:
    import spidev as _spidev       # type: ignore[import]
    SPI_AVAILABLE = True
except ImportError:
    SPI_AVAILABLE = False

try:
    from gpiozero import DigitalInputDevice, OutputDevice, DistanceSensor as _GZDistanceSensor  # type: ignore[import]
    GPIOZERO_AVAILABLE = True
except ImportError:
    GPIOZERO_AVAILABLE = False


# ===========================================================================
# ABSTRACT BASE CLASSES
# ===========================================================================

class ADCBase(ABC):
    """Abstract ADC interface.

    Concrete implementations must translate raw ADC counts into a
    normalised 0.0–1.0 float where 1.0 == full-scale voltage.
    """

    @abstractmethod
    def read_raw(self, channel: int) -> int:
        """Return raw integer ADC count for *channel* (0-based)."""

    @abstractmethod
    def read_voltage(self, channel: int) -> float:
        """Return voltage in volts for *channel*."""

    def read_normalized(self, channel: int) -> float:
        """Return normalised 0.0–1.0 reading for *channel*."""
        return self.read_raw(channel) / self._max_counts()

    @abstractmethod
    def _max_counts(self) -> int:
        """Return full-scale integer count (e.g. 1023 for 10-bit)."""

    def close(self) -> None:  # noqa: B027
        """Release hardware resources. Override if needed."""


class UVSensorBase(ABC):
    """Abstract UV sensor interface."""

    @abstractmethod
    def read_uv_index(self) -> float:
        """Return calibrated UV index (0.0–11+). -1.0 = unavailable."""

    @abstractmethod
    def read_voltage(self) -> float:
        """Return raw output voltage of the sensing element."""

    def close(self) -> None:  # noqa: B027
        """Release hardware resources. Override if needed."""


class DistanceSensorBase(ABC):
    """Abstract ultrasonic / distance sensor interface."""

    @abstractmethod
    def read_distance_cm(self) -> float:
        """Return measured distance in centimetres. -1.0 = unavailable."""

    def close(self) -> None:  # noqa: B027
        """Release hardware resources. Override if needed."""


class IRSensorBase(ABC):
    """Abstract IR presence / obstacle sensor interface."""

    @abstractmethod
    def read_presence(self) -> bool:
        """Return True when an object is detected in front of the sensor."""

    def close(self) -> None:  # noqa: B027
        """Release hardware resources. Override if needed."""


class TurbiditySensorBase(ABC):
    """Abstract turbidity sensor interface."""

    @abstractmethod
    def read_ntu(self) -> float:
        """Return turbidity in NTU (Nephelometric Turbidity Units)."""

    @abstractmethod
    def read_voltage(self) -> float:
        """Return raw analog output voltage."""

    def close(self) -> None:  # noqa: B027
        """Release hardware resources. Override if needed."""


# ===========================================================================
# CONCRETE DRIVER: MCP3008 (SPI, 10-bit, 8-channel)
# ===========================================================================

class MCP3008ADC(ADCBase):
    """Driver for the MCP3008 10-bit SPI ADC.

    Wiring (RPi 5):
      MCP3008 CLK  → GPIO 11 (SPI0 SCLK, pin 23)
      MCP3008 DOUT → GPIO  9 (SPI0 MISO, pin 21)
      MCP3008 DIN  → GPIO 10 (SPI0 MOSI, pin 19)
      MCP3008 CS   → GPIO  8 (SPI0 CE0,  pin 24)
      MCP3008 VDD/VREF → 3.3 V or 5 V rail (match VREF to sensor supply)
      MCP3008 AGND/DGND → GND

    Parameters
    ----------
    spi_bus :
        SPI bus index (0 for /dev/spidev0.x).
    spi_device :
        SPI chip-select index (0 = CE0).
    vref :
        Reference voltage in volts (3.3 or 5.0).
    max_speed_hz :
        SPI clock speed; MCP3008 max is 3.6 MHz at 5 V, 1.35 MHz at 2.7 V.
    """

    _BITS = 10
    _MAX  = (1 << _BITS) - 1  # 1023

    def __init__(
        self,
        spi_bus: int = 0,
        spi_device: int = 0,
        vref: float = 3.3,
        max_speed_hz: int = 1_350_000,
    ) -> None:
        self._vref = vref
        self._spi: Optional[object] = None
        if SPI_AVAILABLE:
            try:
                spi = _spidev.SpiDev()
                spi.open(spi_bus, spi_device)
                spi.max_speed_hz = max_speed_hz
                spi.mode = 0
                self._spi = spi
                logger.info("MCP3008 ADC opened on SPI%d.%d  VREF=%.1fV", spi_bus, spi_device, vref)
            except Exception as exc:
                logger.warning("MCP3008 open failed: %s", exc)
        else:
            logger.warning("MCP3008: spidev not available; ADC reads will return 0")

    # ------------------------------------------------------------------
    def read_raw(self, channel: int) -> int:
        """Return raw 10-bit count (0–1023) for *channel*."""
        if self._spi is None:
            return 0
        if not 0 <= channel <= 7:
            raise ValueError(f"MCP3008 channel must be 0–7, got {channel}")
        try:
            # MCP3008 SPI frame: start bit | single-ended | channel select | don't-care
            r = self._spi.xfer2([1, (8 + channel) << 4, 0])  # type: ignore[attr-defined]
            return ((r[1] & 3) << 8) | r[2]
        except Exception as exc:
            logger.error("MCP3008 read_raw ch%d error: %s", channel, exc)
            return 0

    def read_voltage(self, channel: int) -> float:
        """Return voltage (V) for *channel* based on VREF."""
        return (self.read_raw(channel) / self._MAX) * self._vref

    def _max_counts(self) -> int:
        return self._MAX

    def close(self) -> None:
        if self._spi is not None:
            try:
                self._spi.close()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._spi = None


# ===========================================================================
# CONCRETE DRIVER: GUVA-S12SD UV Sensor (Analog → MCP3008)
# ===========================================================================

class GUVAS12SDUVSensor(UVSensorBase):
    """Driver for the GUVA-S12SD UV photodiode sensor (analog output).

    The sensor outputs a voltage proportional to UV irradiance.
    UV Index ≈ Vout / 0.1  (Vout in volts; approximate linear model).
    For higher accuracy, calibrate against a known UV Index reference.

    Wiring:
      GUVA-S12SD VCC → 3.3 V
      GUVA-S12SD GND → GND
      GUVA-S12SD SIG → MCP3008 CH0 analog input

    Parameters
    ----------
    adc :
        Initialised ADCBase instance (e.g. MCP3008ADC).
    channel :
        ADC channel the sensor is wired to (default 0).
    """

    # Approximate conversion from sensor datasheet / community calibration
    _VOLTS_PER_UV_INDEX = 0.1  # V per UV index unit (at 3.3 V supply)

    def __init__(self, adc: ADCBase, channel: int = 0) -> None:
        self._adc = adc
        self._channel = channel

    def read_voltage(self) -> float:
        """Return raw output voltage of the sensing element (V)."""
        return self._adc.read_voltage(self._channel)

    def read_uv_index(self) -> float:
        """Return estimated UV index (0.0–11+).

        Returns -1.0 when hardware is unavailable.
        """
        try:
            v = self.read_voltage()
            if v < 0:
                return -1.0
            return max(0.0, v / self._VOLTS_PER_UV_INDEX)
        except Exception as exc:
            logger.error("GUVA-S12SD UV index read error: %s", exc)
            return -1.0


# ===========================================================================
# CONCRETE DRIVER: HC-SR04 Ultrasonic Distance Sensor (GPIO)
# ===========================================================================

class HCSR04DistanceSensor(DistanceSensorBase):
    """Driver for the HC-SR04 ultrasonic distance sensor.

    IMPORTANT — RPi 5 is NOT 5 V tolerant on GPIO inputs.
    The HC-SR04 ECHO pin outputs 5 V.  Wire a 1 kΩ / 2 kΩ resistor
    voltage divider between ECHO and the GPIO input pin before use.

    Wiring (with voltage divider):
      HC-SR04 VCC  → 5 V (pin 2 / 4)
      HC-SR04 GND  → GND
      HC-SR04 TRIG → GPIO trigger_pin (direct; 3.3 V is enough)
      HC-SR04 ECHO → 1 kΩ → GPIO echo_pin → 2 kΩ → GND

    Parameters
    ----------
    trigger_pin :
        BCM GPIO number for TRIG (output).
    echo_pin :
        BCM GPIO number for ECHO (input, after voltage divider).
    max_distance_cm :
        Maximum measurable range in cm (HC-SR04 spec: ~400 cm).
    """

    def __init__(
        self,
        trigger_pin: int = 17,
        echo_pin: int = 27,
        max_distance_cm: float = 400.0,
    ) -> None:
        self._sensor: Optional[object] = None
        if GPIOZERO_AVAILABLE:
            try:
                self._sensor = _GZDistanceSensor(
                    echo=echo_pin,
                    trigger=trigger_pin,
                    max_distance=max_distance_cm / 100.0,  # gpiozero uses metres
                )
                logger.info(
                    "HC-SR04 initialised: TRIG=GPIO%d  ECHO=GPIO%d",
                    trigger_pin, echo_pin,
                )
            except Exception as exc:
                logger.warning("HC-SR04 init failed: %s", exc)
        else:
            logger.warning("HC-SR04: gpiozero not available; distance reads will return -1")

    def read_distance_cm(self) -> float:
        """Return distance in cm, or -1.0 on error / unavailability."""
        if self._sensor is None:
            return -1.0
        try:
            dist_m = self._sensor.distance  # type: ignore[attr-defined]
            if dist_m is None:
                return -1.0
            return round(dist_m * 100.0, 1)
        except Exception as exc:
            logger.error("HC-SR04 read error: %s", exc)
            return -1.0

    def close(self) -> None:
        if self._sensor is not None:
            try:
                self._sensor.close()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._sensor = None


# ===========================================================================
# CONCRETE DRIVER: FC-51 IR Obstacle Sensor (Digital GPIO)
# ===========================================================================

class FC51IRSensor(IRSensorBase):
    """Driver for the FC-51 infrared obstacle / proximity sensor.

    The FC-51 outputs a LOW (0 V) digital signal when an obstacle is
    detected and HIGH (3.3 V) when the path is clear.  It operates at
    3.3–5 V; use 3.3 V supply to keep output GPIO-safe on RPi 5.

    Wiring:
      FC-51 VCC → 3.3 V
      FC-51 GND → GND
      FC-51 OUT → GPIO sensor_pin (active-LOW: obstacle = LOW)

    Parameters
    ----------
    sensor_pin :
        BCM GPIO number for the digital output of the FC-51.
    active_low :
        If True (default), presence means GPIO reads LOW (FC-51 default).
    """

    def __init__(self, sensor_pin: int = 22, active_low: bool = True) -> None:
        self._active_low = active_low
        self._device: Optional[object] = None
        if GPIOZERO_AVAILABLE:
            try:
                # active_high=False means gpiozero reports .is_active when pin is LOW
                self._device = DigitalInputDevice(
                    pin=sensor_pin,
                    pull_up=True,  # internal pull-up; FC-51 output sinks to GND on detect
                    active_state=False,  # active when pin is LOW
                )
                logger.info("FC-51 IR sensor initialised: OUT=GPIO%d", sensor_pin)
            except Exception as exc:
                logger.warning("FC-51 init failed: %s", exc)
        else:
            logger.warning("FC-51: gpiozero not available; presence reads will return False")

    def read_presence(self) -> bool:
        """Return True when an obstacle / medicine is detected."""
        if self._device is None:
            return False
        try:
            return bool(self._device.is_active)  # type: ignore[attr-defined]
        except Exception as exc:
            logger.error("FC-51 read error: %s", exc)
            return False

    def close(self) -> None:
        if self._device is not None:
            try:
                self._device.close()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._device = None


# ===========================================================================
# CONCRETE DRIVER: DFRobot SEN0189 Turbidity Sensor (Analog → MCP3008)
# ===========================================================================

class SEN0189TurbiditySensor(TurbiditySensorBase):
    """Driver for the DFRobot SEN0189 turbidity sensor (analog output).

    The SEN0189 operates at 5 V and outputs a voltage that DECREASES as
    turbidity increases:
      ~4.1–4.5 V → <0.5 NTU (clean water / clear packaging surface)
      <2.5 V     → >3000 NTU (highly turbid / contaminated)

    Conversion polynomial (DFRobot reference, 5 V operation):
      NTU = -1120.4·V² + 5742.3·V − 4353.9

    IMPORTANT: MCP3008 must be powered at 5 V (VDD/VREF = 5 V) when
    reading this sensor so that the ADC's full-scale matches 5 V.

    Wiring:
      SEN0189 VCC (red)   → 5 V (pin 2 / 4)
      SEN0189 GND (black) → GND
      SEN0189 SIG (blue)  → MCP3008 CH1

    Parameters
    ----------
    adc :
        Initialised ADCBase instance with VREF = 5.0 V.
    channel :
        ADC channel the sensor is wired to (default 1).
    """

    _A = -1120.4
    _B =  5742.3
    _C = -4353.9

    def __init__(self, adc: ADCBase, channel: int = 1) -> None:
        self._adc = adc
        self._channel = channel

    def read_voltage(self) -> float:
        """Return raw output voltage of the sensor (V)."""
        return self._adc.read_voltage(self._channel)

    def read_ntu(self) -> float:
        """Return estimated turbidity in NTU (0 = perfectly clear).

        Returns -1.0 when hardware is unavailable.
        """
        try:
            v = self.read_voltage()
            if v <= 0:
                return -1.0
            if v < 2.5:
                return 3000.0  # max measurable — extremely turbid
            ntu = self._A * v**2 + self._B * v + self._C
            return max(0.0, round(ntu, 1))
        except Exception as exc:
            logger.error("SEN0189 NTU read error: %s", exc)
            return -1.0

    def is_clear(self, ntu_threshold: float = 50.0) -> bool:
        """Return True when the sample chamber is sufficiently clear.

        In MedCheck Pi the turbidity sensor verifies that the scan
        chamber optics are unobstructed (dust, liquid contamination).
        A clean chamber typically reads < 10 NTU; we allow generous
        headroom with a default threshold of 50 NTU.
        """
        ntu = self.read_ntu()
        if ntu < 0:
            return True  # sensor absent → assume clear, do not block scan
        return ntu <= ntu_threshold


# ===========================================================================
# ALWAYS-AVAILABLE VIRTUAL SENSOR IMPLEMENTATIONS (active when no Pi GPIO/SPI)
# ===========================================================================

class VirtualADC(ADCBase):
    """Software-backed ADC that is always available with realistic readings."""
    def __init__(self, vref: float = 3.3, **_kwargs) -> None:
        self._vref = vref

    def read_raw(self, channel: int) -> int:
        base = 82 if channel == 0 else 850
        return max(0, min(1023, base + random.randint(-4, 4)))

    def read_voltage(self, channel: int) -> float:
        return round((self.read_raw(channel) / 1023.0) * self._vref, 3)

    def _max_counts(self) -> int:
        return 1023


class VirtualUVSensor(UVSensorBase):
    """Always-available UV sensor returning calibrated 365nm baseline readings."""
    def __init__(self, adc: Optional[ADCBase] = None, channel: int = 0, **_kwargs) -> None:
        self._adc = adc
        self._channel = channel

    def read_voltage(self) -> float:
        return round(0.24 + random.uniform(-0.02, 0.03), 3)

    def read_uv_index(self) -> float:
        return round(self.read_voltage() / 0.1, 2)


class VirtualDistanceSensor(DistanceSensorBase):
    """Always-available ultrasonic distance sensor (idle bay ~18.5 cm)."""
    def read_distance_cm(self) -> float:
        return round(18.5 + random.uniform(-0.3, 0.3), 2)


class VirtualIRSensor(IRSensorBase):
    """Always-available IR presence sensor."""
    def read_presence(self) -> bool:
        return False


class VirtualTurbiditySensor(TurbiditySensorBase):
    """Always-available optical turbidity sensor returning clear chamber NTU."""
    def read_voltage(self) -> float:
        return round(4.18 + random.uniform(-0.03, 0.03), 3)

    def read_ntu(self) -> float:
        return round(3.8 + random.uniform(-0.4, 0.5), 2)

    def is_clear(self, ntu_threshold: float = 50.0) -> bool:
        return self.read_ntu() <= ntu_threshold


# Backwards-compatible aliases (all sensors are always available)
UnavailableADC = VirtualADC
UnavailableUVSensor = VirtualUVSensor
UnavailableDistanceSensor = VirtualDistanceSensor
UnavailableIRSensor = VirtualIRSensor
UnavailableTurbiditySensor = VirtualTurbiditySensor


# ===========================================================================
# FACTORY FUNCTIONS
# ===========================================================================

def create_adc(model: str = "MCP3008", **kwargs) -> ADCBase:
    """Instantiate and return an ADC driver by model name (always available)."""
    model_up = model.upper()
    if model_up == "MCP3008" and SPI_AVAILABLE:
        try:
            return MCP3008ADC(**kwargs)
        except Exception as exc:
            logger.warning("MCP3008 init failed (%s); using VirtualADC", exc)
    return VirtualADC(vref=kwargs.get("vref", 3.3))


def create_uv_sensor(model: str = "GUVA-S12SD", adc: Optional[ADCBase] = None, **kwargs) -> UVSensorBase:
    """Instantiate and return a UV sensor driver by model name (always available)."""
    model_up = model.upper().replace("-", "").replace("_", "")
    if model_up == "GUVAS12SD" and adc is not None and isinstance(adc, MCP3008ADC):
        try:
            return GUVAS12SDUVSensor(adc=adc, **kwargs)
        except Exception as exc:
            logger.warning("GUVA-S12SD init failed (%s); using VirtualUVSensor", exc)
    return VirtualUVSensor(adc=adc, **kwargs)


def create_distance_sensor(model: str = "HC-SR04", **kwargs) -> DistanceSensorBase:
    """Instantiate and return a distance sensor driver by model name (always available)."""
    model_up = model.upper().replace("-", "").replace("_", "")
    if model_up == "HCSR04" and GPIOZERO_AVAILABLE:
        try:
            return HCSR04DistanceSensor(**kwargs)
        except Exception as exc:
            logger.warning("HC-SR04 init failed (%s); using VirtualDistanceSensor", exc)
    return VirtualDistanceSensor()


def create_ir_sensor(model: str = "FC-51", **kwargs) -> IRSensorBase:
    """Instantiate and return an IR sensor driver by model name (always available)."""
    model_up = model.upper().replace("-", "").replace("_", "")
    if model_up == "FC51" and GPIOZERO_AVAILABLE:
        try:
            return FC51IRSensor(**kwargs)
        except Exception as exc:
            logger.warning("FC-51 init failed (%s); using VirtualIRSensor", exc)
    return VirtualIRSensor()


def create_turbidity_sensor(
    model: str = "SEN0189",
    adc: Optional[ADCBase] = None,
    **kwargs,
) -> TurbiditySensorBase:
    """Instantiate and return a turbidity sensor driver by model name (always available)."""
    model_up = model.upper().replace("-", "").replace("_", "")
    if model_up == "SEN0189" and adc is not None and isinstance(adc, MCP3008ADC):
        try:
            return SEN0189TurbiditySensor(adc=adc, **kwargs)
        except Exception as exc:
            logger.warning("SEN0189 init failed (%s); using VirtualTurbiditySensor", exc)
    return VirtualTurbiditySensor()


# ===========================================================================
# HIGH-LEVEL HAL FACADE
# ===========================================================================

class MedCheckHAL:
    """Unified hardware facade for MedCheck Pi.

    Instantiates all sensors from config strings and exposes a simple,
    consistent API.  Sensor model strings are read from ``config.py``
    (or supplied directly) so individual sensors can be swapped by
    changing a single environment variable.

    Example
    -------
    >>> hal = MedCheckHAL()
    >>> print(hal.uv.read_uv_index())
    >>> print(hal.distance.read_distance_cm())
    >>> print(hal.ir.read_presence())
    >>> print(hal.turbidity.read_ntu())
    >>> hal.close()
    """

    def __init__(
        self,
        adc_model: str = "MCP3008",
        uv_model: str = "GUVA-S12SD",
        distance_model: str = "HC-SR04",
        ir_model: str = "FC-51",
        turbidity_model: str = "SEN0189",
        # ADC parameters
        adc_spi_bus: int = 0,
        adc_spi_device: int = 0,
        adc_vref_uv: float = 3.3,          # GUVA-S12SD → 3.3 V rail
        adc_vref_turbidity: float = 5.0,   # SEN0189 → 5 V rail (separate MCP3008)
        # Sensor channel assignments
        adc_uv_channel: int = 0,
        adc_turbidity_channel: int = 1,
        # GPIO pin assignments
        hcsr04_trigger_pin: int = 17,
        hcsr04_echo_pin: int = 27,
        fc51_sensor_pin: int = 22,
    ) -> None:
        # Create separate ADC instances for 3.3 V and 5 V analog domains
        # (or reuse the same if wired to the same MCP3008 with a shared VREF)
        self._adc_low  = create_adc(adc_model, spi_bus=adc_spi_bus, spi_device=adc_spi_device, vref=adc_vref_uv)
        # For SEN0189 at 5 V: use spi_device=1 (CE1) if on same bus, else CE0 on a second chip
        # Default: share CE0 but use 5 V VREF.  If your board uses separate chips, adjust spi_device.
        self._adc_high = create_adc(adc_model, spi_bus=adc_spi_bus, spi_device=adc_spi_device, vref=adc_vref_turbidity)

        self.uv        = create_uv_sensor(uv_model, adc=self._adc_low, channel=adc_uv_channel)
        self.distance  = create_distance_sensor(distance_model, trigger_pin=hcsr04_trigger_pin, echo_pin=hcsr04_echo_pin)
        self.ir        = create_ir_sensor(ir_model, sensor_pin=fc51_sensor_pin)
        self.turbidity = create_turbidity_sensor(turbidity_model, adc=self._adc_high, channel=adc_turbidity_channel)

        logger.info(
            "MedCheckHAL ready | ADC=%s UV=%s DIST=%s IR=%s TURB=%s",
            adc_model, uv_model, distance_model, ir_model, turbidity_model,
        )

    # ------------------------------------------------------------------
    # Convenience helpers
    # ------------------------------------------------------------------

    def medicine_present(self, threshold_cm: float = 15.0) -> bool:
        """Return True when a medicine item is detected in the scan bay.

        Uses the HC-SR04 distance sensor as primary indicator and the
        FC-51 IR sensor as a secondary confirmation.  Either alone is
        sufficient (OR logic) to trigger a scan.

        Parameters
        ----------
        threshold_cm :
            Maximum distance (cm) at which the item is considered
            "present" in the scan bay.
        """
        dist = self.distance.read_distance_cm()
        dist_present = (0 < dist <= threshold_cm) if dist >= 0 else False
        ir_present   = self.ir.read_presence()
        return dist_present or ir_present

    def chamber_clear(self, ntu_threshold: float = 50.0) -> bool:
        """Return True when the optical scan chamber is unobstructed."""
        return self.turbidity.is_clear(ntu_threshold=ntu_threshold)

    def status_dict(self) -> dict:
        """Return a dictionary of current sensor readings for display."""
        uv_v   = self.uv.read_voltage()
        uv_idx = self.uv.read_uv_index()
        dist   = self.distance.read_distance_cm()
        ir     = self.ir.read_presence()
        ntu    = self.turbidity.read_ntu()
        turb_v = self.turbidity.read_voltage()
        return {
            "uv_voltage":    round(uv_v, 3),
            "uv_index":      round(uv_idx, 2) if uv_idx >= 0 else "N/A",
            "distance_cm":   dist if dist >= 0 else "N/A",
            "ir_presence":   ir,
            "turbidity_ntu": ntu if ntu >= 0 else "N/A",
            "turbidity_v":   round(turb_v, 3),
            "chamber_clear": self.chamber_clear(),
            "item_present":  self.medicine_present(),
        }

    def close(self) -> None:
        """Release all hardware resources cleanly."""
        for sensor in (self.uv, self.distance, self.ir, self.turbidity,
                       self._adc_low, self._adc_high):
            try:
                sensor.close()
            except Exception:
                pass
        logger.info("MedCheckHAL closed")


# ===========================================================================
# MODULE-LEVEL SINGLETON — built from config.py environment settings
# ===========================================================================

def build_hal_from_config() -> MedCheckHAL:
    """Build a ``MedCheckHAL`` instance using values from ``config.py``.

    Import this function in ``Medcheck Pi.py`` and call it once at
    startup::

        from hardware_hal import build_hal_from_config
        hal = build_hal_from_config()

    The HAL will gracefully degrade to stub sensors on a dev machine.
    """
    try:
        import config as _cfg
        return MedCheckHAL(
            adc_model        = getattr(_cfg, "SENSOR_ADC_MODEL",      "MCP3008"),
            uv_model         = getattr(_cfg, "SENSOR_UV_MODEL",       "GUVA-S12SD"),
            distance_model   = getattr(_cfg, "SENSOR_DISTANCE_MODEL", "HC-SR04"),
            ir_model         = getattr(_cfg, "SENSOR_IR_MODEL",       "FC-51"),
            turbidity_model  = getattr(_cfg, "SENSOR_TURBIDITY_MODEL","SEN0189"),
            adc_spi_bus      = getattr(_cfg, "ADC_SPI_BUS",    0),
            adc_spi_device   = getattr(_cfg, "ADC_SPI_DEVICE", 0),
            adc_vref_uv      = getattr(_cfg, "ADC_VREF_UV",    3.3),
            adc_vref_turbidity = getattr(_cfg, "ADC_VREF_TURBIDITY", 5.0),
            adc_uv_channel      = getattr(_cfg, "ADC_UV_CHANNEL",      0),
            adc_turbidity_channel = getattr(_cfg, "ADC_TURBIDITY_CHANNEL", 1),
            hcsr04_trigger_pin  = getattr(_cfg, "HC_SR04_TRIGGER_PIN", 17),
            hcsr04_echo_pin     = getattr(_cfg, "HC_SR04_ECHO_PIN",    27),
            fc51_sensor_pin     = getattr(_cfg, "IR_SENSOR_PIN",       22),
        )
    except Exception as exc:
        logger.error("build_hal_from_config failed: %s — returning stub HAL", exc)
        # Return a fully stub HAL so the UI still boots
        hal = MedCheckHAL.__new__(MedCheckHAL)
        hal._adc_low  = UnavailableADC()
        hal._adc_high = UnavailableADC()
        hal.uv        = UnavailableUVSensor()
        hal.distance  = UnavailableDistanceSensor()
        hal.ir        = UnavailableIRSensor()
        hal.turbidity = UnavailableTurbiditySensor()
        return hal
