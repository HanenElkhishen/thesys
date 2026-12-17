"""Source registry: the single validated list of usable sources.

The registry is generated from the corrected/evaluated source directory.
Each entry belongs to exactly one category/section and names the generic
adapter that reads it, so adding a source is configuration, not new code.
"""
import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from extractors import ADAPTERS
from schemas import CATEGORY_KEYS

ACCESS_TYPES = ("Public", "Login", "CR", "Subscription", "Unknown")
PUBLISHER_TYPES = ("Official", "Aggregator")


@dataclass
class Source:
    id: str
    name: str
    category: str
    url: str
    adapter: str = "html_listing"
    access: str = "Public"
    publisher_type: str = "Official"
    priority: int = 2
    schedule: str = "daily"
    enabled: bool = True
    tls_warning_verified: bool = False
    config: dict = field(default_factory=dict)
    notes: str = ""

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Registry entry must be an object.")
        source = cls(
            id=str(data.get("id", "")).strip(),
            name=str(data.get("name", "")).strip(),
            category=str(data.get("category", "")).strip(),
            url=str(data.get("url", "")).strip(),
            adapter=str(data.get("adapter", "html_listing")).strip(),
            access=str(data.get("access", "Public")).strip(),
            publisher_type=str(data.get("publisher_type", "Official")).strip(),
            priority=data.get("priority", 2),
            schedule=str(data.get("schedule", "daily")).strip(),
            enabled=bool(data.get("enabled", True)),
            tls_warning_verified=bool(data.get("tls_warning_verified", False)),
            config=data.get("config") or {},
            notes=str(data.get("notes", "")),
        )
        source.validate()
        return source

    def validate(self):
        if not self.id or not self.name:
            raise ValueError("Registry entry needs id and name.")
        if self.category not in CATEGORY_KEYS:
            raise ValueError(f"{self.id}: unknown category {self.category!r}")
        parts = urlsplit(self.url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError(f"{self.id}: url must be an absolute http(s) URL")
        if self.adapter not in ADAPTERS:
            raise ValueError(f"{self.id}: unknown adapter {self.adapter!r}")
        if self.access not in ACCESS_TYPES:
            raise ValueError(f"{self.id}: unknown access {self.access!r}")
        if self.publisher_type not in PUBLISHER_TYPES:
            raise ValueError(f"{self.id}: unknown publisher_type {self.publisher_type!r}")
        if self.priority not in (1, 2, 3):
            raise ValueError(f"{self.id}: priority must be 1, 2 or 3")
        if not isinstance(self.config, dict):
            raise ValueError(f"{self.id}: config must be an object")
        return self

    @property
    def key(self):
        return (self.category, self.id)

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "category": self.category, "url": self.url,
            "adapter": self.adapter, "access": self.access,
            "publisher_type": self.publisher_type, "priority": self.priority,
            "schedule": self.schedule, "enabled": self.enabled,
            "tls_warning_verified": self.tls_warning_verified,
            "config": self.config, "notes": self.notes,
        }


def load_registry(path):
    """Load and validate a registry JSON file (list, or {"sources": [...]})."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("sources", []) if isinstance(data, dict) else data
    sources, seen = [], set()
    for entry in entries:
        source = Source.from_dict(entry)
        if source.key in seen:
            raise ValueError(f"Duplicate registry entry: {source.category}/{source.id}")
        seen.add(source.key)
        sources.append(source)
    return sources
