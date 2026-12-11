"""Exporters (xlsx, markdown, svg, pdf / pptx) and the file naming they share."""
from __future__ import annotations

import re
from typing import Any, Dict


def _safe(s: str) -> str:
    """Spaces and anything unsafe in a file name (or a Content-Disposition header) -> '-'."""
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9._-]+", "-", str(s or ""))).strip("-._")


def file_stem(cfg: Dict[str, Any]) -> str:
    """Base name for every exported file: '<Project-Name>_<Customer>' (customer left off when blank or
    already part of the project name), e.g. 'Helios-140-racks_Acme-Cloud-bom.xlsx'."""
    p = (cfg or {}).get("project") or {}
    name, cust = _safe(p.get("name")), _safe(p.get("customer"))
    if cust and cust.lower() in name.lower():
        cust = ""
    return "_".join(x for x in (name, cust) if x) or "design"
