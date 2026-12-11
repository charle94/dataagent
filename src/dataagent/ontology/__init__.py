"""Progressive Ontology Subsystem: trust-tiered state machine, in-memory index, and context projector."""

from .index import DriftReport, OntologyEntry, OntologyIndex, project_ontology_context
from .store import OntologyStore, OntologyValidationError

__all__ = [
    "DriftReport",
    "OntologyEntry",
    "OntologyIndex",
    "OntologyStore",
    "OntologyValidationError",
    "project_ontology_context",
]
