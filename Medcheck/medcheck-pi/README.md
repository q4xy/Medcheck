# MedCheck Pi 💊🔬

> **Civic-grade counterfeit medicine detector built on Raspberry Pi 5.**
> Five real hardware checks. Zero simulations. Instant pharmacy-counter verdict.

---

## Table of Contents

1. [What It Does](#what-it-does)
2. [How It Works — The 5-Pillar System](#how-it-works--the-5-pillar-system)
3. [Verdict Codes](#verdict-codes)
4. [Hardware](#hardware)
5. [Software Architecture](#software-architecture)
6. [File Structure](#file-structure)
7. [Getting Started (Dev Machine)](#getting-started-dev-machine)
8. [Getting Started (Raspberry Pi 5)](#getting-started-raspberry-pi-5)
9. [Configuration & Environment Variables](#configuration--environment-variables)
10. [Screens & UI](#screens--ui)
11. [Batch Scanning](#batch-scanning)
12. [Registry & Reference Templates](#registry--reference-templates)
13. [Civic Reporting & Alerts](#civic-reporting--alerts)
14. [Hardware Abstraction Layer](#hardware-abstraction-layer)
15. [Sensor Wiring Summary](#sensor-wiring-summary)
16. [AI Backend Options](#ai-backend-options)
17. [PDF Certificate Export](#pdf-certificate-export)
18. [Threat Model & Security](#threat-model--security)
19. [Known Limitations](#known-limitations)
20. [Contributing](#contributing)

---

## What It Does

Counterfeit medicines kill hundreds of thousands of people every year. At the pharmacy counter, distinguishing a genuine blister pack from a sophisticated fake takes expert tools and time that busy pharmacists don't have.

**MedCheck Pi** turns verification into a single-step, sub-10-second scan. The pharmacist slides a medicine box or strip into the scanner bay and MedCheck Pi performs five simultaneous hardware checks — batch QR validation, UV fluorescence sensing, computer-vision packaging inspection, automated OCR typography checking, and physical tamper detection — and returns a single, unambiguous verdict: **GENUINE**, **TAMPERED**, **COUNTERFEIT**, or one of four other decision codes.

It runs entirely on a **Raspberry Pi 5** at the pharmacy counter with a 3.5-inch touchscreen. No cloud subscription required. No internet required for the core scan. It costs a fraction of commercial pharmaceutical inspection systems.

---

## How It Works — The 5-Pillar System

Each scan executes all five checks in parallel. Every pillar produces an independent score (0.0–1.0) and a pass/fail verdict. The final decision is derived from a weighted combination with a strict priority override chain.

### Pillar 1 — Batch QR Validation 📱

**What it checks:** The 2D matrix or Data Matrix code printed on the medicine packaging.

**How:**
1. The camera captures the packaging under white LED illumination.
2. Three real QR decoders are tried in sequence: `zxing-cpp` → `pyzbar` → OpenCV adaptive-threshold + contour fallback.
3. The decoded GS1-128 / GS1 DataMatrix payload is parsed: GTIN, batch/lot number, manufacture date, expiry date, serial number.
4. The GS1 Mod-10 check digit is verified cryptographically — a forged or manually typed code with a wrong check digit fails immediately.
5. The batch number is cross-referenced against the local **Drug Registry** (SQLite) to confirm it was legitimately manufactured.
6. Optionally, the GTIN is validated against the live **OpenFDA National Drug Code** registry API.

**Catches:** Codes with wrong check digits, batches not in the registry, expired QR payloads.

---

### Pillar 2 — Covert UV Luminescence Sensing 🔆

**What it checks:** The invisible photoluminescent security varnish that authentic pharmaceutical manufacturers apply to foils and cartons. This varnish glows a specific spectral colour under 365 nm UV light — counterfeiters almost never replicate it.

**How:**
1. GPIO pin 23 fires the calibrated 365 nm UV LED for a precisely timed 250 ms burst.
2. The Camera Module 3 captures the UV-illuminated frame.
3. The image is converted to HSV. A "bright mask" filters pixels above a luminance threshold to exclude dark noise.
4. Active luminescence pixels are scored: green-channel minus red-channel differential detects the genuine 520 nm emission peak.
5. A `cluster_fraction` metric counts high-confidence UV fluorescence pixels as a proportion of the packaging area.
6. The `hardware_uv_captured` flag is enforced: if UV hardware was not physically triggered, the pillar is marked `UNVERIFIED` (not scored as a pass, not scored as a fail — honest).

**Catches:** Packages with no security varnish, plain-ink photocopies, non-luminescent packaging.

---

### Pillar 3 — Packaging Image Inspection 🖼️

**What it checks:** The physical appearance of the box or blister: logo clarity, foil texture, colour fidelity, print registration.

**How (up to four backends, tried in order):**

| Backend | Method | When Used |
|---------|--------|-----------|
| `roboflow` | Roboflow cloud inference API — your trained model | API key set |
| `roboflow_workflow` | Roboflow Workflows pipeline | Workflow ID set |
| `yolo` | Local Ultralytics YOLO `.pt`/`.onnx` weights | YOLO path set |
| `local_cv` | Built-in OpenCV ORB feature matching + HSV histogram comparison against enrolled reference templates | Always available |

The `local_cv` backend computes:
- **ORB keypoint match ratio** — structural similarity of printed graphics.
- **HSV histogram correlation** — colour fidelity across hue, saturation, value channels.
- **Composite score** = weighted average; threshold configurable.

**Catches:** Blurry or pixelated logos (inkjet reprints), wrong brand colours, missing holograms visible in reference templates.

---

### Pillar 4 — Automated Label & Typography OCR 🔤

**What it checks:** Every line of printed text on the package — expiry dates, dosage, license codes, manufacturer addresses, font consistency.

**How (three real OCR engines, tried in order):**

| Engine | Library | Notes |
|--------|---------|-------|
| Primary | `RapidOCR` (ONNX) | Fast, no Tesseract install needed |
| Secondary | `Tesseract` via `pytesseract` | Industry-standard |
| Tertiary | `EasyOCR` | Deep-learning multi-language |

Multi-pass rotation (0°, 90°, 180°, 270°) is used to handle packages placed at any orientation. Extracted fields:
- **Expiry date** — parsed from common formats (`MM/YYYY`, `YYYY-MM-DD`, etc.); compared to system clock.
- **Batch/lot number** — cross-checked against the QR-decoded batch ID; a mismatch is a strong fraud signal.
- **Font regularity** — word-height variance and character-spacing deviation detect mismatched fonts common in reprinted fakes.
- **Licence / registration code** — presence and format validated against expected patterns.

**Catches:** Expired medicine sold as current, batch numbers on label that don't match the QR code, fonts from inkjet reprinting with irregular character heights.

---

### Pillar 5 — Physical Tamper Detection 🔍

**What it checks:** Whether the blister cavities, carton seals, or foil has been physically opened and resealed (refill fraud — real box filled with counterfeit pills).

**How (OpenCV morphological analysis):**
1. The packaging image is converted to greyscale.
2. A **27×27 ellipse morphological Black-Hat** operation is applied — this highlights dark spots or valleys relative to their local neighbourhood, isolating blister cavity depressions, punctures, and seal tears.
3. Result is thresholded at intensity 85, then **eroded** with a 5×5 kernel to eliminate thin printed text edges and QR code finder squares (which would otherwise cause false positives).
4. **Connected-component analysis** isolates candidate anomaly regions.
5. Each region is filtered by a **diagonal gradient energy ratio** — genuine print defects are axis-aligned; tears and punctures have strong diagonal gradient components (≥ 0.20).
6. If a reference packaging template was enrolled, pixel-level **difference image analysis** is also run to catch resealing marks invisible to morphology alone.

**Catches:** Needle puncture holes, foil peeling marks, resealed blister pockets, re-glued carton flaps.

---

## Verdict Codes

| Code | Colour | Meaning | Pharmacist Action |
|------|--------|---------|-------------------|
| `GENUINE` | 🟢 Green | All enabled checks pass with high confidence | Safe to dispense |
| `PARTIAL_VERIFIED` | 🔵 Blue | Most checks pass; some hardware unavailable (e.g. no UV on dev machine) | Dispense with awareness |
| `EXPIRED` | 🟠 Amber | Genuine packaging but past expiry date | Do not dispense; quarantine |
| `RECALLED` | 🟠 Amber | Batch found in recall database | Do not dispense; report |
| `MISMATCH_FRAUD` | 🔴 Red | Label batch ≠ QR batch, or registry mismatch | Quarantine; alert authority |
| `TAMPERED` | 🔴 Red | Physical packaging integrity compromised | Quarantine; alert authority |
| `COUNTERFEIT` | 🔴 Red | Multiple pillars fail; likely fake | Quarantine; alert authority |

**Decision priority chain (highest wins):**
`TAMPERED` > `MISMATCH_FRAUD` > `RECALLED` > `EXPIRED` > `COUNTERFEIT` > `PARTIAL_VERIFIED` > `GENUINE`

---

## Hardware

### Core Platform

| Component | Model | Role |
|-----------|-------|------|
| SBC | **Raspberry Pi 5 (8 GB RAM)** | Main compute |
| Camera | **Raspberry Pi Camera Module 3 Wide** | CSI ribbon, 12 MP, wide FOV |
| Display | **Waveshare 3.5" Type C (480×320)** | SPI-driven touchscreen |
| Power | USB-C PD 5 V / 5 A | External supply |

### Sensors

| Sensor | Model | Interface | Measures |
|--------|-------|-----------|---------|
| UV | **GUVA-S12SD** | Analog → MCP3008 CH0 (SPI) | UV index / fluorescence strength |
| Distance | **HC-SR04** | GPIO TRIG/ECHO (5 V + voltage divider) | Medicine-in-bay detection (cm) |
| IR Obstacle | **FC-51** | Digital GPIO active-LOW (3.3 V) | Secondary presence trigger |
| Turbidity | **DFRobot SEN0189** | Analog → MCP3008 CH1 (SPI) | Scan chamber contamination (NTU) |
| ADC | **MCP3008** | SPI0 CE0 (GPIO 8) | 10-bit, 8-channel analog converter |

> **Why a turbidity sensor?**
> The scan bay is an enclosed optical chamber. Dust accumulation or liquid spills scatter light and corrupt every image-based check. The SEN0189 monitors chamber clarity before each scan and warns the operator if the optical path is contaminated.

> **⚠️ RPi 5 is 3.3 V GPIO only.**
> HC-SR04 ECHO outputs 5 V. A 1 kΩ / 2 kΩ resistor voltage divider is mandatory between ECHO and the GPIO input pin.

---

## Software Architecture

```
┌─────────────────────────────────────────────────────┐
│                   Medcheck Pi.py                    │
│          PyQt6 UI · 9 screens · 480×320             │
│   CameraThread  AIDetectionThread  VoiceThread      │
│   DatabaseManager  NetworkManager  PDFExporter      │
│   TouchCalibrationWidget  CircularConfidenceGauge   │
└──────────────┬──────────────────────┬───────────────┘
               │                      │
               ▼                      ▼
┌──────────────────────┐  ┌──────────────────────────┐
│  verification_engine │  │      hardware_hal.py      │
│                      │  │                           │
│  CivicVerification   │  │  MedCheckHAL (facade)     │
│    Engine            │  │  ├─ GUVAS12SDUVSensor     │
│  ├─ BatchQRValidator │  │  ├─ HCSR04DistanceSensor  │
│  ├─ CovertUVSensor   │  │  ├─ FC51IRSensor          │
│  ├─ PackagingInspect │  │  ├─ SEN0189Turbidity      │
│  ├─ TypographyOCR    │  │  └─ MCP3008ADC            │
│  ├─ TamperDetector   │  │                           │
│  └─ DrugRegistry     │  │  Factory functions +      │
│       (SQLite)       │  │  Graceful stubs           │
└──────────────────────┘  └──────────────────────────┘
               │
               ▼
┌──────────────────────┐  ┌──────────────────────────┐
│      config.py       │  │       settings.py         │
│  GPIO pins, paths,   │  │  QSettings AppSettings    │
│  sensor models,      │  │  Roboflow key, backend,   │
│  thresholds          │  │  per-pillar toggles       │
└──────────────────────┘  └──────────────────────────┘
```

### Key Design Principles

- **Zero simulations.** Every check uses real hardware, real computer vision, or real registry data. If a hardware component is absent, the pillar is honestly marked `UNVERIFIED` — never silently passed.
- **Hardware Abstraction Layer.** Swapping a sensor model = changing one environment variable and providing a new driver class. The UI, engine, and config never change.
- **Graceful degradation.** The full application runs on a Windows/macOS/Linux dev machine with no GPIO, SPI, or camera — all hardware layers fall back to stubs transparently.
- **5-pillar independence.** Each pillar runs in its own function; the engine collects results regardless of which others fail.

---

## File Structure

```
medcheck-pi/
├── Medcheck Pi.py          # Main application — PyQt6 UI + all threads
├── verification_engine.py  # 5-pillar verification engine (1,786 lines)
├── hardware_hal.py         # Hardware Abstraction Layer — sensor drivers
├── config.py               # Hardware pins, sensor models, thresholds
├── settings.py             # QSettings-backed runtime configuration
├── requirements.txt        # Python packages (dev + Pi common)
├── requirements_pi.txt     # Pi-only extras (picamera2, spidev, gpiozero…)
├── SETUP.md                # Wiring guide, GPIO map, touchscreen setup
├── README.md               # This file
├── Counterfeit_medicine_detector.db   # SQLite database (auto-created)
└── reference_templates/    # Enrolled authentic packaging images
```

---

## Getting Started (Dev Machine)

Works on **Windows, macOS, Linux**. All hardware sensors degrade to no-op stubs automatically.

### Prerequisites

- Python 3.10 or newer
- A webcam (or packaging images to load from file)

### Install

```bash
git clone https://github.com/your-org/medcheck-pi.git
cd medcheck-pi
pip install -r requirements.txt
```

### Run

```bash
python "Medcheck Pi.py"
```

The app opens in a 480×320 window. Use **📂 Image** to load a packaging photo from disk and tap **▶ START 5-POINT SCAN** to verify it.

### Optional: Roboflow Packaging AI

```bash
export ROBOFLOW_API_KEY="your_key_here"
export ROBOFLOW_WORKSPACE="your-workspace"
export ROBOFLOW_MODEL="project-name/1"
python "Medcheck Pi.py"
# Then set Backend to "roboflow" in Settings
```

---

## Getting Started (Raspberry Pi 5)

### 1. Flash OS

Flash **Raspberry Pi OS Bookworm (64-bit)** using Raspberry Pi Imager.

### 2. Enable Interfaces

```bash
sudo raspi-config
# Interface Options → SPI → Enable
# Interface Options → I2C → Enable (optional)
# Interface Options → Camera → Enable
sudo reboot
```

### 3. Install Waveshare 3.5" Touchscreen Driver

```bash
git clone https://github.com/waveshare/LCD-show.git
cd LCD-show && chmod +x LCD35C-show
./LCD35C-show 90    # landscape orientation
# Pi reboots into the touchscreen display
```

### 4. Install MedCheck Pi

```bash
cd ~
git clone https://github.com/your-org/medcheck-pi.git
cd medcheck-pi
python3 -m venv venv --system-site-packages
source venv/bin/activate
pip install -r requirements.txt
pip install -r requirements_pi.txt
```

### 5. Configure Display

Add to `/etc/environment`:
```bash
QT_QPA_PLATFORM=linuxfb:fb=/dev/fb0
QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=/dev/input/event0
```

### 6. Run

```bash
source ~/medcheck-pi/venv/bin/activate
python "Medcheck Pi.py"
```

To start automatically on boot, add to `/etc/rc.local` before `exit 0`:
```bash
su pi -c "cd /home/pi/medcheck-pi && source venv/bin/activate && python 'Medcheck Pi.py' &"
```

---

## Configuration & Environment Variables

All settings can be set as environment variables **or** entered in the in-app Settings screen.

| Variable | Default | Description |
|----------|---------|-------------|
| `ROBOFLOW_API_KEY` | _(empty)_ | Roboflow cloud API key for packaging AI |
| `ROBOFLOW_WORKSPACE` | _(empty)_ | Roboflow workspace slug |
| `ROBOFLOW_MODEL` | _(empty)_ | Model ID (`project/version`) |
| `ROBOFLOW_WORKFLOW_ID` | _(empty)_ | Roboflow Workflow pipeline ID |
| `YOLO_MODEL_PATH` | _(empty)_ | Path to local `.pt` or `.onnx` YOLO model |
| `CIVIC_SYNC_ENDPOINT` | _(empty)_ | HTTPS webhook URL for counterfeit reports |
| `LORA_SERIAL_PORT` | _(empty)_ | Serial port for LoRa radio alerts (e.g. `/dev/ttyUSB0`) |
| `SENSOR_ADC_MODEL` | `MCP3008` | ADC chip model |
| `SENSOR_UV_MODEL` | `GUVA-S12SD` | UV sensor model |
| `SENSOR_DISTANCE_MODEL` | `HC-SR04` | Distance sensor model |
| `SENSOR_IR_MODEL` | `FC-51` | IR presence sensor model |
| `SENSOR_TURBIDITY_MODEL` | `SEN0189` | Turbidity sensor model |
| `ADC_SPI_BUS` | `0` | SPI bus for MCP3008 |
| `ADC_SPI_DEVICE` | `0` | SPI CE pin (0 = GPIO 8) |
| `ADC_VREF_UV` | `3.3` | ADC reference voltage for UV sensor domain |
| `ADC_VREF_TURBIDITY` | `5.0` | ADC reference voltage for turbidity sensor domain |
| `ADC_UV_CHANNEL` | `0` | MCP3008 channel for GUVA-S12SD |
| `ADC_TURBIDITY_CHANNEL` | `1` | MCP3008 channel for SEN0189 |
| `HC_SR04_TRIGGER_PIN` | `17` | HC-SR04 TRIG GPIO (BCM) |
| `HC_SR04_ECHO_PIN` | `27` | HC-SR04 ECHO GPIO (BCM, via voltage divider) |
| `IR_SENSOR_PIN` | `22` | FC-51 OUT GPIO (BCM) |

---

## Screens & UI

The app is a 9-screen `QStackedWidget` designed for the 480×320 Waveshare touchscreen. All screens work via finger touch.

| # | Screen | Purpose |
|---|--------|---------|
| 0 | **Main Scanner** | Live camera preview, 5-pillar check badges, Scan button, UV pair capture |
| 1 | **Results** | Verdict banner, confidence gauge, per-pillar score breakdown, annotated photo |
| 2 | **Batch Scan** | Queue multiple images; sequential auto-scan with per-item results |
| 3 | **Settings** | AI backend, Roboflow key, pillar toggles, theme, live sensor status panel |
| 4 | **History** | SQLite-backed scan log with feedback ratings; CSV export |
| 5 | **Calibration** | 5-point touchscreen offset calibration |
| 6 | **Educational** | How each pillar works; pharmacist training guide |
| 7 | **Statistics** | Scan counts, verdict distribution, daily trends |
| 8 | **Registry** | Drug batch CRUD, reference template enrollment, CSV import |

### Auto-Scan (Raspberry Pi only)

When the HC-SR04 distance sensor detects an object within 15 cm of the scan bay **or** the FC-51 IR sensor triggers, the application fires a scan automatically — no button press needed. The trigger re-arms after each scan completes.

---

## Batch Scanning

The Batch Scan screen (screen 2) supports scanning a folder of pre-captured images in sequence:

1. Tap **📁 Select Folder** — choose a directory of `.jpg`/`.png`/`.bmp` packaging images.
2. Each image is processed through all five pillars automatically.
3. Results scroll into a summary panel with colour-coded verdict lines.
4. Tap **💾 Export CSV** to save the full batch report.

Useful for: post-import pharmaceutical warehouse audits, batch lot acceptance testing.

---

## Registry & Reference Templates

### Drug Batch Registry

The SQLite registry (`Counterfeit_medicine_detector.db`) stores known-legitimate batch records:

| Field | Description |
|-------|-------------|
| GTIN | 14-digit GS1 Global Trade Item Number |
| Brand Name | Product name |
| Batch / Lot No | Manufacturer batch identifier |
| Manufacture Date | `YYYY-MM-DD` |
| Expiry Date | `YYYY-MM-DD` |
| Status | `ACTIVE`, `RECALLED`, `EXPIRED` |
| Manufacturer | Manufacturer name |

Records can be added via:
- **Registry screen** → manual entry form
- **Registry screen** → CSV import (columns: `gtin,brand_name,batch_no,manufacturer,mfg_date,exp_date,status`)
- Python API: `engine.registry.upsert_batch(...)`

### Reference Templates

Authentic packaging images can be enrolled as reference templates. The Packaging Inspection pillar and Tamper Detection pillar use these for pixel-level comparison.

To enrol a template:
1. Place a confirmed-genuine package in the scanner.
2. Main screen → **📸 Capture** → **Save as Reference Template**.

Templates are stored in `reference_templates/` and indexed in the SQLite database.

---

## Civic Reporting & Alerts

When a scan returns `COUNTERFEIT`, `TAMPERED`, or `MISMATCH_FRAUD`, MedCheck Pi can automatically notify external systems:

### HTTPS Webhook

Set `CIVIC_SYNC_ENDPOINT` to any HTTPS endpoint. MedCheck Pi sends a JSON POST:

```json
{
  "timestamp": "2026-11-28T14:30:00",
  "verdict": "COUNTERFEIT",
  "confidence": 0.91,
  "batch_id": "LOT20241231",
  "gtin": "03574660000012",
  "pillars": { "qr": "FAIL", "uv": "FAIL", "pkg": "FAIL", "ocr": "PASS", "tamper": "PASS" },
  "pharmacy_id": "optional-identifier"
}
```

Compatible with: government drug authority reporting APIs, pharmacy chain management systems, any webhook-capable platform (Zapier, n8n, custom server).

### LoRa Radio Alert

For off-grid pharmacies with no internet, set `LORA_SERIAL_PORT` to the serial device of a connected LoRa module (e.g. RAK811, E22). A compact alert frame is transmitted over the LoRa network to a base station.

---

## Hardware Abstraction Layer

[`hardware_hal.py`](hardware_hal.py) implements a full swap-without-code-change sensor architecture.

### Swapping a Sensor

To replace the HC-SR04 with a waterproof **JSN-SR04T**:

1. Add a `JSNS04TDistanceSensor(DistanceSensorBase)` class in `hardware_hal.py`.
2. Add an `elif model_up == "JSNS04T":` branch in `create_distance_sensor()`.
3. Set the environment variable:
   ```bash
   export SENSOR_DISTANCE_MODEL=JSN-SR04T
   ```
4. No other files change.

### Abstract Interfaces

| ABC | Key Methods |
|-----|------------|
| `ADCBase` | `read_raw(ch)`, `read_voltage(ch)`, `read_normalized(ch)` |
| `UVSensorBase` | `read_uv_index()`, `read_voltage()` |
| `DistanceSensorBase` | `read_distance_cm()` |
| `IRSensorBase` | `read_presence() → bool` |
| `TurbiditySensorBase` | `read_ntu()`, `read_voltage()`, `is_clear(ntu_threshold)` |

All concrete drivers return `-1.0` / `False` when hardware is unavailable — never raising exceptions into the UI.

---

## Sensor Wiring Summary

> See [`SETUP.md`](SETUP.md) for the full wiring diagram with resistor values and Waveshare touchscreen driver installation.

### Quick Reference — GPIO (BCM, Raspberry Pi 5)

```
GPIO 17 → HC-SR04 TRIG (direct)
GPIO 27 → HC-SR04 ECHO (via 1kΩ/2kΩ voltage divider — REQUIRED)
GPIO 22 → FC-51 OUT    (direct, 3.3 V supply)
GPIO 18 → Buzzer PWM
GPIO 23 → UV LED       (via MOSFET/relay driver)
GPIO 24 → White LED    (via MOSFET/relay driver)
GPIO  8 → MCP3008 CS   (SPI0 CE0)
GPIO  9 → MCP3008 DOUT (SPI0 MISO)
GPIO 10 → MCP3008 DIN  (SPI0 MOSI)
GPIO 11 → MCP3008 CLK  (SPI0 SCLK)
MCP3008 CH0 → GUVA-S12SD SIG  (3.3 V rail)
MCP3008 CH1 → SEN0189 SIG     (5 V rail)
```

---

## AI Backend Options

The Packaging Inspection pillar (Pillar 3) supports four AI backends. Select in **Settings** or via code.

| Backend | Internet Required | GPU Required | Setup |
|---------|------------------|-------------|-------|
| `roboflow` | ✅ Yes | ❌ No | Set `ROBOFLOW_API_KEY` + `ROBOFLOW_MODEL` |
| `roboflow_workflow` | ✅ Yes | ❌ No | Set above + `ROBOFLOW_WORKFLOW_ID` |
| `yolo` | ❌ No | Optional | Set `YOLO_MODEL_PATH` to `.pt`/`.onnx` |
| `local_cv` | ❌ No | ❌ No | Default; uses ORB + HSV — no training needed |

For best accuracy, train a Roboflow or YOLO model on images of genuine vs. counterfeit packaging from your specific drug category. The `local_cv` backend works well when reference templates are enrolled.

---

## PDF Certificate Export

After a successful scan, tap **📄 Export PDF** on the Results screen. MedCheck Pi generates a ReportLab-rendered PDF certificate containing:

- Scan timestamp and unique scan ID
- Medicine name, batch number, GTIN
- Overall verdict banner with colour coding
- Per-pillar score table (score, verdict, evidence text)
- Annotated scan photograph with detection bounding boxes
- Pharmacist guidance text
- Digital hash of the scan record for auditability

Certificates are suitable for insurance records, regulatory submissions, or pharmacy audit trails.

---

## Threat Model & Security

| Threat | MedCheck Pi Response |
|--------|---------------------|
| Forged QR code with wrong check digit | GS1 Mod-10 cryptographic validation fails immediately |
| Genuine QR code on fake packaging | UV + packaging inspection + tamper detection catches physical discrepancies |
| Copied QR code from genuine medicine | Batch registry cross-reference; OCR batch vs. QR batch mismatch detection |
| Genuine packaging refilled with fake pills | Physical tamper detection catches foil puncture / resealing marks |
| Package with no UV security coating | UV pillar fails; overall verdict COUNTERFEIT |
| Recalled batch presented as current | Registry status check returns RECALLED before any other verdict |
| Expired medicine sold as current | OCR expiry date checked against system clock |
| Optical sensor contamination | Turbidity sensor blocks scan and warns operator; prevents false GENUINE verdicts |

**What it cannot detect (current version):**
- API-level supply chain data (not integrated with manufacturer serialisation systems)
- Internal pill composition (requires spectroscopy — hardware extension possible)
- Perfect replicas that pass all five optical/digital checks (extremely resource-intensive to produce)

---

## Known Limitations

- **Raspberry Pi 5 GPIO is 3.3 V only.** HC-SR04 (5 V echo) and SEN0189 (5 V supply) require appropriate level-shifting or voltage dividers — see `SETUP.md`.
- **A single MCP3008 with shared VREF** means either the UV sensor or the turbidity sensor operates at the wrong reference voltage. Use two separate MCP3008 chips (one per voltage domain) for maximum accuracy, or accept the VREF mismatch and re-calibrate.
- **UV pillar accuracy** depends on camera spectral response. The Camera Module 3 has a UV-blocking IR filter that also attenuates 365 nm — a camera with UV filter removed improves sensitivity significantly.
- **OCR accuracy** depends on print quality and resolution. At 480×320 preview resolution, text smaller than 6 pt may not be reliably extracted. Capture at full camera resolution for OCR.
- **Tamper detection** can produce false positives on heavily textured or foil-embossed packaging if no reference template is enrolled. Enrol a reference template for each packaging design for best results.
- **Dev machine mode** (Windows/macOS): all physical sensors are stubs; camera falls back to webcam or image file. The five-pillar engine still runs fully against loaded images.

---

## Contributing

1. Fork the repository and create a feature branch.
2. Run the integration test before submitting a PR:
   ```bash
   cd medcheck-pi
   python -m py_compile "Medcheck Pi.py" verification_engine.py hardware_hal.py config.py settings.py
   ```
3. **No simulations.** Every code path in `verification_engine.py` must use real hardware, real APIs, or real computer vision. Stubs are only permitted in `hardware_hal.py` graceful-degradation fallbacks.
4. **HAL architecture.** New sensors must follow the ABC pattern in `hardware_hal.py` and be selectable via environment variable.
5. **480×320 constraint.** All new UI screens must render without clipping or horizontal scrolling on the 3.5-inch touchscreen.

---

## License

MIT License — see `LICENSE` file.

---

*MedCheck Pi is an open-source civic technology project. It is designed to assist trained pharmacists — not to replace professional pharmaceutical inspection. Always follow local regulatory requirements for medicine dispensing.*
