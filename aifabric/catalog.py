"""Load the switch / platform / price catalogs shipped in aifabric/data."""
from __future__ import annotations

import copy
import os
from typing import Any, Dict, List, Optional

import yaml

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")


class CatalogError(ValueError):
    pass


def _load(name: str, path: Optional[str] = None) -> Dict[str, Any]:
    path = path or os.path.join(DATA_DIR, name)
    with open(path) as fh:
        return yaml.safe_load(fh) or {}


class PortGroup:
    def __init__(self, d: Dict[str, Any]):
        self.count = int(d["count"])
        self.speed = int(d["speed"])
        self.cage = d["cage"]
        self.lane_gbps = int(d.get("lane_gbps", 100))
        self.breakout = [int(x) for x in d.get("breakout", [])]
        self.role = d.get("role")
        self.connector = d.get("connector")      # fixed faceplate connector (CPO), else None

    def split_factor(self, speed: int) -> Optional[int]:
        """How many links of `speed` one faceplate port yields, or None if unsupported."""
        if speed == self.speed:
            return 1
        if speed > self.speed or self.speed % speed:
            return None
        f = self.speed // speed
        return f if f in self.breakout else None

    def to_dict(self) -> Dict[str, Any]:
        return {"count": self.count, "speed": self.speed, "cage": self.cage,
                "lane_gbps": self.lane_gbps, "breakout": self.breakout, "role": self.role,
                "connector": self.connector}


class Switch:
    def __init__(self, model: str, d: Dict[str, Any]):
        self.model = model
        self.raw = d
        self.description = d.get("description", "")
        self.asic = d.get("asic", "")
        self.generation = d.get("generation", "")
        self.ru = int(d.get("ru", 1))
        self.cooling = d.get("cooling", "air")
        self.heatsink = d.get("heatsink", "finned")
        self.nos = d.get("nos", "")
        self.power_w = d.get("power_w")
        self.roles = d.get("roles", [])
        self.ports = [PortGroup(p) for p in d["ports"]]

    def group(self, role: str) -> Optional[PortGroup]:
        for g in self.ports:
            if g.role == role:
                return g
        return None

    @property
    def uniform(self) -> PortGroup:
        """The un-pinned port group (for switches with a single uniform group)."""
        free = [g for g in self.ports if g.role is None]
        if len(free) != 1:
            raise CatalogError(f"{self.model} has no single uniform port group")
        return free[0]

    def is_uniform(self) -> bool:
        return len(self.ports) == 1 and self.ports[0].role is None

    def to_dict(self) -> Dict[str, Any]:
        return {"model": self.model, "description": self.description, "asic": self.asic,
                "optics": self.raw.get("optics", ""),
                "generation": self.generation, "ru": self.ru, "cooling": self.cooling,
                "roles": self.roles, "ports": [p.to_dict() for p in self.ports]}


class Catalog:
    def __init__(self, switches_path: Optional[str] = None, platforms_path: Optional[str] = None,
                 prices_path: Optional[str] = None):
        raw = _load("switches.yaml", switches_path)
        sw = raw["switches"]
        self.switches = {k: Switch(k, v) for k, v in sw.items()}
        self.aliases = raw.get("aliases") or {}
        self.platforms = _load("platforms.yaml", platforms_path)["platforms"]
        self.prices = (_load("prices.yaml", prices_path).get("prices") or {})

    def switch(self, model: str) -> Switch:
        model = self.aliases.get(model, model)
        if model not in self.switches:
            raise CatalogError(f"Unknown switch '{model}'. Known: {', '.join(self.switches)}")
        return self.switches[model]

    def platform(self, key: str, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if key not in self.platforms:
            raise CatalogError(f"Unknown platform '{key}'. Known: {', '.join(self.platforms)}")
        p = copy.deepcopy(self.platforms[key])
        p["key"] = key
        for k, v in (overrides or {}).items():
            if isinstance(v, dict) and isinstance(p.get(k), dict):
                p[k].update(v)
            else:
                p[k] = v
        return p

    def price(self, part: str) -> Optional[float]:
        v = self.prices.get(part)
        return float(v) if v not in (None, "") else None

    def summary(self) -> Dict[str, List[Dict[str, Any]]]:
        return {
            "switches": [s.to_dict() for s in self.switches.values()],
            "platforms": [dict(key=k, **{kk: vv for kk, vv in v.items()})
                          for k, v in self.platforms.items()],
        }
