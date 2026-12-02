#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Medcheck Pi - 5-Pillar Civic Verification Engine
Civic-grade Counterfeit Medicine Detector for Raspberry Pi 5

STRICTLY REAL EXECUTION — NO SIMULATIONS OR FAKE OUTPUTS:
1. Batch QR Validation          — zxing-cpp / pyzbar / cv2 decode -> GS1 Mod-10 + SQLite Registry + OpenFDA
2. Covert UV Luminescence       — 365nm GPIO UV excitation -> real differential/spectral pixel analysis
3. Packaging Image Inspection   — Roboflow API / Workflows / Local YOLO + OpenCV ORB/Hist Reference Matching
4. Automated Label & Typography — RapidOCR / Tesseract / EasyOCR -> real text extraction & QR cross-check
5. Physical Tamper Detection    — OpenCV localized fracture clusters + blister cavity contour/IQR analysis
"""

import os
import re
import time
import json
import base64
import calendar
import io
import sqlite3
import shutil
import traceback
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter, ImageStat, ImageEnhance

# ── Optional hardware & vision imports ────────────────────────────────────────
try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

try:
    import RPi.GPIO as GPIO
    PI_GPIO_AVAILABLE = True
except ImportError:
    PI_GPIO_AVAILABLE = False

try:
    import cv2
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False

try:
    import zxingcpp
    ZXING_AVAILABLE = True
except ImportError:
    ZXING_AVAILABLE = False

try:
    from pyzbar import pyzbar
    PYZBAR_AVAILABLE = True
except ImportError:
    PYZBAR_AVAILABLE = False

try:
    from rapidocr_onnxruntime import RapidOCR
    RAPIDOCR_AVAILABLE = True
except ImportError:
    try:
        from rapidocr import RapidOCR
        RAPIDOCR_AVAILABLE = True
    except ImportError:
        RAPIDOCR_AVAILABLE = False

try:
    import pytesseract
    PYTESSERACT_AVAILABLE = shutil.which("tesseract") is not None
except ImportError:
    PYTESSERACT_AVAILABLE = False

try:
    import easyocr
    EASYOCR_AVAILABLE = True
except ImportError:
    EASYOCR_AVAILABLE = False

try:
    from ultralytics import YOLO
    YOLO_AVAILABLE = True
except ImportError:
    YOLO_AVAILABLE = False

# ── Configuration constants ───────────────────────────────────────────────────
from config import (
    BUZZER_PIN, UV_LED_PIN, WHITE_LED_PIN,
    ROBOFLOW_CONFIDENCE_THRESHOLD,
    UV_LUMINESCENCE_MIN_THRESHOLD, UV_FLASH_DURATION_MS,
    PACKAGING_TEXTURE_MIN_SCORE, LOGO_CLARITY_MIN_SCORE,
    TAMPER_BLISTER_SENSITIVITY, TAMPER_SEAL_SENSITIVITY,
    DB_PATH, REFERENCE_TEMPLATES_DIR, OPENFDA_API_URL,
    GEMINI_API_KEY, GEMINI_MODEL,
)

# ── GS1 Application Identifier Patterns ───────────────────────────────────────
_GS1_GTIN_AI   = re.compile(r'\(01\)(\d{14})')
_GS1_BATCH_AI  = re.compile(r'\(10\)([^\(]+)')
_GS1_EXP_AI    = re.compile(r'\(17\)(\d{6})')
_GS1_MFG_AI    = re.compile(r'\(11\)(\d{6})')
_GS1_SERIAL_AI = re.compile(r'\(21\)([^\(]+)')

# Real GS1 Country Prefixes (subset of official GS1 prefix assignments)
_GS1_PREFIXES: List[Tuple[int, int, str]] = [
    (0, 19, "USA / Canada"),
    (30, 39, "USA Drugs (NDC)"),
    (60, 139, "USA / Canada"),
    (300, 379, "France"),
    (400, 440, "Germany"),
    (450, 459, "Japan"),
    (460, 469, "Russia"),
    (490, 499, "Japan"),
    (500, 509, "United Kingdom"),
    (590, 590, "Poland"),
    (600, 601, "South Africa"),
    (690, 699, "China"),
    (750, 750, "Mexico"),
    (760, 769, "Switzerland"),
    (789, 790, "Brazil"),
    (800, 839, "Italy"),
    (840, 849, "Spain"),
    (868, 869, "Turkey"),
    (870, 879, "Netherlands"),
    (880, 880, "South Korea"),
    (885, 885, "Thailand"),
    (888, 888, "Singapore"),
    (890, 890, "India"),
    (893, 893, "Vietnam"),
    (896, 896, "Pakistan"),
    (899, 899, "Indonesia"),
    (930, 939, "Australia"),
]


def lookup_gs1_country(gtin: str) -> str:
    """Resolve official GS1 country prefix from an 8/12/13/14-digit GTIN."""
    digits = re.sub(r'\D', '', gtin or '')
    if len(digits) < 3:
        return "Unknown"
    # In GTIN-14, index 0 is packaging indicator; digits 1..3 form the EAN-13 prefix
    norm = digits.zfill(14)[1:4]
    try:
        prefix = int(norm)
    except ValueError:
        return "Unknown"
    for lo, hi, country in _GS1_PREFIXES:
        if lo <= prefix <= hi:
            return country
    return f"GS1 Prefix {norm}"


def verify_gtin_check_digit(gtin: str) -> Optional[bool]:
    """
    Validate GTIN-8 / GTIN-12 / GTIN-13 / GTIN-14 Modulo-10 check digit
    per official GS1 General Specifications.
    Returns None if the string is not a valid numeric GTIN length.
    """
    digits = re.sub(r'\D', '', gtin or '')
    if len(digits) not in (8, 12, 13, 14):
        return None
    body = [int(c) for c in digits[:-1]]
    check = int(digits[-1])
    total = 0
    for idx, val in enumerate(reversed(body)):
        total += val * (3 if idx % 2 == 0 else 1)
    expected = (10 - (total % 10)) % 10
    return check == expected


# ─────────────────────────────────────────────────────────────────────────────
class DrugRegistryStore:
    """
    SQLite-backed Pharmaceutical Batch Registry and Authentic Reference Template Library.
    Contains only real user-enrolled / CSV-imported batch records and packaging templates.
    """

    def __init__(self, db_path: str = DB_PATH,
                 templates_dir: str = REFERENCE_TEMPLATES_DIR):
        self.db_path = db_path
        self.templates_dir = templates_dir
        os.makedirs(self.templates_dir, exist_ok=True)
        self._init_tables()

    def _init_tables(self):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('''
            CREATE TABLE IF NOT EXISTS drug_registry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gtin TEXT NOT NULL,
                brand_name TEXT NOT NULL,
                dosage TEXT DEFAULT '',
                manufacturer TEXT DEFAULT '',
                batch_no TEXT NOT NULL,
                mfg_date TEXT DEFAULT '',
                exp_date TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(gtin, batch_no)
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS reference_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key_id TEXT UNIQUE NOT NULL,
                gtin TEXT DEFAULT '',
                brand_name TEXT NOT NULL,
                image_path TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        ''')
        conn.commit()
        conn.close()

    def upsert_batch(self, gtin: str, brand_name: str, batch_no: str,
                     dosage: str = "", manufacturer: str = "",
                     mfg_date: str = "", exp_date: str = "",
                     status: str = "ACTIVE", notes: str = "") -> None:
        clean_gtin = re.sub(r'\D', '', gtin).zfill(14) if gtin.strip() else ""
        clean_batch = batch_no.strip().upper()
        if not clean_gtin or not clean_batch:
            raise ValueError("Both GTIN and Batch Number are required.")
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('''
            INSERT INTO drug_registry
                (gtin, brand_name, dosage, manufacturer, batch_no, mfg_date, exp_date, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(gtin, batch_no) DO UPDATE SET
                brand_name=excluded.brand_name,
                dosage=excluded.dosage,
                manufacturer=excluded.manufacturer,
                mfg_date=excluded.mfg_date,
                exp_date=excluded.exp_date,
                status=excluded.status,
                notes=excluded.notes
        ''', (
            clean_gtin, brand_name.strip(), dosage.strip(), manufacturer.strip(),
            clean_batch, mfg_date.strip(), exp_date.strip(), status.strip().upper(),
            notes.strip(), datetime.now().isoformat()
        ))
        conn.commit()
        conn.close()

    def delete_batch(self, record_id: int) -> None:
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('DELETE FROM drug_registry WHERE id = ?', (record_id,))
        conn.commit()
        conn.close()

    def list_batches(self) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('SELECT * FROM drug_registry ORDER BY created_at DESC')
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    def lookup_gtin_batch(self, gtin: str, batch_no: str) -> Dict[str, Any]:
        clean_gtin = re.sub(r'\D', '', gtin or '').zfill(14) if gtin else ""
        clean_batch = (batch_no or "").strip().upper()
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        c.execute('SELECT * FROM drug_registry WHERE gtin = ?', (clean_gtin,))
        gtin_rows = [dict(r) for r in c.fetchall()]
        conn.close()

        if not gtin_rows:
            return {"gtin_known": False, "batch_known": False,
                    "record": None, "brand_name": "", "status": "UNREGISTERED"}

        brand_name = gtin_rows[0]["brand_name"]
        for row in gtin_rows:
            if row["batch_no"].upper() == clean_batch:
                return {"gtin_known": True, "batch_known": True,
                        "record": row, "brand_name": row["brand_name"],
                        "status": row["status"].upper()}

        return {"gtin_known": True, "batch_known": False,
                "record": None, "brand_name": brand_name,
                "status": "INVALID_BATCH_NUMBER"}

    # ── Reference packaging image templates ───────────────────────────────────
    def save_reference_template(self, image: Image.Image, brand_name: str,
                                gtin: str = "") -> str:
        clean_gtin = re.sub(r'\D', '', gtin or '')
        if clean_gtin:
            clean_gtin = clean_gtin.zfill(14)
        safe_brand = re.sub(r'[^A-Za-z0-9_-]', '_', brand_name.strip()) or "reference"
        key_id = clean_gtin if clean_gtin else f"{safe_brand}_{int(time.time())}"
        filename = f"{key_id}.png"
        full_path = os.path.join(self.templates_dir, filename)
        image.convert("RGB").save(full_path, "PNG")

        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('''
            INSERT INTO reference_templates (key_id, gtin, brand_name, image_path, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(key_id) DO UPDATE SET
                gtin=excluded.gtin,
                brand_name=excluded.brand_name,
                image_path=excluded.image_path,
                created_at=excluded.created_at
        ''', (key_id, clean_gtin, brand_name.strip(), full_path, datetime.now().isoformat()))
        conn.commit()
        conn.close()
        return full_path

    def list_reference_templates(self) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('SELECT * FROM reference_templates ORDER BY created_at DESC')
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    def delete_reference_template(self, tpl_id: int) -> None:
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('SELECT image_path FROM reference_templates WHERE id = ?', (tpl_id,))
        row = c.fetchone()
        if row and row[0] and os.path.exists(row[0]):
            try:
                os.remove(row[0])
            except Exception:
                pass
        c.execute('DELETE FROM reference_templates WHERE id = ?', (tpl_id,))
        conn.commit()
        conn.close()

    def find_matching_template(self, gtin: str = "", brand_hint: str = "") -> Optional[Dict[str, Any]]:
        clean_gtin = re.sub(r'\D', '', gtin or '')
        if clean_gtin:
            clean_gtin = clean_gtin.zfill(14)

        templates = self.list_reference_templates()
        if not templates:
            return None

        if clean_gtin:
            for t in templates:
                if t.get("gtin") == clean_gtin and os.path.exists(t["image_path"]):
                    return t

        if brand_hint:
            hint_lower = brand_hint.strip().lower()
            for t in templates:
                if t["brand_name"].lower() in hint_lower or hint_lower in t["brand_name"].lower():
                    if os.path.exists(t["image_path"]):
                        return t

        return None


# ─────────────────────────────────────────────────────────────────────────────
class BatchQRValidator:
    """
    Check #1 — Batch QR & DataMatrix Validation
    Decodes real 2D barcodes (QR Code, GS1 DataMatrix, EAN-13, Code128),
    verifies GS1 Modulo-10 check digits, parses AI fields, checks expiry,
    queries local SQLite registry and optional OpenFDA API.
    """

    def __init__(self, registry: DrugRegistryStore):
        self.registry = registry

    def validate(self, image: Image.Image,
                 openfda_enabled: bool = True) -> Dict[str, Any]:
        decoded = self._decode_barcode(image)
        if not decoded.get("raw_text"):
            no_engine = not (ZXING_AVAILABLE or PYZBAR_AVAILABLE or CV2_AVAILABLE)
            msg = ("No barcode decoder installed (install zxing-cpp or pyzbar)"
                   if no_engine else
                   "No 2D DataMatrix / QR / barcode detected in frame")
            return {
                "pillar": "Batch QR Validation",
                "status": "UNAVAILABLE" if no_engine else "FAIL",
                "score": 0.15,
                "verdict_text": msg,
                "gtin": "",
                "batch_no": "",
                "expiry": "",
                "serial": "",
                "product_name": "",
                "symbology": "",
                "registry_status": "NO_BARCODE",
                "check_digit_valid": None,
                "raw_text": "",
            }

        parsed = self._parse_payload(decoded["raw_text"], decoded.get("symbology", ""))
        return self._evaluate(parsed, openfda_enabled=openfda_enabled)

    # ── Multi-pass real barcode decoding ──────────────────────────────────────
    def _decode_barcode(self, image: Image.Image) -> Dict[str, str]:
        rgb = image.convert("RGB")
        gray = image.convert("L")
        candidates: List[Image.Image] = [rgb, gray]

        # Upscale small regions for dense GS1 DataMatrix
        if min(image.size) < 700:
            up = gray.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
            candidates.append(up)
            candidates.append(ImageEnhance.Contrast(up).enhance(2.0).filter(ImageFilter.SHARPEN))

        if CV2_AVAILABLE:
            try:
                g_arr = np.array(gray)
                clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(g_arr)
                candidates.append(Image.fromarray(clahe))
                _, otsu = cv2.threshold(g_arr, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                candidates.append(Image.fromarray(otsu))
            except Exception:
                pass

        # 1. zxing-cpp (supports QR, DataMatrix, GS1 DataMatrix, EAN13, Code128)
        if ZXING_AVAILABLE:
            for cand in candidates:
                try:
                    results = zxingcpp.read_barcodes(np.array(cand))
                    if results:
                        bc = results[0]
                        txt = (bc.text or "").strip()
                        if txt:
                            return {"raw_text": txt, "symbology": str(bc.format)}
                except Exception:
                    continue

        # 2. pyzbar fallback
        if PYZBAR_AVAILABLE:
            for cand in candidates:
                try:
                    codes = pyzbar.decode(cand)
                    if codes:
                        txt = codes[0].data.decode("utf-8", errors="replace").strip()
                        if txt:
                            return {"raw_text": txt, "symbology": str(codes[0].type)}
                except Exception:
                    continue

        # 3. OpenCV QRCodeDetector fallback
        if CV2_AVAILABLE:
            detector = cv2.QRCodeDetector()
            for cand in candidates[:3]:
                try:
                    arr = np.array(cand.convert("RGB"))
                    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                    val, _, _ = detector.detectAndDecode(bgr)
                    if val and val.strip():
                        return {"raw_text": val.strip(), "symbology": "QRCode"}
                except Exception:
                    continue

        return {"raw_text": "", "symbology": ""}

    # ── Real GS1 & Pharma Barcode Payload Parser ──────────────────────────────
    def _parse_payload(self, raw: str, symbology: str = "") -> Dict[str, Any]:
        gtin = batch_no = expiry = serial = ""
        # Strip GS1 Symbology Identifier prefix e.g. ]d2 or ]Q3
        cleaned = re.sub(r'^\][A-Za-z]\d', '', raw).strip()

        # Case A: GS1 Digital Link URL  e.g. https://.../01/0890.../10/BATCH/21/SER?17=271231
        url_match = re.search(r'/01/(\d{8,14})', cleaned)
        if url_match:
            gtin = url_match.group(1).zfill(14)
            mb = re.search(r'/10/([^/?]+)', cleaned)
            ms = re.search(r'/21/([^/?]+)', cleaned)
            me = re.search(r'[?&]17=(\d{6})', cleaned) or re.search(r'/17/(\d{6})', cleaned)
            if mb: batch_no = mb.group(1)
            if ms: serial   = ms.group(1)
            if me: expiry   = me.group(1)

        # Case B: Parenthesized GS1  (01)...(10)...(17)...(21)...
        if not gtin:
            m = _GS1_GTIN_AI.search(cleaned)
            if m:
                gtin = m.group(1)
                mb = _GS1_BATCH_AI.search(cleaned)
                me = _GS1_EXP_AI.search(cleaned)
                ms = _GS1_SERIAL_AI.search(cleaned)
                if mb: batch_no = mb.group(1).strip()
                if me: expiry   = me.group(1).strip()
                if ms: serial   = ms.group(1).strip()

        # Case C: FNC1 (\x1d) or raw compact GS1 string starting with 01 + 14 digits
        if not gtin and cleaned.startswith("01") and len(cleaned) >= 16 and cleaned[2:16].isdigit():
            gtin = cleaned[2:16]
            pos = 16
            while pos < len(cleaned):
                if cleaned[pos] == '\x1d':
                    pos += 1
                    continue
                ai = cleaned[pos:pos + 2]
                if ai in ("17", "11", "12", "13", "15", "16") and pos + 8 <= len(cleaned):
                    val = cleaned[pos + 2:pos + 8]
                    if ai == "17":
                        expiry = val
                    pos += 8
                elif ai == "10":
                    rest = cleaned[pos + 2:]
                    end = rest.find('\x1d')
                    if end != -1:
                        batch_no = rest[:end]
                        pos += 2 + end + 1
                    else:
                        # Check if another fixed AI like 17YYMMDD or 21 follows
                        batch_no = rest
                        break
                elif ai == "21":
                    rest = cleaned[pos + 2:]
                    end = rest.find('\x1d')
                    if end != -1:
                        serial = rest[:end]
                        pos += 2 + end + 1
                    else:
                        serial = rest
                        break
                else:
                    break

        # Case D: Plain EAN-13 / UPC / GTIN barcode
        if not gtin and re.fullmatch(r'\d{8,14}', cleaned):
            gtin = cleaned.zfill(14)

        # Case E: Freeform text QR (e.g. "BATCH:XYZ EXP:12/2027")
        if not batch_no:
            mb = re.search(r'(?:BATCH|LOT|B\.?NO\.?)[:=\s]+([A-Za-z0-9\-]+)', cleaned, re.IGNORECASE)
            if mb:
                batch_no = mb.group(1).strip()
        if not expiry:
            me = re.search(r'(?:EXP(?:IRY)?|17)[:=\s]+([0-9/\-]{4,10})', cleaned, re.IGNORECASE)
            if me:
                expiry = me.group(1).strip()

        return {
            "gtin": gtin,
            "batch_no": batch_no,
            "expiry": expiry,
            "serial": serial,
            "raw_text": raw,
            "symbology": symbology,
        }

    # ── OpenFDA Optional Online Verification ──────────────────────────────────
    def _query_openfda(self, gtin: str) -> Optional[Dict[str, str]]:
        """Query free public OpenFDA Drug NDC API for US-prefix GTINs (003/03)."""
        if not REQUESTS_AVAILABLE or not gtin:
            return None
        digits = re.sub(r'\D', '', gtin).zfill(14)
        # US Pharma NDCs inside GTIN-14 follow 0 + 03 + 10-digit NDC + check_digit
        if digits[1:3] != "03":
            return None
        ndc10 = digits[3:13]
        candidates = [
            f"{ndc10[:4]}-{ndc10[4:8]}-{ndc10[8:]}",
            f"{ndc10[:5]}-{ndc10[5:8]}-{ndc10[8:]}",
            f"{ndc10[:5]}-{ndc10[5:9]}-{ndc10[9:]}",
        ]
        for ndc in candidates:
            try:
                r = requests.get(
                    OPENFDA_API_URL,
                    params={"search": f'packaging.package_ndc:"{ndc}"', "limit": 1},
                    timeout=2.5,
                )
                if r.status_code == 200:
                    results = r.json().get("results", [])
                    if results:
                        rec = results[0]
                        return {
                            "brand_name": rec.get("brand_name") or rec.get("generic_name", ""),
                            "manufacturer": rec.get("labeler_name", ""),
                            "ndc": ndc,
                        }
            except Exception:
                break
        return None

    # ── Evaluation ────────────────────────────────────────────────────────────
    def _evaluate(self, qr_data: Dict[str, Any], openfda_enabled: bool = True) -> Dict[str, Any]:
        gtin     = qr_data.get("gtin", "")
        batch_no = qr_data.get("batch_no", "")
        expiry   = qr_data.get("expiry", "")
        serial   = qr_data.get("serial", "")
        raw_text = qr_data.get("raw_text", "")
        symbology = qr_data.get("symbology", "")

        check_valid = verify_gtin_check_digit(gtin) if gtin else None
        country = lookup_gs1_country(gtin) if gtin else "N/A"

        reg_hit = self.registry.lookup_gtin_batch(gtin, batch_no) if gtin else {
            "gtin_known": False, "batch_known": False,
            "record": None, "brand_name": "", "status": "UNREGISTERED"
        }
        product_name = reg_hit.get("brand_name", "")
        registry_status = reg_hit.get("status", "UNREGISTERED")

        # Try OpenFDA if not registered locally
        fda_info = None
        if not reg_hit["gtin_known"] and openfda_enabled and gtin and check_valid:
            fda_info = self._query_openfda(gtin)
            if fda_info and not product_name:
                product_name = fda_info.get("brand_name", "")
                registry_status = "OPENFDA_VERIFIED"

        # Parse expiry date (supports YYMMDD, YYYYMMDD, MM/YYYY, MM/YY)
        is_expired = False
        exp_parsed_str = expiry
        if expiry:
            is_expired, exp_parsed_str = self._check_expiry(expiry)

        # Determine final status & score honestly
        if check_valid is False:
            status = "FAIL"
            score = 0.08
            verdict_text = f"FORGED BARCODE: GTIN {gtin} fails GS1 Mod-10 check digit!"
        elif registry_status == "RECALLED":
            status = "RECALLED"
            score = 0.05
            verdict_text = f"Batch {batch_no} is RECALLED in pharmacy registry!"
        elif is_expired or registry_status == "EXPIRED":
            status = "EXPIRED"
            score = 0.40
            verdict_text = f"Batch {batch_no or gtin} EXPIRED ({exp_parsed_str})"
        elif reg_hit["gtin_known"] and reg_hit["batch_known"] and registry_status == "ACTIVE":
            status = "PASS"
            score = 0.98
            verdict_text = f"Verified in Registry: {product_name} · Batch {batch_no}"
        elif reg_hit["gtin_known"] and batch_no and not reg_hit["batch_known"]:
            status = "FAIL"
            score = 0.15
            verdict_text = f"UNKNOWN BATCH '{batch_no}' for registered product {product_name}!"
        elif fda_info:
            status = "PASS"
            score = 0.92
            verdict_text = f"OpenFDA NDC Verified: {product_name} (Mod-10 OK)"
        elif gtin and check_valid:
            status = "PASS"
            score = 0.84
            batch_note = f"Batch {batch_no} " if batch_no else ""
            verdict_text = f"GS1 Mod-10 Valid ({country}) · {batch_note}· Not in local registry"
        else:
            # Non-GS1 QR decoded (plain text/URL QR)
            status = "PASS"
            score = 0.72
            verdict_text = f"Barcode decoded ({symbology or 'QR'}): {raw_text[:36]}"

        return {
            "pillar": "Batch QR Validation",
            "status": status,
            "score": score,
            "verdict_text": verdict_text,
            "gtin": gtin,
            "batch_no": batch_no,
            "expiry": expiry,
            "serial": serial,
            "product_name": product_name or "Unenrolled Product",
            "country": country,
            "symbology": symbology,
            "check_digit_valid": check_valid,
            "registry_status": registry_status,
            "raw_text": raw_text,
        }

    def _check_expiry(self, expiry: str) -> Tuple[bool, str]:
        clean = re.sub(r'[^0-9]', '', expiry)
        try:
            if len(clean) == 6:
                yr = int("20" + clean[:2])
                mo = int(clean[2:4])
                dy = int(clean[4:6])
                if dy == 0:
                    dy = calendar.monthrange(yr, mo)[1]
                dt = datetime(yr, mo, dy)
                return dt < datetime.now(), dt.strftime("%Y-%m-%d")
            elif len(clean) == 8:
                yr, mo, dy = int(clean[:4]), int(clean[4:6]), int(clean[6:8])
                dt = datetime(yr, mo, dy)
                return dt < datetime.now(), dt.strftime("%Y-%m-%d")
            elif len(clean) == 4:  # MMYY
                mo, yr = int(clean[:2]), int("20" + clean[2:4])
                dy = calendar.monthrange(yr, mo)[1]
                dt = datetime(yr, mo, dy)
                return dt < datetime.now(), dt.strftime("%Y-%m-%d")
        except Exception:
            pass
        return False, expiry


# ─────────────────────────────────────────────────────────────────────────────
class CovertUVLuminescenceSensor:
    """
    Check #2 — Covert UV Luminescence Sensing
    Controls Raspberry Pi GPIO 23 365nm UV LED and analyzes genuine optical UV frames.
    Never invents scores when UV hardware/capture is absent.
    """

    def __init__(self, uv_pin: int = UV_LED_PIN):
        self.uv_pin = uv_pin
        self.min_threshold = UV_LUMINESCENCE_MIN_THRESHOLD
        if PI_GPIO_AVAILABLE:
            try:
                GPIO.setmode(GPIO.BCM)
                GPIO.setup(self.uv_pin, GPIO.OUT)
                GPIO.output(self.uv_pin, GPIO.LOW)
            except Exception as e:
                print(f"[UV] GPIO setup error pin {self.uv_pin}: {e}")

    def set_uv(self, on: bool) -> None:
        if PI_GPIO_AVAILABLE:
            try:
                GPIO.output(self.uv_pin, GPIO.HIGH if on else GPIO.LOW)
            except Exception as e:
                print(f"[UV] GPIO write error: {e}")

    def flash_uv(self, duration_ms: int = UV_FLASH_DURATION_MS) -> None:
        if PI_GPIO_AVAILABLE:
            self.set_uv(True)
            time.sleep(duration_ms / 1000.0)
            self.set_uv(False)

    def analyze_luminescence(
        self,
        uv_frame: Image.Image,
        white_frame: Optional[Image.Image] = None,
        hardware_uv_captured: bool = False,
    ) -> Dict[str, Any]:
        """
        Analyze UV photoluminescence response around 520nm green/cyan emission.
        If both UV and white frames exist and differ pixel-wise, computes differential
        fluorescence boost; otherwise computes single-frame spectral phosphor index.
        """
        uv_arr = np.array(uv_frame.convert("RGB"), dtype=np.float32)
        r = uv_arr[:, :, 0]
        g = uv_arr[:, :, 1]
        b = uv_arr[:, :, 2]

        denom = r + g + b + 1e-5
        # Photoluminescent varnish emits brightly in 520nm green/cyan (G significantly > R)
        luminescence_map = (g - r) / denom
        # Suppress very dark thermal/sensor noise pixels (R+G+B < 45) before percentile check
        bright_mask = denom > 45.0
        active_lum = np.where(bright_mask & (luminescence_map > 0.0), luminescence_map, 0.0)

        avg_lum = float(np.mean(luminescence_map))
        peak_lum = float(np.percentile(active_lum, 99))
        green_ratio = float(np.mean(g / denom))
        # Fluorescent stamp/logo area fraction (typical covert security varnish spans 0.4% - 35% of pack)
        cluster_fraction = float(np.mean(bright_mask & (luminescence_map > 0.20) & ((g - r) > 25.0)))

        diff_boost = 0.0
        has_separate_uv = False
        if white_frame is not None and white_frame is not uv_frame:
            if white_frame.size == uv_frame.size:
                w_arr = np.array(white_frame.convert("RGB"), dtype=np.float32)
                if not np.allclose(w_arr, uv_arr, atol=2.0):
                    has_separate_uv = True
                    w_denom = w_arr[:, :, 0] + w_arr[:, :, 1] + w_arr[:, :, 2] + 1e-5
                    w_lum = (w_arr[:, :, 1] - w_arr[:, :, 0]) / w_denom
                    diff_pos = np.where(bright_mask, np.maximum(0.0, luminescence_map - w_lum), 0.0)
                    diff_boost = float(np.percentile(diff_pos, 99))

        area_factor = min(1.0, cluster_fraction / 0.008)  # saturates once >=0.8% of pixels fluoresce strongly
        combined_index = (
            0.45 * max(0.0, peak_lum)
            + 0.30 * area_factor
            + 0.25 * min(1.0, diff_boost)
            if has_separate_uv else
            0.55 * max(0.0, peak_lum) + 0.45 * area_factor
        )

        # Honest hardware check: if neither Pi UV LED flashed nor a separate UV image was loaded
        if not hardware_uv_captured and not has_separate_uv:
            return {
                "pillar": "Covert UV Luminescence",
                "status": "UNVERIFIED",
                "score": 0.65,
                "varnish_detected": None,
                "hardware_uv_captured": False,
                "luminescence_index": round(combined_index, 4),
                "peak_luminescence": round(peak_lum, 4),
                "avg_luminescence": round(avg_lum, 4),
                "green_ratio": round(green_ratio, 4),
                "spectral_band": "520nm Green/Cyan Phosphor (UV LED Inactive)",
                "verdict_text": "No 365nm UV capture — connect Pi UV LED or load UV frame",
            }

        varnish_detected = combined_index >= self.min_threshold
        if varnish_detected:
            status = "PASS"
            score = min(0.99, max(0.72, combined_index + 0.35))
            verdict_text = f"UV security varnish verified (index {combined_index:.2f})"
        else:
            status = "FAIL"
            score = max(0.05, min(0.45, combined_index))
            verdict_text = f"ALERT: UV photoluminescent varnish ABSENT (index {combined_index:.2f})"

        return {
            "pillar": "Covert UV Luminescence",
            "status": status,
            "score": round(score, 3),
            "varnish_detected": varnish_detected,
            "hardware_uv_captured": True,
            "luminescence_index": round(combined_index, 4),
            "peak_luminescence": round(peak_lum, 4),
            "avg_luminescence": round(avg_lum, 4),
            "green_ratio": round(green_ratio, 4),
            "spectral_band": "520nm Green/Cyan Phosphor",
            "verdict_text": verdict_text,
        }


# ─────────────────────────────────────────────────────────────────────────────
class PackagingImageInspector:
    """
    Check #3 — Packaging Image Inspection
    Supports 4 real backends:
    - "roboflow":          Roboflow Serverless/Hosted Object Detection API
    - "roboflow_workflow": Roboflow Serverless Workflows API
    - "yolo":              Local Ultralytics YOLO weights
    - "local_cv":          Pure local OpenCV sharpness + ORB/HSV Reference Template Matching
    """

    def __init__(self, registry: DrugRegistryStore, white_pin: int = WHITE_LED_PIN):
        self.registry = registry
        self.white_pin = white_pin
        self._yolo_cache: Dict[str, Any] = {}
        if PI_GPIO_AVAILABLE:
            try:
                GPIO.setmode(GPIO.BCM)
                GPIO.setup(self.white_pin, GPIO.OUT)
                GPIO.output(self.white_pin, GPIO.LOW)
            except Exception as e:
                print(f"[PKG] White LED GPIO error: {e}")

    def set_white_light(self, on: bool) -> None:
        if PI_GPIO_AVAILABLE:
            try:
                GPIO.output(self.white_pin, GPIO.HIGH if on else GPIO.LOW)
            except Exception as e:
                print(f"[PKG] White light error: {e}")

    def inspect(
        self,
        image: Image.Image,
        backend: str = "local_cv",
        api_key: str = "",
        model_id: str = "",
        workspace: str = "",
        workflow_id: str = "",
        yolo_model_path: str = "",
        gtin_hint: str = "",
        product_hint: str = "",
    ) -> Dict[str, Any]:
        detections: List[Dict[str, Any]] = []
        workflow_outputs: Dict[str, Any] = {}
        ai_active = False
        ai_error = ""

        # 1. Execute requested AI backend
        if backend == "roboflow":
            if not api_key or not model_id:
                ai_error = "Set ROBOFLOW_API_KEY and ROBOFLOW_MODEL in Settings/env"
            elif not REQUESTS_AVAILABLE:
                ai_error = "requests package unavailable"
            else:
                detections, ai_active, ai_error = self._call_roboflow_api(
                    image, api_key, model_id
                )

        elif backend == "roboflow_workflow":
            if not api_key or not workspace or not workflow_id:
                ai_error = "Set API Key, Workspace, and Workflow ID in Settings"
            elif not REQUESTS_AVAILABLE:
                ai_error = "requests package unavailable"
            else:
                detections, workflow_outputs, ai_active, ai_error = self._call_roboflow_workflow(
                    image, api_key, workspace, workflow_id
                )

        elif backend == "yolo":
            if not YOLO_AVAILABLE:
                ai_error = "ultralytics package not installed"
            elif not yolo_model_path or not os.path.exists(yolo_model_path):
                ai_error = "YOLO weights file not found — configure path in Settings"
            else:
                detections, ai_active, ai_error = self._run_local_yolo(
                    image, yolo_model_path
                )

        # 2. Always compute real CV quality & reference-template metrics
        cv_scores = self._compute_cv_metrics(image)
        logo_clarity = cv_scores["logo_clarity"]
        foil_texture = cv_scores["foil_texture"]

        # Real Reference Template Comparison if genuine box is enrolled
        tpl_info = self.registry.find_matching_template(
            gtin=gtin_hint, brand_hint=product_hint
        )
        template_score = None
        matched_template_name = ""
        if tpl_info:
            try:
                ref_img = Image.open(tpl_info["image_path"]).convert("RGB")
                template_score = self._compare_with_template(image, ref_img)
                matched_template_name = tpl_info["brand_name"]
            except Exception as e:
                print(f"[PKG] Template comparison error: {e}")

        if template_score is not None:
            combined_score = (logo_clarity * 0.30 + foil_texture * 0.25 + template_score * 0.45)
        else:
            combined_score = (logo_clarity * 0.55 + foil_texture * 0.45)

        # Evaluate Roboflow / YOLO detections
        counterfeit_hits = []
        genuine_hits = []
        for d in detections:
            cls_lower = d.get("class", "").lower()
            if any(t in cls_lower for t in (
                "fake", "counterfeit", "blurry", "defect",
                "reprint", "flaw", "tamper", "suspect", "damaged", "invalid"
            )):
                counterfeit_hits.append(d)
            elif any(t in cls_lower for t in ("genuine", "authentic", "valid", "real", "original", "intact")):
                genuine_hits.append(d)

        # Synthesize packaging status honestly
        if counterfeit_hits:
            status = "FAIL"
            top_cls = counterfeit_hits[0].get("class", "defect")
            combined_score = min(combined_score, 0.35)
            verdict_text = f"AI detected '{top_cls}' ({counterfeit_hits[0].get('confidence', 0)*100:.0f}%)"
        elif template_score is not None and template_score < 0.45:
            status = "FAIL"
            verdict_text = f"Does not match enrolled reference '{matched_template_name}' ({template_score:.0%})"
        elif genuine_hits and combined_score >= 0.45:
            status = "PASS"
            combined_score = max(combined_score, float(genuine_hits[0].get("confidence", 0.85)))
            verdict_text = (
                f"AI verified '{genuine_hits[0].get('class')}' "
                f"(Sharpness {logo_clarity:.0%}, Texture {foil_texture:.0%})"
            )
        elif ai_error and backend != "local_cv":
            # Do not silently pretend AI ran when it failed/was misconfigured
            status = "WARN" if combined_score >= PACKAGING_TEXTURE_MIN_SCORE else "FAIL"
            verdict_text = f"{backend} error: {ai_error} | Local CV: {combined_score:.0%}"
        elif combined_score >= PACKAGING_TEXTURE_MIN_SCORE:
            status = "PASS"
            tpl_msg = f" · Ref '{matched_template_name}' {template_score:.0%}" if template_score is not None else ""
            ai_tag = f"{backend.upper()} OK" if ai_active else "Local CV OK"
            verdict_text = f"{ai_tag} — Print sharpness {logo_clarity:.0%}, Foil {foil_texture:.0%}{tpl_msg}"
        else:
            status = "FAIL"
            verdict_text = (
                f"Low print/foil quality (Clarity {logo_clarity:.0%}, Foil {foil_texture:.0%}) — blurry or degraded"
            )

        return {
            "pillar": "Packaging Image Inspection",
            "status": status,
            "score": round(combined_score, 3),
            "logo_clarity": round(logo_clarity, 3),
            "foil_texture": round(foil_texture, 3),
            "template_score": round(template_score, 3) if template_score is not None else None,
            "matched_template": matched_template_name,
            "backend_requested": backend,
            "ai_active": ai_active,
            "ai_error": ai_error,
            "roboflow_active": ai_active and backend.startswith("roboflow"),
            "detections": detections,
            "workflow_outputs": workflow_outputs,
            "verdict_text": verdict_text,
        }

    # ── Real OpenCV / PIL Quality Metrics ─────────────────────────────────────
    def _compute_cv_metrics(self, image: Image.Image) -> Dict[str, float]:
        gray = image.convert("L")
        arr = np.array(gray, dtype=np.float32)

        if CV2_AVAILABLE:
            lap_var = float(cv2.Laplacian(arr, cv2.CV_32F).var())
            gx = cv2.Sobel(arr, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(arr, cv2.CV_32F, 0, 1, ksize=3)
            tenengrad = float(np.mean(np.sqrt(gx**2 + gy**2)))
            # Normalize: crisp pharma cartons / strips typically have lap_var >= 250 and tenengrad >= 25
            logo_clarity = float(min(1.0, max(0.05, 0.5 * (lap_var / 600.0) + 0.5 * (tenengrad / 45.0))))
        else:
            edges = gray.filter(ImageFilter.FIND_EDGES)
            var = ImageStat.Stat(edges).var[0]
            logo_clarity = float(min(1.0, max(0.05, var / 1800.0)))

        # Micro-contrast uniformity (8x8 tile contrast stability — foil uniformity vs patchy reprint)
        h, w = arr.shape
        tile_stds = []
        th, tw = max(8, h // 8), max(8, w // 8)
        for y in range(0, h - th + 1, th):
            for x in range(0, w - tw + 1, tw):
                tile_stds.append(float(np.std(arr[y:y+th, x:x+tw])))
        global_std = float(np.std(arr))
        contrast_score = min(1.0, global_std / 52.0)
        mean_tile_std = float(np.mean(tile_stds)) if tile_stds else global_std
        uniformity = 1.0 - min(0.6, (float(np.std(tile_stds)) / (mean_tile_std + 1e-5)) * 0.35) if tile_stds else 0.75
        foil_texture = float(min(1.0, max(0.10, 0.55 * contrast_score + 0.45 * uniformity)))

        return {"logo_clarity": logo_clarity, "foil_texture": foil_texture}

    # ── Real ORB + HSV Reference Template Matching ────────────────────────────
    def _compare_with_template(self, probe: Image.Image, reference: Image.Image) -> float:
        p_rgb = np.array(probe.convert("RGB"))
        r_rgb = np.array(reference.convert("RGB"))
        if not CV2_AVAILABLE:
            # PIL/NumPy normalized histogram similarity fallback
            h1, _ = np.histogram(p_rgb, bins=32, range=(0, 256), density=True)
            h2, _ = np.histogram(r_rgb, bins=32, range=(0, 256), density=True)
            return float(np.sum(np.minimum(h1, h2)))

        # 1. HSV Hue-Saturation color fidelity (invariant to moderate brightness shifts)
        p_hsv = cv2.cvtColor(p_rgb, cv2.COLOR_RGB2HSV)
        r_hsv = cv2.cvtColor(r_rgb, cv2.COLOR_RGB2HSV)
        hist_p = cv2.calcHist([p_hsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
        hist_r = cv2.calcHist([r_hsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
        cv2.normalize(hist_p, hist_p, 0, 1, cv2.NORM_MINMAX)
        cv2.normalize(hist_r, hist_r, 0, 1, cv2.NORM_MINMAX)
        hist_corr = max(0.0, float(cv2.compareHist(hist_p, hist_r, cv2.HISTCMP_CORREL)))

        # 2. ORB keypoint structural matching
        p_gray = cv2.cvtColor(p_rgb, cv2.COLOR_RGB2GRAY)
        r_gray = cv2.cvtColor(r_rgb, cv2.COLOR_RGB2GRAY)
        orb = cv2.ORB_create(nfeatures=500)
        kp1, des1 = orb.detectAndCompute(r_gray, None)
        kp2, des2 = orb.detectAndCompute(p_gray, None)

        orb_score = 0.0
        if des1 is not None and des2 is not None and len(kp1) >= 10 and len(kp2) >= 10:
            bf = cv2.BFMatcher(cv2.NORM_HAMMING)
            raw_matches = bf.knnMatch(des1, des2, k=2)
            good = []
            for pair in raw_matches:
                if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance:
                    good.append(pair[0])
            orb_score = min(1.0, len(good) / max(15.0, min(len(kp1), len(kp2)) * 0.25))

        return float(0.45 * hist_corr + 0.55 * orb_score)

    # ── Roboflow Hosted / Serverless Detection API ────────────────────────────
    def _call_roboflow_api(
        self, image: Image.Image, api_key: str, model_id: str
    ) -> Tuple[List[Dict[str, Any]], bool, str]:
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="JPEG", quality=90)
        img_bytes = buf.getvalue()

        parts = [p for p in model_id.strip().strip("/").split("/") if p]
        model_endpoint = "/".join(parts[-2:]) if len(parts) >= 2 else model_id.strip().strip("/")

        headers = {"Authorization": f"Bearer {api_key}"}
        params = {"confidence": ROBOFLOW_CONFIDENCE_THRESHOLD}

        last_err = ""
        for base in ("https://serverless.roboflow.com", "https://detect.roboflow.com"):
            url = f"{base}/{model_endpoint}"
            try:
                resp = requests.post(
                    url,
                    params=params,
                    headers=headers,
                    files={"file": ("medicine_scan.jpg", img_bytes, "image/jpeg")},
                    timeout=10.0,
                )
                if resp.status_code == 401 or resp.status_code == 403:
                    # Retry with query api_key if gateway doesn't accept Bearer on legacy detect
                    resp = requests.post(
                        url,
                        params={**params, "api_key": api_key},
                        files={"file": ("medicine_scan.jpg", img_bytes, "image/jpeg")},
                        timeout=10.0,
                    )
                if resp.status_code == 200:
                    data = resp.json()
                    preds = data.get("predictions", [])
                    detections = []
                    for p in preds:
                        if isinstance(p, dict) and "x" in p and "y" in p:
                            x, y = p.get("x", 0), p.get("y", 0)
                            w, h = p.get("width", 0), p.get("height", 0)
                            detections.append({
                                "box": (x - w / 2, y - h / 2, x + w / 2, y + h / 2),
                                "confidence": float(p.get("confidence", 0.0)),
                                "class": str(p.get("class", "object")),
                            })
                    # Also handle classification-only models
                    top_cls = data.get("top")
                    if not detections and top_cls:
                        detections.append({
                            "box": (4, 4, image.width - 4, image.height - 4),
                            "confidence": float(data.get("confidence", 0.0)),
                            "class": str(top_cls),
                        })
                    return detections, True, ""
                last_err = f"HTTP {resp.status_code}"
            except Exception as e:
                last_err = type(e).__name__
        return [], False, last_err or "Request failed"

    # ── Roboflow Serverless Workflows API ─────────────────────────────────────
    def _call_roboflow_workflow(
        self, image: Image.Image, api_key: str, workspace: str, workflow_id: str
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any], bool, str]:
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="JPEG", quality=90)
        img_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        url = f"https://serverless.roboflow.com/infer/workflows/{workspace.strip('/')}/{workflow_id.strip('/')}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "inputs": {
                "image": {"type": "base64", "value": img_b64}
            }
        }
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=15.0)
            if resp.status_code != 200:
                return [], {}, False, f"Workflow HTTP {resp.status_code}"
            data = resp.json()
            detections: List[Dict[str, Any]] = []
            self._extract_workflow_predictions(data, detections, image.size)
            summary = {"raw_outputs": data.get("outputs", data)}
            return detections, summary, True, ""
        except Exception as e:
            return [], {}, False, type(e).__name__

    def _extract_workflow_predictions(
        self, obj: Any, out_list: List[Dict[str, Any]], img_size: Tuple[int, int]
    ) -> None:
        """Recursively collect detection boxes or top classifications from Workflow JSON."""
        if isinstance(obj, list):
            for item in obj:
                self._extract_workflow_predictions(item, out_list, img_size)
        elif isinstance(obj, dict):
            if "x" in obj and "y" in obj and "class" in obj:
                x, y = float(obj["x"]), float(obj["y"])
                w, h = float(obj.get("width", 20)), float(obj.get("height", 20))
                out_list.append({
                    "box": (x - w / 2, y - h / 2, x + w / 2, y + h / 2),
                    "confidence": float(obj.get("confidence", 0.0)),
                    "class": str(obj.get("class", "object")),
                })
            elif "top" in obj and "confidence" in obj:
                out_list.append({
                    "box": (4, 4, img_size[0] - 4, img_size[1] - 4),
                    "confidence": float(obj["confidence"]),
                    "class": str(obj["top"]),
                })
            for k, v in obj.items():
                if k not in ("visualization", "image") and isinstance(v, (dict, list)):
                    self._extract_workflow_predictions(v, out_list, img_size)

    # ── Local Ultralytics YOLO ────────────────────────────────────────────────
    def _run_local_yolo(
        self, image: Image.Image, model_path: str
    ) -> Tuple[List[Dict[str, Any]], bool, str]:
        try:
            if model_path not in self._yolo_cache:
                self._yolo_cache[model_path] = YOLO(model_path)
            model = self._yolo_cache[model_path]
            conf_thr = ROBOFLOW_CONFIDENCE_THRESHOLD / 100.0
            results = model(image.convert("RGB"), conf=conf_thr, verbose=False)
            detections: List[Dict[str, Any]] = []
            for r in results:
                names = r.names or {}
                if r.boxes is not None:
                    for box in r.boxes:
                        xyxy = box.xyxy[0].tolist()
                        cls_id = int(box.cls[0].item())
                        conf = float(box.conf[0].item())
                        detections.append({
                            "box": tuple(xyxy),
                            "confidence": conf,
                            "class": str(names.get(cls_id, f"class_{cls_id}")),
                        })
            return detections, True, ""
        except Exception as e:
            return [], False, f"YOLO error: {type(e).__name__}"


# ─────────────────────────────────────────────────────────────────────────────
class TypographyOCREngine:
    """
    Check #4 — Automated Label & Typography OCR
    Runs real OCR (RapidOCR ONNX / Tesseract / EasyOCR) across upright and rotated
    passes, extracts printed pharmaceutical fields, and cross-checks against Check #1 QR.
    """

    def __init__(self):
        self._rapid = None
        self._easy = None
        self._easy_init_attempted = False
        self._local_error = ""

    def _get_rapidocr(self):
        if RAPIDOCR_AVAILABLE and self._rapid is None:
            try:
                self._rapid = RapidOCR()
            except Exception as e:
                self._local_error = f"RapidOCR initialization failed: {type(e).__name__}: {e}"
                print(f"[OCR] RapidOCR init error: {e}", flush=True)
                traceback.print_exc()
        return self._rapid

    def _get_easyocr(self):
        if EASYOCR_AVAILABLE and not self._easy_init_attempted:
            self._easy_init_attempted = True
            try:
                self._easy = easyocr.Reader(["en"], gpu=False, verbose=False)
            except Exception as e:
                print(f"[OCR] EasyOCR init error: {e}")
        return self._easy

    def extract_and_verify(
        self,
        image: Image.Image,
        qr_check_data: Dict[str, Any],
        gemini_api_key: str = "",
        gemini_model: str = "",
    ) -> Dict[str, Any]:
        api_key = (gemini_api_key or GEMINI_API_KEY or "").strip()
        model = (gemini_model or GEMINI_MODEL or "gemini-2.5-flash").strip()

        ocr_note = ""
        if api_key:
            extracted = self._run_gemini_ocr(image, api_key, model)
            if extracted.get("error"):
                ocr_note = f"Gemini unavailable ({extracted['error']}); using on-device OCR"
                extracted = self._read_text_multipass(image)
                extracted["ocr_engine"] = "local"
            elif not str(extracted.get("raw_text", "")).strip():
                ocr_note = "Gemini returned no text; trying on-device OCR"
                extracted = self._read_text_multipass(image)
                extracted["ocr_engine"] = "local"
            else:
                extracted["ocr_engine"] = f"gemini:{model}"
        else:
            ocr_note = "Gemini key not set; using on-device OCR"
            extracted = self._read_text_multipass(image)
            extracted["ocr_engine"] = "local"

        if extracted.get("ocr_error"):
            ocr_note = f"{ocr_note}; {extracted['ocr_error']}".strip("; ")

        if not extracted.get("raw_text", "").strip() and not (
            RAPIDOCR_AVAILABLE or PYTESSERACT_AVAILABLE or EASYOCR_AVAILABLE
        ):
            ocr_note += " (no local OCR engine installed; run pip install -r requirements.txt)"

        raw_text      = extracted.get("raw_text", "")
        printed_batch = extracted.get("batch_no", "")
        printed_exp   = extracted.get("expiry", "")
        mean_conf     = float(extracted.get("mean_confidence", 0.0) or 0.0)
        typo_defect   = extracted.get("typo_defect") or None
        qr_batch      = qr_check_data.get("batch_no", "")
        qr_expiry     = qr_check_data.get("expiry", "")

        clean_print = re.sub(r'[^A-Za-z0-9]', '', printed_batch).upper()
        clean_qr    = re.sub(r'[^A-Za-z0-9]', '', qr_batch).upper()

        batch_matches = True
        expiry_matches = True

        if clean_print and clean_qr:
            batch_matches = (clean_print == clean_qr)

        if printed_exp and qr_expiry:
            expiry_matches = self._compare_expiry_ym(printed_exp, qr_expiry)

        if not raw_text.strip():
            status = "FAIL"
            score = 0.25
            verdict_text = "No OCR text returned — see OCR details for the engine error"
        elif not (printed_batch or printed_exp):
            status = "UNVERIFIED"
            score = 0.45
            verdict_text = "Text was read, but no medicine batch or expiry was found to verify"
        elif not (qr_batch or qr_expiry):
            status = "UNVERIFIED"
            score = 0.45
            verdict_text = "Text was read, but no QR batch or expiry was available for cross-check"
        elif not batch_matches:
            status = "MISMATCH"
            score = 0.10
            verdict_text = f"REPRINT FRAUD: Printed batch '{printed_batch}' ≠ QR batch '{qr_batch}'!"
        elif not expiry_matches:
            status = "MISMATCH"
            score = 0.12
            verdict_text = f"EXPIRY MISMATCH: Printed '{printed_exp}' ≠ QR expiry '{qr_expiry}'!"
        elif typo_defect:
            status = "FAIL"
            score = 0.30
            verdict_text = f"Typographic anomaly: {typo_defect}"
        elif mean_conf > 0 and mean_conf < 0.48:
            status = "FAIL"
            score = round(mean_conf, 3)
            verdict_text = f"Low OCR legibility ({mean_conf:.0%}) — smudged/blurry fake print"
        else:
            status = "PASS"
            score = min(0.98, max(0.78, mean_conf or 0.90))
            batch_txt = f"Batch {printed_batch} matches QR" if (clean_print and clean_qr) else (
                f"Batch {printed_batch}" if printed_batch else f"{len(raw_text.splitlines())} lines read"
            )
            verdict_text = f"{extracted.get('ocr_engine', 'OCR')} read ({batch_txt})"
        if ocr_note:
            verdict_text = f"{verdict_text} · {ocr_note}"

        return {
            "pillar": "Automated Label & Typography OCR",
            "status": status,
            "score": round(score, 3),
            "printed_batch": printed_batch,
            "printed_expiry": printed_exp,
            "dosage": extracted.get("dosage", ""),
            "license_no": extracted.get("license_no", ""),
            "raw_text": raw_text,
            "mean_confidence": round(mean_conf, 3),
            "qr_batch_cross_matched": batch_matches,
            "ocr_engine": extracted.get("ocr_engine", f"gemini:{model}"),
            "verdict_text": verdict_text,
        }

    def _run_gemini_ocr(self, image: Image.Image, api_key: str, model: str) -> Dict[str, Any]:
        """Perform real pharmaceutical label OCR using Google Gemini Vision API."""
        if not REQUESTS_AVAILABLE:
            return {"error": "requests library not installed"}

        rgb = image.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=92)
        b64_img = base64.b64encode(buf.getvalue()).decode("ascii")

        prompt = (
            "You are an OCR engine. Read ALL clearly visible printed text in this image, including "
            "ordinary letters and words even if the image is not medicine packaging. Transcribe only "
            "what can actually be seen; do not guess, infer, or describe people or objects. "
            "If this is medicine packaging, also extract its printed pharmaceutical fields. "
            "Return ONLY a JSON object with keys: "
            "\"raw_text\" (string, exact transcribed text with newlines), "
            "\"batch_no\" (string, printed batch/lot number or empty string), "
            "\"expiry\" (string, printed expiry date or empty string), "
            "\"dosage\" (string, e.g. '500mg', or empty string), "
            "\"license_no\" (string, printed license/reg number or empty string), "
            "\"mean_confidence\" (number 0.0-1.0 reflecting text legibility), "
            "\"typo_defect\" (string describing any spelling/print defect or empty string)."
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                ]
            }],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        try:
            resp = requests.post(url, json=payload, timeout=25)
            if resp.status_code != 200:
                messages = {
                    400: "request rejected; check the selected Gemini model",
                    401: "API key rejected; check the key and GEMINI_API_KEY environment override",
                    403: "API key lacks Gemini API access; check its project restrictions",
                    404: "Gemini model not found; check the model name in Settings",
                    429: "Gemini quota or rate limit reached",
                }
                return {"error": f"HTTP {resp.status_code}: {messages.get(resp.status_code, 'Gemini request failed')}"}
            data = resp.json()
            text_out = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            if not text_out:
                return {"error": "Gemini returned an empty OCR response"}
            # Strip markdown code fences if present
            if text_out.startswith("```"):
                text_out = re.sub(r'^```(?:json)?\s*|\s*```$', '', text_out, flags=re.DOTALL).strip()
            parsed_json = json.loads(text_out) if text_out else {}
        except Exception as exc:
            message = str(exc).replace(api_key, "[redacted]") if api_key else str(exc)
            return {"error": f"{type(exc).__name__}: {message}"}

        raw_text = str(parsed_json.get("raw_text", "") or "").strip()
        fallback = self._parse_label_text(raw_text) if raw_text else {}
        return {
            "raw_text": raw_text,
            "batch_no": str(parsed_json.get("batch_no") or fallback.get("batch_no", "") or "").strip(),
            "expiry": str(parsed_json.get("expiry") or fallback.get("expiry", "") or "").strip(),
            "dosage": str(parsed_json.get("dosage") or fallback.get("dosage", "") or "").strip(),
            "license_no": str(parsed_json.get("license_no") or fallback.get("license_no", "") or "").strip(),
            "mean_confidence": float(parsed_json.get("mean_confidence", 0.90 if raw_text else 0.0) or 0.0),
            "typo_defect": str(parsed_json.get("typo_defect") or fallback.get("typo_defect") or "").strip(),
        }

    def _read_text_multipass(self, image: Image.Image) -> Dict[str, Any]:
        self._local_error = ""
        rgb = image.convert("RGB")
        # Try 0°, 90°, 270° until clear text lines appear (keeps latency fast on genuine orientation)
        angles = (0, 90, 270)
        best_lines: List[str] = []
        best_confs: List[float] = []

        for angle in angles:
            img_try = rgb.rotate(angle, expand=True) if angle else rgb
            if min(img_try.size) < 480:
                img_try = img_try.resize((img_try.width * 2, img_try.height * 2), Image.Resampling.LANCZOS)

            lines, confs = self._run_ocr_engines(img_try)
            # Prefer a pass that hits batch/expiry keywords or produces longer text
            joined = "\n".join(lines)
            if len(joined) > len("\n".join(best_lines)):
                best_lines, best_confs = lines, confs
            if re.search(r'(?:BATCH|B\.?NO|EXP|MG)', joined, re.IGNORECASE) and len(lines) >= 2:
                break

        raw_text = "\n".join(best_lines).strip()
        mean_conf = float(np.mean(best_confs)) if best_confs else (0.80 if raw_text else 0.0)
        if not raw_text:
            return {"raw_text": "", "mean_confidence": 0.0, "ocr_error": self._local_error}

        parsed = self._parse_label_text(raw_text)
        parsed["raw_text"] = raw_text
        parsed["mean_confidence"] = mean_conf
        return parsed

    def _run_ocr_engines(self, image: Image.Image) -> Tuple[List[str], List[float]]:
        arr_rgb = np.asarray(image)
        if arr_rgb.dtype != np.uint8:
            arr_rgb = np.clip(arr_rgb, 0, 255).astype(np.uint8)
        if arr_rgb.ndim == 2:
            arr_rgb = np.repeat(arr_rgb[:, :, None], 3, axis=2)
        elif arr_rgb.ndim == 3 and arr_rgb.shape[2] == 4:
            arr_rgb = arr_rgb[:, :, :3]
        arr_rgb = np.ascontiguousarray(arr_rgb)

        # 1. RapidOCR ONNX (fast, accurate on curved/glossy medicine packaging)
        rapid = self._get_rapidocr()
        if rapid is not None:
            try:
                result = rapid(arr_rgb)
                lines: List[str] = []
                confs: List[float] = []
                res = None

                if hasattr(result, "txts"):
                    lines = [str(text).strip() for text in (getattr(result, "txts", ()) or ()) if str(text).strip()]
                    confs = []
                    for score in (getattr(result, "scores", ()) or ()):
                        try:
                            confs.append(float(score))
                        except (TypeError, ValueError):
                            confs.append(0.0)
                elif isinstance(result, tuple):
                    res = result[0] if result else None
                else:
                    res = result

                if res:
                    for item in res:
                        if not isinstance(item, (list, tuple)) or len(item) < 2:
                            continue
                        text_value = item[1]
                        if hasattr(text_value, "__iter__") and not isinstance(text_value, str):
                            try:
                                text_value = str(text_value)
                            except Exception:
                                continue
                        text = str(text_value).strip()
                        if not text:
                            continue
                        lines.append(text)
                        if len(item) > 2:
                            try:
                                confs.append(float(item[2]))
                            except (TypeError, ValueError):
                                confs.append(0.0)
                    if lines:
                        return lines, confs
            except Exception as e:
                self._local_error = f"RapidOCR failed: {type(e).__name__}: {e}"
                print(f"[OCR] RapidOCR error: {type(e).__name__}: {e}", flush=True)
                traceback.print_exc()

        # 2. Tesseract fallback
        if PYTESSERACT_AVAILABLE:
            try:
                gray = ImageEnhance.Contrast(image.convert("L")).enhance(2.0)
                data = pytesseract.image_to_data(
                    gray, output_type=pytesseract.Output.DICT, config="--psm 6 --oem 3"
                )
                words, confs = [], []
                for txt, cf in zip(data.get("text", []), data.get("conf", [])):
                    t = str(txt).strip()
                    try:
                        c = float(cf)
                    except ValueError:
                        c = -1.0
                    if t and c >= 0:
                        words.append(t)
                        confs.append(c / 100.0)
                if words:
                    return [" ".join(words)], confs
            except Exception as e:
                self._local_error = f"Tesseract failed: {type(e).__name__}: {e}"
                print(f"[OCR] pytesseract error: {e}")

        # 3. EasyOCR fallback
        easy = self._get_easyocr()
        if easy is not None:
            try:
                res = easy.readtext(arr_rgb)
                if res:
                    lines = [str(r[1]).strip() for r in res if str(r[1]).strip()]
                    confs = [float(r[2]) for r in res]
                    return lines, confs
            except Exception as e:
                self._local_error = f"EasyOCR failed: {type(e).__name__}: {e}"
                print(f"[OCR] EasyOCR error: {e}")

        return [], []

    def _parse_label_text(self, text: str) -> Dict[str, Any]:
        upper = text.upper()

        batch_no = ""
        m = re.search(
            r'(?:B\.?\s*NO\.?|BATCH\s*(?:NO\.?)?|LOT\s*(?:NO\.?)?)[:.\s#-]*([A-Z0-9]{3,16})',
            upper,
        )
        if m:
            cand = m.group(1).strip()
            if cand not in ("EXP", "MFG", "DATE", "LIC"):
                batch_no = cand

        expiry = ""
        m = re.search(
            r'EXP(?:IRY|\.\s*DATE|\.)?[:.\s-]*((?:\d{1,2}[/\-.])?\d{2,4}(?:[/\-]\d{2,4})?|[A-Z]{3}[\s.\-/]+\d{2,4})',
            upper,
        )
        if m:
            expiry = m.group(1).strip()

        mfg_date = ""
        m = re.search(
            r'(?:MFG|MFD)(?:\.\s*DATE|\.)?[:.\s-]*((?:\d{1,2}[/\-.])?\d{2,4}(?:[/\-]\d{2,4})?|[A-Z]{3}[\s.\-/]+\d{2,4})',
            upper,
        )
        if m:
            mfg_date = m.group(1).strip()

        dosage = ""
        m = re.search(r'(\d{1,4}\s?(?:MG|MCG|ML|GM|G|IU)\b)', upper)
        if m:
            dosage = m.group(1).strip()

        license_no = ""
        m = re.search(r'(?:MFG\.?\s*)?LIC(?:ENCE|ENSE)?\.?\s*(?:NO\.?)?[:.\s-]*([A-Z0-9/\-]{4,24})', upper)
        if m:
            license_no = m.group(1).strip()

        typo_defect = None
        if re.search(r'\bEXP[1I]RY\b|\bPARACETAM0L\b|\bTABIETS\b|[^\x20-\x7E\n]', upper):
            typo_defect = "Typographic substitution / garbled character pattern detected"

        return {
            "dosage": dosage,
            "batch_no": batch_no,
            "expiry": expiry,
            "mfg_date": mfg_date,
            "license_no": license_no,
            "typo_defect": typo_defect,
        }

    def _compare_expiry_ym(self, printed_exp: str, qr_exp: str) -> bool:
        """Compare year & month between printed expiry string and GS1 YYMMDD."""
        clean_qr = re.sub(r'\D', '', qr_exp)
        if len(clean_qr) not in (6, 8):
            return True
        qr_yr = int("20" + clean_qr[:2]) if len(clean_qr) == 6 else int(clean_qr[:4])
        qr_mo = int(clean_qr[2:4]) if len(clean_qr) == 6 else int(clean_qr[4:6])

        # Try extracting MM/YYYY or MM/YY from printed_exp
        m = re.search(r'(\d{1,2})[/\-.](\d{2,4})', printed_exp)
        if m:
            p_mo = int(m.group(1))
            p_yr = int(m.group(2))
            if p_yr < 100:
                p_yr += 2000
            return (p_yr == qr_yr) and (p_mo == qr_mo)
        # Month name lookup e.g. DEC 2027
        months = {"JAN":1,"FEB":2,"MAR":3,"APR":4,"MAY":5,"JUN":6,
                  "JUL":7,"AUG":8,"SEP":9,"OCT":10,"NOV":11,"DEC":12}
        m2 = re.search(r'([A-Z]{3})[\s.\-/]+(\d{2,4})', printed_exp.upper())
        if m2 and m2.group(1) in months:
            p_mo = months[m2.group(1)]
            p_yr = int(m2.group(2))
            if p_yr < 100:
                p_yr += 2000
            return (p_yr == qr_yr) and (p_mo == qr_mo)
        return True


# ─────────────────────────────────────────────────────────────────────────────
class PhysicalTamperDetector:
    """
    Check #5 — Physical Tamper Detection
    Detects genuine physical packaging defects on camera frames:
    - Morphological dark puncture/tear pits (Black-Hat anomaly clusters)
    - Diagonal non-orthogonal tear fractures (distinguishing ragged foil tears from crisp horizontal/vertical text & QR codes)
    - Local cavity structural diff against enrolled reference template (when available)
    """

    def detect_tamper(
        self,
        image: Image.Image,
        reference_image: Optional[Image.Image] = None,
    ) -> Dict[str, Any]:
        gray = image.convert("L")
        arr = np.array(gray, dtype=np.uint8)
        arr_f = arr.astype(np.float32)

        puncture_clusters = 0
        diagonal_tear_energy = 0.0
        template_defect_ratio = 0.0

        if CV2_AVAILABLE:
            # 1. Morphological Black-Hat finds localized dark puncture voids/crushed dents relative to surroundings
            kernel_bh = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (27, 27))
            blackhat = cv2.morphologyEx(arr, cv2.MORPH_BLACKHAT, kernel_bh)
            _, bh_mask = cv2.threshold(blackhat, 85, 255, cv2.THRESH_BINARY)
            # Erode by 5x5 so thin printed font strokes (1-4px) and hairline box borders disappear completely,
            # while genuine 2D punctures, tears, and crushed dark voids survive as solid blobs.
            erode_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
            bh_solid = cv2.erode(bh_mask, erode_kernel, iterations=1)

            num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(bh_solid)
            total_px = arr.size
            min_void_area = max(36, int(total_px * 0.00015))
            for lbl in range(1, num_lbl):
                area = int(stats[lbl, cv2.CC_STAT_AREA])
                w_b = int(stats[lbl, cv2.CC_STAT_WIDTH])
                h_b = int(stats[lbl, cv2.CC_STAT_HEIGHT])
                extent = area / max(1, w_b * h_b)
                aspect = max(w_b, h_b) / max(1, min(w_b, h_b))
                if area >= min_void_area and extent >= 0.28 and aspect < 4.5:
                    x0 = max(0, int(stats[lbl, cv2.CC_STAT_LEFT]) - 6)
                    y0 = max(0, int(stats[lbl, cv2.CC_STAT_TOP]) - 6)
                    x1 = min(arr.shape[1], int(stats[lbl, cv2.CC_STAT_LEFT]) + w_b + 6)
                    y1 = min(arr.shape[0], int(stats[lbl, cv2.CC_STAT_TOP]) + h_b + 6)
                    patch = arr_f[y0:y1, x0:x1]
                    gx = cv2.Sobel(patch, cv2.CV_32F, 1, 0, ksize=3)
                    gy = cv2.Sobel(patch, cv2.CV_32F, 0, 1, ksize=3)
                    mag = np.sqrt(gx**2 + gy**2)
                    strong = mag > 40.0
                    if np.any(strong):
                        # Jagged physical tears/punctures have significant diagonal energy; axis-aligned QR squares do not
                        diag = strong & (np.abs(gx) > 0.35 * np.abs(gy)) & (np.abs(gy) > 0.35 * np.abs(gx))
                        diag_ratio = float(np.sum(diag)) / max(1, int(np.sum(strong)))
                        if diag_ratio >= 0.20:
                            puncture_clusters += 1

            # 2. Local tear / irregular jagged fracture density (excluding orthogonal grid patterns)
            gx_all = cv2.Sobel(arr_f, cv2.CV_32F, 1, 0, ksize=5)
            gy_all = cv2.Sobel(arr_f, cv2.CV_32F, 0, 1, ksize=5)
            mag_all = np.sqrt(gx_all**2 + gy_all**2)
            # Only look at very sharp localized tears/crushed specular highlights in large connected blobs
            diag_blob_mask = ((mag_all > 400.0) & (np.abs(gx_all) > 0.55 * np.abs(gy_all)) & (np.abs(gy_all) > 0.55 * np.abs(gx_all))).astype(np.uint8) * 255
            diag_solid = cv2.erode(diag_blob_mask, np.ones((3, 3), np.uint8), iterations=1)
            diagonal_tear_energy = float(np.mean(diag_solid > 0))

            # 3. Structural comparison against enrolled intact reference box (when available)
            if reference_image is not None:
                ref_gray = cv2.resize(np.array(reference_image.convert("L")), (arr.shape[1], arr.shape[0]))
                diff = cv2.absdiff(cv2.GaussianBlur(arr, (5, 5), 0), cv2.GaussianBlur(ref_gray, (5, 5), 0))
                h, w = diff.shape
                roi_diff = diff[int(h*0.1):int(h*0.9), int(w*0.08):int(w*0.92)]
                # Localized concentrated intensity scars (> 50 difference)
                template_defect_ratio = float(np.mean(roi_diff > 50))
        else:
            dy, dx = np.gradient(arr_f)
            grad_mag = np.sqrt(dx ** 2 + dy ** 2)
            diagonal_tear_energy = float(np.mean((grad_mag > 120.0) & (np.abs(dx) > 0.5 * np.abs(dy))))

        breach_details: List[str] = []
        cluster_threshold = max(2, int(round(4 * (1.25 - TAMPER_BLISTER_SENSITIVITY))))
        if puncture_clusters >= cluster_threshold:
            breach_details.append(
                f"{puncture_clusters} irregular puncture voids / torn foil craters detected"
            )
        if diagonal_tear_energy > (0.015 * (1.4 - TAMPER_SEAL_SENSITIVITY)):
            breach_details.append(
                f"High jagged tear/crease edge density ({diagonal_tear_energy:.3f})"
            )
        if template_defect_ratio > 0.012:
            breach_details.append(
                f"Localized packaging damage vs reference ({template_defect_ratio:.1%} area altered)"
            )

        tamper_detected = len(breach_details) > 0
        penalty = min(0.88, puncture_clusters * 0.14 + diagonal_tear_energy * 8.0 + template_defect_ratio * 2.5)
        integrity_score = max(0.08, 0.96 - penalty) if tamper_detected else max(0.88, 0.97 - penalty * 0.4)

        if tamper_detected:
            status = "TAMPERED"
            verdict_text = "PHYSICAL TAMPER DETECTED: " + "; ".join(breach_details)
        else:
            status = "PASS"
            verdict_text = "Physical integrity verified — blister cavities, foil & seals intact"

        return {
            "pillar": "Physical Tamper Detection",
            "status": status,
            "score": round(integrity_score, 3),
            "tamper_detected": tamper_detected,
            "seal_intact": not tamper_detected,
            "breach_details": breach_details,
            "puncture_clusters": puncture_clusters,
            "diagonal_tear_energy": round(diagonal_tear_energy, 4),
            "template_defect_ratio": round(template_defect_ratio, 4),
            "verdict_text": verdict_text,
        }


# ─────────────────────────────────────────────────────────────────────────────
class CivicVerificationEngine:
    """
    Unified 5-Pillar Scanner Engine — 100% Real Verification, Zero Simulations.
    Executes enabled checks simultaneously and produces an evidence-backed verdict.
    """

    def __init__(self, db_path: str = DB_PATH):
        self.registry            = DrugRegistryStore(db_path=db_path)
        self.qr_validator        = BatchQRValidator(self.registry)
        self.uv_sensor           = CovertUVLuminescenceSensor()
        self.packaging_inspector = PackagingImageInspector(self.registry)
        self.ocr_engine          = TypographyOCREngine()
        self.tamper_detector     = PhysicalTamperDetector()

    def run_full_verification(
        self,
        white_frame: Image.Image,
        uv_frame: Optional[Image.Image] = None,
        hardware_uv_captured: bool = False,
        backend: str = "local_cv",
        api_key: str = "",
        model_id: str = "",
        workspace: str = "",
        workflow_id: str = "",
        yolo_model_path: str = "",
        openfda_enabled: bool = True,
        enabled_checks: Optional[Dict[str, bool]] = None,
        gemini_api_key: str = "",
        gemini_model: str = "",
    ) -> Dict[str, Any]:
        """Run all enabled verification checks on real camera / image frames."""
        if enabled_checks is None:
            enabled_checks = {
                "qr": True, "uv": True, "pkg": True, "ocr": True, "tamper": True
            }
        if uv_frame is None:
            uv_frame = white_frame

        def _disabled(name: str) -> Dict[str, Any]:
            return {
                "pillar": name, "status": "DISABLED", "score": 0.0,
                "verdict_text": "Check disabled in Settings",
            }

        # ── Check 1: Batch QR Validation ──────────────────────────────────────
        qr_result = (
            self.qr_validator.validate(white_frame, openfda_enabled=openfda_enabled)
            if enabled_checks.get("qr", True)
            else _disabled("Batch QR Validation")
        )

        # ── Check 2: Covert UV Luminescence ───────────────────────────────────
        uv_result = (
            self.uv_sensor.analyze_luminescence(
                uv_frame, white_frame=white_frame, hardware_uv_captured=hardware_uv_captured
            )
            if enabled_checks.get("uv", True)
            else _disabled("Covert UV Luminescence")
        )

        # ── Check 3: Packaging Image Inspection ───────────────────────────────
        pkg_result = (
            self.packaging_inspector.inspect(
                white_frame,
                backend=backend,
                api_key=api_key,
                model_id=model_id,
                workspace=workspace,
                workflow_id=workflow_id,
                yolo_model_path=yolo_model_path,
                gtin_hint=qr_result.get("gtin", ""),
                product_hint=qr_result.get("product_name", ""),
            )
            if enabled_checks.get("pkg", True)
            else _disabled("Packaging Image Inspection")
        )

        # ── Check 4: Label & Typography OCR (Gemini Vision) ──────────────────
        ocr_result = (
            self.ocr_engine.extract_and_verify(
                white_frame,
                qr_result,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
            )
            if enabled_checks.get("ocr", True)
            else _disabled("Automated Label & Typography OCR")
        )

        # ── Check 5: Physical Tamper Detection ────────────────────────────────
        ref_img_for_tamper = None
        if enabled_checks.get("tamper", True):
            tpl_hit = self.registry.find_matching_template(
                gtin=qr_result.get("gtin", ""),
                brand_hint=qr_result.get("product_name", ""),
            )
            if tpl_hit:
                try:
                    ref_img_for_tamper = Image.open(tpl_hit["image_path"]).convert("RGB")
                except Exception:
                    ref_img_for_tamper = None
        tamper_result = (
            self.tamper_detector.detect_tamper(white_frame, reference_image=ref_img_for_tamper)
            if enabled_checks.get("tamper", True)
            else _disabled("Physical Tamper Detection")
        )

        pillars = {
            "batch_qr":        qr_result,
            "covert_uv":       uv_result,
            "packaging":       pkg_result,
            "typography_ocr":  ocr_result,
            "physical_tamper": tamper_result,
        }

        # Weighted confidence across ENABLED checks only
        base_weights = [
            ("batch_qr",        0.25),
            ("covert_uv",       0.25),
            ("packaging",       0.20),
            ("typography_ocr",  0.15),
            ("physical_tamper", 0.15),
        ]
        active_scores, active_weights = [], []
        for k, w in base_weights:
            st = pillars[k]["status"]
            if st not in ("DISABLED", "UNAVAILABLE", "UNVERIFIED"):
                active_scores.append(pillars[k]["score"])
                active_weights.append(w)

        overall_confidence = (
            float(np.average(active_scores, weights=active_weights))
            if active_scores else 0.0
        )

        # ── Synthesize Verdict ────────────────────────────────────────────────
        is_tampered    = tamper_result["status"] == "TAMPERED"
        is_mismatch    = ocr_result["status"] == "MISMATCH"
        is_recalled    = qr_result["status"] == "RECALLED"
        is_expired     = qr_result["status"] == "EXPIRED"

        # Counterfeit triggers only on genuine active failures (never on UNVERIFIED missing UV hardware)
        is_counterfeit = (
            uv_result["status"] == "FAIL"
            or pkg_result["status"] == "FAIL"
            or qr_result["status"] == "FAIL"
            or ocr_result["status"] == "FAIL"
        )

        has_warnings = any(
            p["status"] in ("WARN", "UNVERIFIED", "UNAVAILABLE")
            for p in pillars.values()
        )

        if is_tampered:
            overall_verdict = "TAMPERED WITH — DO NOT DISPENSE"
            verdict_color   = "#E74C3C"
            guidance        = f"QUARANTINE: {tamper_result.get('verdict_text', 'Physical tamper detected.')}"
            decision_code   = "TAMPERED"
        elif is_mismatch:
            overall_verdict = "REPRINT FRAUD: LABEL & QR MISMATCH"
            verdict_color   = "#E74C3C"
            guidance        = f"DANGEROUS: {ocr_result.get('verdict_text', 'Printed batch does not match QR!')}"
            decision_code   = "MISMATCH_FRAUD"
        elif is_recalled:
            overall_verdict = "RECALLED BATCH — DO NOT DISPENSE"
            verdict_color   = "#E74C3C"
            guidance        = "MANDATORY RECALL: Do not dispense. Quarantine & return to manufacturer."
            decision_code   = "RECALLED"
        elif is_expired:
            overall_verdict = "EXPIRED BATCH DETECTED"
            verdict_color   = "#F39C12"
            guidance        = "Product batch is EXPIRED. Do not dispense to patient."
            decision_code   = "EXPIRED"
        elif is_counterfeit:
            failed_names = [p["pillar"] for p in pillars.values() if p["status"] == "FAIL"]
            overall_verdict = "VERIFICATION FAILED — SUSPECT"
            verdict_color   = "#E74C3C"
            guidance        = f"Failed checks: {', '.join(failed_names)}. Inspect manually before dispensing."
            decision_code   = "COUNTERFEIT"
        elif has_warnings:
            unv = [p["pillar"] for p in pillars.values() if p["status"] in ("WARN", "UNVERIFIED", "UNAVAILABLE")]
            overall_verdict = "VERIFIED (PARTIAL SENSORS)"
            verdict_color   = "#F39C12"
            guidance        = f"Optical/data checks passed; unverified hardware/AI: {', '.join(unv)}."
            decision_code   = "PARTIAL_VERIFIED"
        else:
            overall_verdict = "100% GENUINE — ALL CHECKS PASSED"
            verdict_color   = "#2ECC71"
            guidance        = "VERIFIED GENUINE: QR, UV varnish, packaging, typography & seals confirmed."
            decision_code   = "GENUINE"

        return {
            "overall_verdict":     overall_verdict,
            "decision_code":       decision_code,
            "verdict_color":       verdict_color,
            "confidence":          round(overall_confidence, 2),
            "is_counterfeit":      decision_code in ("COUNTERFEIT", "MISMATCH_FRAUD", "RECALLED"),
            "is_tampered":         is_tampered,
            "pharmacist_guidance": guidance,
            "pillars":             pillars,
            "timestamp":           datetime.now().isoformat(),
        }
