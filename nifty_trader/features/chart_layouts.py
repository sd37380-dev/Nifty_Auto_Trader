"""
Server-side Chart Layout persistence store.

Saves and restores full chart workspace configurations (single/quad view,
symbols, timeframes, chart style, indicators, CPR & Next-Day CPR settings,
candlestick pattern filters, and optional theme) to JSON on disk.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional
import uuid


class ChartLayoutStore:
    """Thread-safe JSON store for named chart layouts."""

    def __init__(self, store_path: Path):
        self.store_path = Path(store_path)
        self._lock = threading.Lock()

    def _read_all_unlocked(self) -> Dict[str, Any]:
        if not self.store_path.exists():
            return {"layouts": []}
        try:
            raw = self.store_path.read_text(encoding="utf-8")
            data = json.loads(raw) if raw.strip() else {}
            layouts = data.get("layouts")
            if isinstance(layouts, list):
                return {"layouts": layouts}
        except Exception:
            pass
        return {"layouts": []}

    def _write_all_unlocked(self, data: Dict[str, Any]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.store_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp_path.replace(self.store_path)

    def list_layouts(self) -> List[Dict[str, Any]]:
        with self._lock:
            layouts = list(self._read_all_unlocked().get("layouts", []))
        layouts.sort(key=lambda x: str(x.get("updatedAt") or x.get("savedAt") or ""), reverse=True)
        return layouts

    def get_layout(self, layout_id: str) -> Optional[Dict[str, Any]]:
        target = str(layout_id or "").strip()
        if not target:
            return None
        with self._lock:
            for item in self._read_all_unlocked().get("layouts", []):
                if str(item.get("id")) == target:
                    return dict(item)
        return None

    def save_layout(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("Layout name is required")
        name = name[:80]

        layout_id = str(payload.get("id") or "").strip()
        if not layout_id:
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "layout"
            layout_id = f"{slug}-{uuid.uuid4().hex[:6]}"

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        layout_view = str(payload.get("layoutView") or "single").lower()
        if layout_view not in ("single", "quad"):
            layout_view = "single"

        quad_symbols = payload.get("quadSymbols")
        if not isinstance(quad_symbols, list) or len(quad_symbols) != 4:
            quad_symbols = ["NIFTY", "BANKNIFTY", "GIFT NIFTY", "SENSEX"]
        else:
            quad_symbols = [str(s) for s in quad_symbols]

        quad_intervals = payload.get("quadIntervals")
        if not isinstance(quad_intervals, list) or len(quad_intervals) != 4:
            quad_intervals = ["5m", "5m", "5m", "5m"]
        else:
            quad_intervals = [str(tf) for tf in quad_intervals]

        entry: Dict[str, Any] = {
            "id": layout_id,
            "name": name,
            "layoutView": layout_view,
            "symbol": str(payload.get("symbol") or "NIFTY_FUT"),
            "interval": str(payload.get("interval") or "5m"),
            "chartType": str(payload.get("chartType") or "candles"),
            "volCandleThresh": int(payload.get("volCandleThresh") or 10000),
            "quadSymbols": quad_symbols,
            "quadIntervals": quad_intervals,
            "indicators": payload.get("indicators") if isinstance(payload.get("indicators"), dict) else {},
            "cprPrefs": payload.get("cprPrefs") if isinstance(payload.get("cprPrefs"), dict) else {},
            "candlePatternPrefs": payload.get("candlePatternPrefs") if isinstance(payload.get("candlePatternPrefs"), dict) else {},
            "theme": "light" if str(payload.get("theme") or "dark").lower() == "light" else "dark",
            "updatedAt": now_iso,
        }

        with self._lock:
            data = self._read_all_unlocked()
            layouts = data.get("layouts", [])
            replaced = False
            for idx, existing in enumerate(layouts):
                if str(existing.get("id")) == layout_id or str(existing.get("name", "")).strip().lower() == name.lower():
                    entry["id"] = str(existing.get("id") or layout_id)
                    entry["savedAt"] = str(existing.get("savedAt") or now_iso)
                    layouts[idx] = entry
                    replaced = True
                    break
            if not replaced:
                entry["savedAt"] = now_iso
                layouts.append(entry)
            data["layouts"] = layouts
            self._write_all_unlocked(data)

        return entry

    def delete_layout(self, layout_id: str) -> bool:
        target = str(layout_id or "").strip()
        if not target:
            return False
        with self._lock:
            data = self._read_all_unlocked()
            layouts = data.get("layouts", [])
            next_layouts = [x for x in layouts if str(x.get("id")) != target]
            if len(next_layouts) == len(layouts):
                return False
            data["layouts"] = next_layouts
            self._write_all_unlocked(data)
            return True
