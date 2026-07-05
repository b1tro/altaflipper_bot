from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Optional

SCRIPT_FILES: tuple[str, ...] = ("altaflipper.py", "mexc_private_ws.py", "requirements.txt")

CACHE_DIR: Path = Path(__file__).resolve().parent.parent / "scripts_cache"
_META_FILE: Path = CACHE_DIR / "meta.json"
_lock = asyncio.Lock()

def _ensure_dir() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

def _read_meta() -> dict:
    if not _META_FILE.exists():
        return {}
    try:
        return json.loads(_META_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _write_meta(meta: dict) -> None:
    _ensure_dir()
    _META_FILE.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def file_path(name: str) -> Path:
    if name not in SCRIPT_FILES:
        raise ValueError(f"unknown script: {name}")
    return CACHE_DIR / name

def is_present(name: str) -> bool:
    return file_path(name).exists()

def info(name: str) -> Optional[dict]:
    if not is_present(name):
        return None
    meta = _read_meta().get(name)
    if not meta:
        
        data = file_path(name).read_bytes()
        meta = {"sha256": _sha256(data), "size": len(data),
                "uploaded_at": file_path(name).stat().st_mtime}
        all_meta = _read_meta()
        all_meta[name] = meta
        _write_meta(all_meta)
    return meta

def all_info() -> dict[str, Optional[dict]]:
    return {n: info(n) for n in SCRIPT_FILES}

def all_present() -> bool:
    return all(is_present(n) for n in SCRIPT_FILES)

def missing() -> list[str]:
    return [n for n in SCRIPT_FILES if not is_present(n)]

async def save(name: str, content: bytes) -> dict:
    if name not in SCRIPT_FILES:
        raise ValueError(name)
    async with _lock:
        _ensure_dir()
        path = file_path(name)
        path.write_bytes(content)
        meta = _read_meta()
        meta[name] = {
            "sha256": _sha256(content),
            "size": len(content),
            "uploaded_at": time.time(),
        }
        _write_meta(meta)
        return meta[name]
