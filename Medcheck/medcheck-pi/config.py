#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Medcheck Pi - Configuration & Hardware Pin Definitions
Civic-grade Counterfeit Medicine Detector for Raspberry Pi 5
"""

import os

# =============================================================================
# Roboflow Cloud, Workflows & Local AI Configuration
# =============================================================================
# The API key should be supplied via the environment variable ROBOFLOW_API_KEY
# (or entered via the Settings UI, stored in QSettings).
ROBOFLOW_API_KEY = os.getenv("X5qY1g6CpTt8mWzA8zfS", "").strip()

# Roboflow Workspace slug (required for Workflows API, optional if embedded in model ID)
ROBOFLOW_WORKSPACE = os.getenv("ROBOFLOW_WORKSPACE", "").strip()

# Roboflow model identifier (format: workspace/project/version or project/version)
ROBOFLOW_MODEL = os.getenv("ROBOFLOW_MODEL", "").strip()

# Roboflow Workflow ID (from Roboflow Workflows "Deploy" panel)
ROBOFLOW_WORKFLOW_ID = os.getenv("ROBOFLOW_WORKFLOW_ID", "").strip()

# Confidence threshold for Roboflow / YOLO packaging & tamper inferences (0-100)
ROBOFLOW_CONFIDENCE_THRESHOLD = int(os.getenv("ROBOFLOW_CONFIDENCE_THRESHOLD", "45"))

# Local YOLO (.pt / .onnx) weights file path
YOLO_MODEL_PATH = os.getenv("YOLO_MODEL_PATH", "").strip()

# =============================================================================
# Civic Reporting / External APIs (Free / Configurable)
# =============================================================================
CIVIC_SYNC_ENDPOINT = os.getenv("CIVIC_SYNC_ENDPOINT", "").strip()
LORA_SERIAL_PORT = os.getenv("LORA_SERIAL_PORT", "").strip()
OPENFDA_API_URL = "https://api.fda.gov/drug/ndc.json"

# =============================================================================
# Network Control Dashboard (O = Original, C = Counterfeit)
# =============================================================================
DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))

# =============================================================================
# Google Gemini Vision OCR Configuration
# =============================================================================
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

# =============================================================================
# Hardware GPIO Pins (Raspberry Pi 5 / BCM Mode)
# =============================================================================
BUZZER_PIN = 18            # Piezo buzzer for audio feedback
UV_LED_PIN = 23            # High-intensity 365nm calibrated UV illuminator
WHITE_LED_PIN = 24         # Controlled diffuse white inspection LED
OPTICAL_TRIGGER_PIN = 25   # Optional optical proximity sensor (auto-scan on slide-in)

# Screen resolution (Waveshare 3.5" Type-C for RPi 5, SPI-driven, 480x320)
SCREEN_WIDTH = 480
SCREEN_HEIGHT = 320

# =============================================================================
# Hardware Abstraction Layer -- Sensor Model Selection
# =============================================================================
# Change the env-var or the default string to swap a sensor without code edits.

# UV sensor: GUVA-S12SD (analog, 3.3V supply, MCP3008 CH0)
# Alternative: "VEML6070" (I2C) -- add its driver to hardware_hal.py first
SENSOR_UV_MODEL = os.getenv("SENSOR_UV_MODEL", "GUVA-S12SD")

# Ultrasonic distance sensor: HC-SR04 (GPIO trigger/echo, 5V + voltage divider)
# Alternative: "US-100" (UART), "JSN-SR04T" (UART waterproof)
SENSOR_DISTANCE_MODEL = os.getenv("SENSOR_DISTANCE_MODEL", "HC-SR04")

# IR presence sensor: FC-51 (digital GPIO active-LOW, 3.3V supply)
# Alternative: "TCRT5000" (same digital GPIO protocol)
SENSOR_IR_MODEL = os.getenv("SENSOR_IR_MODEL", "FC-51")

# Turbidity sensor: DFRobot SEN0189 (analog 5V, MCP3008 CH1)
# Alternative: "SEN0554" (I2C) -- add its driver to hardware_hal.py first
SENSOR_TURBIDITY_MODEL = os.getenv("SENSOR_TURBIDITY_MODEL", "SEN0189")

# ADC chip for all analog sensors: MCP3008 (SPI, 10-bit, 8-channel)
# Alternative: "ADS1115" (I2C, 16-bit, 4-channel) -- add driver if needed
SENSOR_ADC_MODEL = os.getenv("SENSOR_ADC_MODEL", "MCP3008")

# =============================================================================
# ADC (MCP3008) SPI Configuration
# =============================================================================
ADC_SPI_BUS    = int(os.getenv("ADC_SPI_BUS",    "0"))  # /dev/spidev0.x
ADC_SPI_DEVICE = int(os.getenv("ADC_SPI_DEVICE", "0"))  # CE0 (GPIO 8, pin 24)

# Reference voltages for each analog domain
# GUVA-S12SD: 3.3V supply -> VREF = 3.3V
ADC_VREF_UV         = float(os.getenv("ADC_VREF_UV",         "3.3"))
# SEN0189: 5V supply -> VREF = 5.0V (MCP3008 VDD/VREF tied to 5V)
ADC_VREF_TURBIDITY  = float(os.getenv("ADC_VREF_TURBIDITY",  "5.0"))

# MCP3008 channel assignments
ADC_UV_CHANNEL         = int(os.getenv("ADC_UV_CHANNEL",         "0"))  # CH0
ADC_TURBIDITY_CHANNEL  = int(os.getenv("ADC_TURBIDITY_CHANNEL",  "1"))  # CH1

# =============================================================================
# GPIO Pin Assignments (BCM numbering, Raspberry Pi 5)
# =============================================================================
# HC-SR04 Ultrasonic (5V; ECHO needs 1kOhm/2kOhm voltage divider on RPi 5)
HC_SR04_TRIGGER_PIN = int(os.getenv("HC_SR04_TRIGGER_PIN", "17"))  # GPIO 17, pin 11
HC_SR04_ECHO_PIN    = int(os.getenv("HC_SR04_ECHO_PIN",    "27"))  # GPIO 27, pin 13

# FC-51 IR Obstacle Sensor (3.3V supply; OUT = LOW when object detected)
IR_SENSOR_PIN = int(os.getenv("IR_SENSOR_PIN", "22"))  # GPIO 22, pin 15

# Storage paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "Counterfeit_medicine_detector.db")
REFERENCE_TEMPLATES_DIR = os.path.join(BASE_DIR, "reference_templates")

# =============================================================================
# Five Essential Verification Thresholds & Parameters
# =============================================================================
# 1. Batch QR Validation
GS1_STRICT_VALIDATION = True

# 2. Covert UV Luminescence Sensing
UV_LUMINESCENCE_MIN_THRESHOLD = 0.28   # Normalized differential / peak emission index (0.0 - 1.0)
UV_FLASH_DURATION_MS = 250             # Milliseconds of calibrated 365nm UV excitation burst

# 3. Packaging Image Inspection
PACKAGING_TEXTURE_MIN_SCORE = 0.62     # Composite sharpness, texture & template match score
LOGO_CLARITY_MIN_SCORE = 0.60

# 4. Automated Label & Typography OCR
OCR_CROSS_CHECK_BATCH = True           # Cross-reference OCR printed batch with decoded QR

# 5. Physical Tamper Detection
TAMPER_BLISTER_SENSITIVITY = 0.75      # Detection sensitivity for punctured/crushed cavities
TAMPER_SEAL_SENSITIVITY = 0.75         # Detection sensitivity for broken/torn packaging seals
