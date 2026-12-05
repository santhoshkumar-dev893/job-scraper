"""
Cache for LLM extraction results, keyed by the job description's content.

The same description always gets the same extraction, so it is sent to the LLM
at most once: during ingest, and again for zero users at scoring time. The key
is a hash of the normalised description, the known skills sent with it, the
model and the extraction version, so changing the prompt or model invalidates
old entries.

The previous cache (cache_manager.PromptCacheManager) keyed only on the list of
known skills, so two different jobs with the same spaCy skills shared one
result. It is no longer used.

Cache failures never fail extraction: a read error is a miss, a write error is
logged.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from collections import OrderedDict
from typing import Any, Protocol

log = logging.getLogger(__name__)

EXTRACTIONS_TABLE = "job_extractions"


def cache_key(description: str, known_skills: list[str], model: str, version: str) -> str:
    norm = re.sub(r"\s+", " ", description or "").strip().lower()
    skills = ",".join(sorted({s.strip().lower() for s in known_skills or [] if s}))
    raw = f"{version}\x1f{model}\x1f{skills}\x1f{norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ExtractionCache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...
    def put(self, key: str, value: dict[str, Any], model: str, version: str) -> None: ...


class MemoryCache:
    """Bounded in-process LRU cache."""

    def __init__(self, max_entries: int = 2000):
        self._data: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max = max_entries
        self._lock = threading.Lock()

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key: str, value: dict[str, Any], model: str, version: str) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)


class SupabaseCache:
    """Shared cache in the job_extractions table, with an in-memory layer in front."""

    def __init__(self, client, table: str = EXTRACTIONS_TABLE):
        self._client = client
        self._table = table
        self._memory = MemoryCache()

    def get(self, key: str) -> dict[str, Any] | None:
        hit = self._memory.get(key)
        if hit is not None:
            return hit
        try:
            resp = (self._client.table(self._table).select("result")
                    .eq("cache_key", key).limit(1).execute())
        except Exception as e:  # noqa: BLE001 - a cache read failure is a miss
            log.warning("Extraction cache read failed: %s", e)
            return None
        if resp.data:
            value = resp.data[0]["result"]
            self._memory.put(key, value, "", "")
            return value
        return None

    def put(self, key: str, value: dict[str, Any], model: str, version: str) -> None:
        self._memory.put(key, value, model, version)
        try:
            (self._client.table(self._table)
             .upsert({"cache_key": key, "result": value, "model": model, "version": version},
                     on_conflict="cache_key")
             .execute())
        except Exception as e:  # noqa: BLE001 - losing a cache write only costs a future LLM call
            log.warning("Extraction cache write failed: %s", e)


_shared: ExtractionCache | None = None


def shared_cache() -> ExtractionCache:
    """Supabase-backed cache when credentials are set, otherwise in-memory."""
    global _shared
    if _shared is None:
        url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        if url and key:
            from supabase import create_client
            _shared = SupabaseCache(create_client(url, key))
        else:
            _shared = MemoryCache()
    return _shared
