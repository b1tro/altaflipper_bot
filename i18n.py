from pathlib import Path
from xml.etree import ElementTree as ET

_LOCALES_DIR = Path(__file__).parent / "locales"
_DATA: dict[str, dict[str, str]] = {}
DEFAULT_LANG = "ru"
SUPPORTED = ("ru", "uk", "en")

def _load() -> None:
    for lang in SUPPORTED:
        path = _LOCALES_DIR / f"{lang}.xml"
        tree = ET.parse(path)
        root = tree.getroot()
        bag: dict[str, str] = {}
        for item in root.findall("s"):
            xml = ET.tostring(item, encoding="unicode")
            start = xml.find(">") + 1
            end = xml.rfind("</")
            bag[item.get("key")] = xml[start:end]
        _DATA[lang] = bag

def t(lang: str, key: str, **kwargs) -> str:
    if not _DATA:
        _load()
    bag = _DATA.get(lang) or _DATA.get(DEFAULT_LANG, {})
    text = bag.get(key) or _DATA.get(DEFAULT_LANG, {}).get(key) or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text

_load()
