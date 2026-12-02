# MedCheck Pi — Hardware Setup & Wiring Guide

> [!IMPORTANT]
> **Raspberry Pi 5 GPIO is 3.3 V only — it is NOT 5 V tolerant.**
> Any sensor that outputs 5 V logic (HC-SR04 ECHO, SEN0189) MUST
> pass through a voltage divider or level-shifter before the GPIO input.

---

## 1. Hardware Bill of Materials

| Component | Model | Interface | Qty |
|-----------|-------|-----------|-----|
| SBC | Raspberry Pi 5 (8 GB RAM) | — | 1 |
| Camera | Raspberry Pi Camera Module 3 Wide | CSI ribbon | 1 |
| Touchscreen | Waveshare 3.5" Type C (480×320) | SPI (via `/dev/fb0` FBTFT) | 1 |
| Power | USB-C PD 5 V / 5 A supply | USB-C | 1 |
| UV sensor | GUVA-S12SD | Analog → MCP3008 CH0 | 1 |
| Distance sensor | HC-SR04 | GPIO TRIG/ECHO (3.3 V–safe via divider) | 1 |
| IR sensor | FC-51 | Digital GPIO (active-LOW, 3.3 V) | 1 |
| Turbidity sensor | DFRobot SEN0189 | Analog → MCP3008 CH1 | 1 |
| ADC | MCP3008 (10-bit, 8-ch) | SPI0 CE0 | 1 |
| Buzzer | Passive piezo | GPIO 18 (PWM) | 1 |
| UV LED | 365 nm calibrated UV illuminator | GPIO 23 (via MOSFET/relay) | 1 |
| White LED | Diffuse inspection LED | GPIO 24 (via MOSFET/relay) | 1 |
| Resistors | 1 kΩ, 2 kΩ (HC-SR04 voltage divider) | — | 1 each |

---

## 2. GPIO Pin Map (BCM numbering, Raspberry Pi 5)

```
Physical Pin | BCM GPIO | Function
─────────────┼──────────┼─────────────────────────────────
     1       |   3.3 V  | GUVA-S12SD VCC, FC-51 VCC, MCP3008 VREF (UV)
     2 / 4   |   5 V    | HC-SR04 VCC, SEN0189 VCC, MCP3008 VDD (turbidity)
     6 / 9   |   GND    | All grounds
    11       |  GPIO 17 | HC-SR04 TRIG (output)
    13       |  GPIO 27 | HC-SR04 ECHO (input, after voltage divider)
    15       |  GPIO 22 | FC-51 OUT (input, active-LOW)
    12       |  GPIO 18 | Buzzer PWM (output)
    16       |  GPIO 23 | UV LED (output via MOSFET)
    18       |  GPIO 24 | White LED (output via MOSFET)
    19       |  GPIO 10 | SPI0 MOSI → MCP3008 DIN
    21       |  GPIO  9 | SPI0 MISO → MCP3008 DOUT
    23       |  GPIO 11 | SPI0 SCLK → MCP3008 CLK
    24       |  GPIO  8 | SPI0 CE0  → MCP3008 CS
```

---

## 3. MCP3008 Wiring

```
MCP3008 Pin | Function  | Connects To
────────────┼───────────┼─────────────────────────────────
  1 (CH0)   | GUVA-S12SD SIG (UV analog)
  2 (CH1)   | SEN0189 SIG (turbidity analog)
  3–8 (CH2–CH7) | Unused (leave floating or GND)
  9 (DGND)  | GND (digital ground)
 10 (CS)    | GPIO 8 (SPI0 CE0, pin 24)
 11 (DIN)   | GPIO 10 (SPI0 MOSI, pin 19)
 12 (DOUT)  | GPIO 9  (SPI0 MISO, pin 21)
 13 (CLK)   | GPIO 11 (SPI0 SCLK, pin 23)
 14 (AGND)  | GND (analog ground — tie to DGND)
 15 (VREF)  | 5 V (for SEN0189 domain) or 3.3 V (for GUVA-S12SD)
 16 (VDD)   | 5 V (or 3.3 V — match VREF)
```

> [!WARNING]
> **Dual VREF:** GUVA-S12SD operates at 3.3 V; SEN0189 at 5 V.
> If you use a **single** MCP3008, wire VREF/VDD to 5 V, divide
> the GUVA-S12SD signal to 0–5 V range, or use two separate MCP3008
> chips (one per voltage domain). The default config uses a single
> chip with VREF = 5 V. Update `ADC_VREF_UV=5.0` in env if you do this.

---

## 4. HC-SR04 Voltage Divider (REQUIRED)

The HC-SR04 ECHO pin outputs **5 V**. RPi 5 GPIO inputs are **3.3 V max**.

```
HC-SR04 ECHO ──[ 1 kΩ ]──┬── GPIO 27 (pin 13)
                          │
                       [ 2 kΩ ]
                          │
                         GND
```

This creates a voltage divider: 5 V × (2000 / (1000 + 2000)) ≈ **3.33 V** ✓

TRIG can be wired directly (RPi 5 GPIO output of 3.3 V is enough for HC-SR04).

---

## 5. FC-51 IR Sensor

```
FC-51 VCC → 3.3 V  (pin 1 or 17)
FC-51 GND → GND
FC-51 OUT → GPIO 22 (pin 15)
```

FC-51 OUT = **LOW** (0 V) when obstacle detected, **HIGH** (3.3 V) when clear.
The driver configures the pin with `active_state=False`, so `is_active = True` = object present.

---

## 6. Waveshare 3.5" Touchscreen (Type C, SPI)

The Waveshare 3.5" Type C connects via the full 40-pin GPIO header.

### Install Driver

```bash
# Clone Waveshare LCD driver
git clone https://github.com/waveshare/LCD-show.git
cd LCD-show
chmod +x LCD35C-show
./LCD35C-show 90    # 90° rotation for landscape on RPi 5
```

The script edits `/boot/firmware/config.txt` to enable the SPI FBTFT overlay.
After reboot, the display should appear as `/dev/fb0` at 480×320.

### Configure Qt to use Framebuffer

Add to `/etc/environment` (or the launch script):
```bash
export QT_QPA_PLATFORM=linuxfb:fb=/dev/fb0
export QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=/dev/input/event0
```

---

## 7. Raspberry Pi 5 Setup Script

Run on the Pi after flashing Raspberry Pi OS Bookworm (64-bit):

```bash
#!/bin/bash
set -e

# Enable SPI (required for MCP3008 ADC)
sudo raspi-config nonint do_spi 0

# Enable I2C (optional, for I2C sensors in future)
sudo raspi-config nonint do_i2c 0

# Install system dependencies
sudo apt-get update
sudo apt-get install -y \
    python3-pip python3-venv \
    libzbar0 tesseract-ocr \
    libgl1-mesa-glx \
    python3-pyqt6 \
    python3-lgpio \
    python3-spidev \
    python3-gpiozero

# Create venv and install Python dependencies
python3 -m venv ~/medcheck-env --system-site-packages
source ~/medcheck-env/bin/activate
pip install -r requirements.txt
pip install -r requirements_pi.txt

echo "Setup complete. Run with:"
echo "  source ~/medcheck-env/bin/activate"
echo "  python 'Medcheck Pi.py'"
```

---

## 8. Environment Variables Reference

Set these in `/etc/environment` or a `.env` file (read via `python-dotenv`):

| Variable | Default | Description |
|----------|---------|-------------|
| `ROBOFLOW_API_KEY` | _(empty)_ | Roboflow cloud API key |
| `ROBOFLOW_WORKSPACE` | _(empty)_ | Roboflow workspace slug |
| `ROBOFLOW_MODEL` | _(empty)_ | Roboflow model ID |
| `SENSOR_ADC_MODEL` | `MCP3008` | ADC chip model |
| `SENSOR_UV_MODEL` | `GUVA-S12SD` | UV sensor model |
| `SENSOR_DISTANCE_MODEL` | `HC-SR04` | Distance sensor model |
| `SENSOR_IR_MODEL` | `FC-51` | IR sensor model |
| `SENSOR_TURBIDITY_MODEL` | `SEN0189` | Turbidity sensor model |
| `ADC_SPI_BUS` | `0` | SPI bus for MCP3008 |
| `ADC_SPI_DEVICE` | `0` | SPI device (CE0=0, CE1=1) |
| `ADC_VREF_UV` | `3.3` | ADC VREF for UV sensor domain (V) |
| `ADC_VREF_TURBIDITY` | `5.0` | ADC VREF for turbidity sensor domain (V) |
| `ADC_UV_CHANNEL` | `0` | MCP3008 channel for GUVA-S12SD |
| `ADC_TURBIDITY_CHANNEL` | `1` | MCP3008 channel for SEN0189 |
| `HC_SR04_TRIGGER_PIN` | `17` | HC-SR04 TRIG GPIO (BCM) |
| `HC_SR04_ECHO_PIN` | `27` | HC-SR04 ECHO GPIO (BCM, via divider) |
| `IR_SENSOR_PIN` | `22` | FC-51 OUT GPIO (BCM) |
| `QT_QPA_PLATFORM` | _(auto)_ | Set to `linuxfb:fb=/dev/fb0` on Pi |

---

## 9. Adding a New Sensor Model

The HAL is designed for zero-code-change sensor swaps:

1. Add a concrete driver class in [`hardware_hal.py`](file:///c:/Users/itzme/Documents/medcheck-pi/hardware_hal.py) that extends the appropriate `*Base` ABC.
2. Add an `elif model_up == "NEWMODEL":` branch in the corresponding `create_*()` factory function.
3. Set the matching `SENSOR_*_MODEL` environment variable to the new model name.

No changes required in `config.py`, `Medcheck Pi.py`, or `verification_engine.py`.

---

## 10. Run Command

```bash
# On Raspberry Pi 5 (after setup):
source ~/medcheck-env/bin/activate
export QT_QPA_PLATFORM=linuxfb:fb=/dev/fb0
python "Medcheck Pi.py"

# On Windows/Mac dev machine:
python "Medcheck Pi.py"
# (HAL sensors degrade gracefully; camera may need --source file)
```
