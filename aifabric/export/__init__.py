"""Exporters (xlsx, markdown, svg, pdf / pptx) and the file naming they share."""
from __future__ import annotations

import re
from typing import Any, Dict


def _safe(s: str) -> str:
    """Spaces and anything unsafe in a file name (or a Content-Disposition header) -> '-'."""
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9._-]+", "-", str(s or ""))).strip("-._")


# Every exported/downloaded file starts with this (project "AI Fabric", customer "TG").
FILE_PREFIX = "AI_Fabric_TG"
_PREFIX_KEYS = {"aifabric", "tg", "aifabrictg"}


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def file_stem(cfg: Dict[str, Any]) -> str:
    """Base name for every exported file: 'AI_Fabric_TG' then the design's '<Project-Name>_<Customer>'
    (a part left off when blank, already in the prefix, or the customer already in the project name),
    e.g. 'AI_Fabric_TG_Helios-140-racks_Acme-Cloud-bom.xlsx'."""
    p = (cfg or {}).get("project") or {}
    name, cust = _safe(p.get("name")), _safe(p.get("customer"))
    if _key(name) in _PREFIX_KEYS:
        name = ""
    if _key(cust) in _PREFIX_KEYS or (cust and cust.lower() in name.lower()):
        cust = ""
    return "_".join(x for x in (FILE_PREFIX, name, cust) if x)
