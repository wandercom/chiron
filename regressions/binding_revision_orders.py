"""Expose the CI suite at the ticket's standalone pytest path."""

from tests.test_binding_revision_orders import (
    test_changed_intent_rejects_declared_predecessor,
    test_refreshed_citation_authorizes_changed_intent,
    test_revision_orders,
    test_similar_task_ids_keep_independent_citations,
    test_unchanged_renewal_requires_declaration,
)

__all__ = [
    "test_changed_intent_rejects_declared_predecessor",
    "test_refreshed_citation_authorizes_changed_intent",
    "test_revision_orders",
    "test_similar_task_ids_keep_independent_citations",
    "test_unchanged_renewal_requires_declaration",
]
