"""
Publication profile loader and matching helpers.
Loads structured static positioning, strengths, flagship columns, and section rules
from profiles.json without external YAML dependencies.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


PROFILES_JSON_PATH = Path(__file__).with_name("profiles.json")


@lru_cache(maxsize=1)
def load_profiles() -> Dict[str, Any]:
    with open(PROFILES_JSON_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def get_publication_profile(
    pub_name: str,
    profiles: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Lookup publication profile dict by canonical name."""
    cfg = profiles if profiles is not None else load_profiles()
    pubs = cfg.get("publications", {})
    if pub_name in pubs:
        return pubs[pub_name]
    lower_target = (pub_name or "").strip().lower()
    for name, pdata in pubs.items():
        if name.lower() == lower_target:
            return pdata
    return None


def match_publication_profile(
    filename: str,
    profiles: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Match PDF filename to canonical publication name and profile dict."""
    cfg = profiles if profiles is not None else load_profiles()
    pubs = cfg.get("publications", {})
    name_lower = filename.lower()
    name_norm = name_lower.replace("-", " ").replace("_", " ")

    candidates: List[Tuple[str, str, Dict[str, Any]]] = []
    for pub_name, pub_data in pubs.items():
        for alias in pub_data.get("aliases", []):
            candidates.append((alias.lower(), pub_name, pub_data))

    candidates.sort(key=lambda x: len(x[0]), reverse=True)
    for alias, pub_name, pub_data in candidates:
        if alias in name_lower or alias in name_norm:
            return pub_name, pub_data
    return None
