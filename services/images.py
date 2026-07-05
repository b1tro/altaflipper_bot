from __future__ import annotations

import logging
import os
import xml.etree.ElementTree as ET
from typing import Optional

log = logging.getLogger(__name__)

_BOT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_IMAGES_XML = os.path.join(_BOT_ROOT, "images.xml")
_IMAGES_DIR = os.path.join(_BOT_ROOT, "images")

_key_to_path: dict[str, str] = {}
_loaded = False
_file_id_cache: dict[str, str] = {}

def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    if not os.path.exists(_IMAGES_XML):
        log.warning("images.xml not found at %s", _IMAGES_XML)
        return
    try:
        tree = ET.parse(_IMAGES_XML)
        root = tree.getroot()
        for node in root.findall("s"):
            key = (node.get("key") or "").strip()
            value = (node.text or "").strip()
            if key and value:
                _key_to_path[key] = value
    except Exception as exc:
        log.warning("images.xml parse failed: %s", exc)

def get_path(key: str) -> Optional[str]:
    _load()
    fname = _key_to_path.get(key)
    if not fname:
        return None
    full = os.path.join(_IMAGES_DIR, fname)
    return full if os.path.exists(full) else None

def get_cached_file_id(key: str) -> Optional[str]:
    return _file_id_cache.get(key)

def cache_file_id(key: str, file_id: str) -> None:
    if key and file_id:
        _file_id_cache[key] = file_id
