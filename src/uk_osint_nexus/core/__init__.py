"""Core functionality for UK OSINT Nexus."""

from ..primitives.cache import SingleFlightCache
from ..primitives.sources import (
    SOURCE_REGISTRY,
    DataSources,
    DispatchDecision,
    QueryKind,
    SearchStatus,
    SourceId,
    SourceOutcome,
    SourceSpec,
    SourceStatus,
)
from .correlator import EntityCorrelator, EntityLink, EntityProfile
from .search import SearchOptions, UnifiedSearch, UnifiedSearchResult

__all__ = [
    "DataSources",
    "DispatchDecision",
    "EntityCorrelator",
    "EntityLink",
    "EntityProfile",
    "QueryKind",
    "SOURCE_REGISTRY",
    "SearchOptions",
    "SearchStatus",
    "SingleFlightCache",
    "SourceId",
    "SourceOutcome",
    "SourceSpec",
    "SourceStatus",
    "UnifiedSearch",
    "UnifiedSearchResult",
]
