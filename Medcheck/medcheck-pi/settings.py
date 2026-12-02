# settings.py – Centralised application settings using QSettings
# =============================================================================
# Persists user preferences cleanly across Windows (Registry) and Linux/Pi.
# Strictly no simulation backend — all backends perform real analysis.
# =============================================================================

import os
import json
from typing import Dict, Any
from PyQt6.QtCore import QSettings

VALID_BACKENDS = {"roboflow", "roboflow_workflow", "yolo", "local_cv"}


class AppSettings:
    """Utility class for persisting user preferences via QSettings."""

    _instance = None
    _ORG = "itzme"
    _APP = "MedcheckPi"

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._settings = QSettings(cls._ORG, cls._APP)
        return cls._instance

    # ---------------------------------------------------------------------
    # Backend selection: "roboflow", "roboflow_workflow", "yolo", "local_cv"
    # ---------------------------------------------------------------------
    def get_backend(self) -> str:
        """Return selected AI backend, migrating any legacy simulation setting."""
        default = "roboflow" if self.get_roboflow_api_key() else "local_cv"
        val = self._settings.value("backend", default, type=str)
        if val not in VALID_BACKENDS:
            val = default
            self._settings.setValue("backend", val)
        return val

    def set_backend(self, backend: str) -> None:
        if backend not in VALID_BACKENDS:
            raise ValueError(f"Invalid backend '{backend}'. Valid options: {sorted(VALID_BACKENDS)}")
        self._settings.setValue("backend", backend)

    # ---------------------------------------------------------------------
    # Roboflow credentials & configuration (env vars take precedence)
    # ---------------------------------------------------------------------
    def is_roboflow_key_from_env(self) -> bool:
        return bool(os.getenv("ROBOFLOW_API_KEY", "").strip())

    def get_roboflow_api_key(self) -> str:
        env_key = os.getenv("ROBOFLOW_API_KEY", "").strip()
        if env_key:
            return env_key
        return self._settings.value("roboflow_api_key", "", type=str).strip()

    def set_roboflow_api_key(self, key: str) -> None:
        self._settings.setValue("roboflow_api_key", key.strip())

    def get_roboflow_workspace(self) -> str:
        env_ws = os.getenv("ROBOFLOW_WORKSPACE", "").strip()
        if env_ws:
            return env_ws
        return self._settings.value("roboflow_workspace", "", type=str).strip()

    def set_roboflow_workspace(self, workspace: str) -> None:
        self._settings.setValue("roboflow_workspace", workspace.strip())

    def get_roboflow_model(self) -> str:
        env_model = os.getenv("ROBOFLOW_MODEL", "").strip()
        if env_model:
            return env_model
        return self._settings.value("roboflow_model", "", type=str).strip()

    def set_roboflow_model(self, model: str) -> None:
        self._settings.setValue("roboflow_model", model.strip())

    def get_roboflow_workflow_id(self) -> str:
        env_wf = os.getenv("ROBOFLOW_WORKFLOW_ID", "").strip()
        if env_wf:
            return env_wf
        return self._settings.value("roboflow_workflow_id", "", type=str).strip()

    def set_roboflow_workflow_id(self, workflow_id: str) -> None:
        self._settings.setValue("roboflow_workflow_id", workflow_id.strip())

    # ---------------------------------------------------------------------
    # Local YOLO model path
    # ---------------------------------------------------------------------
    def get_yolo_model_path(self) -> str:
        env_path = os.getenv("YOLO_MODEL_PATH", "").strip()
        if env_path:
            return env_path
        return self._settings.value("yolo_model_path", "", type=str).strip()

    def set_yolo_model_path(self, path: str) -> None:
        self._settings.setValue("yolo_model_path", path.strip())

    # ---------------------------------------------------------------------
    # Google Gemini Vision OCR credentials
    # ---------------------------------------------------------------------
    def is_gemini_key_from_env(self) -> bool:
        return bool(os.getenv("GEMINI_API_KEY", "").strip())

    def get_gemini_api_key(self) -> str:
        env_key = os.getenv("GEMINI_API_KEY", "").strip()
        if env_key:
            return env_key
        saved = self._settings.value("gemini_api_key", "", type=str).strip()
        if saved:
            return saved
        try:
            from config import GEMINI_API_KEY as _CFG_GEMINI_KEY
            return (_CFG_GEMINI_KEY or "").strip()
        except Exception:
            return ""

    def set_gemini_api_key(self, key: str) -> None:
        self._settings.setValue("gemini_api_key", key.strip())

    def get_gemini_model(self) -> str:
        env_model = os.getenv("GEMINI_MODEL", "").strip()
        if env_model:
            return env_model
        return self._settings.value("gemini_model", "gemini-2.5-flash", type=str).strip() or "gemini-2.5-flash"

    def set_gemini_model(self, model: str) -> None:
        self._settings.setValue("gemini_model", (model or "gemini-2.5-flash").strip())

    # ---------------------------------------------------------------------
    # Civic sync & online OpenFDA lookup
    # ---------------------------------------------------------------------
    def is_sync_enabled(self) -> bool:
        return self._settings.value("civic_sync_enabled", False, type=bool)

    def set_sync_enabled(self, enabled: bool) -> None:
        self._settings.setValue("civic_sync_enabled", bool(enabled))

    def get_sync_endpoint(self) -> str:
        env_ep = os.getenv("CIVIC_SYNC_ENDPOINT", "").strip()
        if env_ep:
            return env_ep
        return self._settings.value("civic_sync_endpoint", "", type=str).strip()

    def set_sync_endpoint(self, url: str) -> None:
        self._settings.setValue("civic_sync_endpoint", url.strip())

    def is_openfda_enabled(self) -> bool:
        return self._settings.value("openfda_enabled", True, type=bool)

    def set_openfda_enabled(self, enabled: bool) -> None:
        self._settings.setValue("openfda_enabled", bool(enabled))

    # ---------------------------------------------------------------------
    # Theme selection: "dark", "light"
    # ---------------------------------------------------------------------
    def get_theme(self) -> str:
        return self._settings.value("theme", "dark", type=str)

    def set_theme(self, theme: str) -> None:
        if theme not in {"dark", "light"}:
            theme = "dark"
        self._settings.setValue("theme", theme)

    # ---------------------------------------------------------------------
    # Touchscreen calibration offset persistence
    # ---------------------------------------------------------------------
    def get_touch_calibration(self) -> Dict[str, Any]:
        raw = self._settings.value("touch_calibration", "", type=str)
        if not raw:
            return {"dx": 0.0, "dy": 0.0, "calibrated_at": ""}
        try:
            return json.loads(raw)
        except Exception:
            return {"dx": 0.0, "dy": 0.0, "calibrated_at": ""}

    def set_touch_calibration(self, data: Dict[str, Any]) -> None:
        self._settings.setValue("touch_calibration", json.dumps(data))

    # ---------------------------------------------------------------------
    # Five Essential Checks Toggles
    # ---------------------------------------------------------------------
    def is_qr_check_enabled(self) -> bool:
        return self._settings.value("check_qr", True, type=bool)

    def set_qr_check_enabled(self, enabled: bool) -> None:
        self._settings.setValue("check_qr", bool(enabled))

    def is_uv_check_enabled(self) -> bool:
        return self._settings.value("check_uv", True, type=bool)

    def set_uv_check_enabled(self, enabled: bool) -> None:
        self._settings.setValue("check_uv", bool(enabled))

    def is_pkg_check_enabled(self) -> bool:
        return self._settings.value("check_pkg", True, type=bool)

    def set_pkg_check_enabled(self, enabled: bool) -> None:
        self._settings.setValue("check_pkg", bool(enabled))

    def is_ocr_check_enabled(self) -> bool:
        return self._settings.value("check_ocr", True, type=bool)

    def set_ocr_check_enabled(self, enabled: bool) -> None:
        self._settings.setValue("check_ocr", bool(enabled))

    def is_tamper_check_enabled(self) -> bool:
        return self._settings.value("check_tamper", True, type=bool)

    def set_tamper_check_enabled(self, enabled: bool) -> None:
        self._settings.setValue("check_tamper", bool(enabled))
