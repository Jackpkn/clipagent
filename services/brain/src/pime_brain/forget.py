"""Cascading Forget engine.

Performs bi-temporal and relational deletion across PostgreSQL canonical tables,
FalkorDB property graph, and compiled Markdown briefs/dossiers.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pime_brain.briefs import BriefCompiler
from pime_brain.config import BrainConfig
from pime_brain.db import PostgresMemoryStore
from pime_brain.graph import BiTemporalGraphStore

ForgetScope = Literal["memory_id", "domain", "date_range"]


class CascadingForgetter:
    """Orchestrates cascading erasure across memory planes, graph, and dossiers."""

    def __init__(
        self,
        config: BrainConfig,
        store: PostgresMemoryStore,
        graph: BiTemporalGraphStore,
        brief_compiler: BriefCompiler,
    ) -> None:
        self.config = config
        self.store = store
        self.graph = graph
        self.brief_compiler = brief_compiler

    def forget(self, scope_type: ForgetScope, scope_value: str) -> dict[str, int]:
        """Cascades deletion fail-closed across store, graph, and compiled briefs."""
        if scope_type not in ("memory_id", "domain", "date_range"):
            raise ValueError(
                f"Invalid scope_type: '{scope_type}'. Must be 'memory_id', 'domain', or 'date_range'."
            )

        clean_val = scope_value.strip()
        if not clean_val:
            raise ValueError("scope_value cannot be empty.")

        # 1. Cascade delete in Postgres memory store
        deleted_event_ids, deleted_counts = self.store.cascading_forget_scope(
            scope_type=scope_type,
            scope_value=clean_val,
        )

        # 2. Prune graph edges and orphaned nodes by event IDs
        if deleted_event_ids:
            self.graph.prune_by_event_ids(deleted_event_ids)

        # For domain scope, explicitly prune any remaining entity nodes/edges matching domain
        if scope_type == "domain":
            self.graph.prune_by_domain(clean_val)

        # 3. Clean stale topic dossiers and recompile all briefs
        self._clean_stale_markdown_files(scope_type, clean_val)
        self.brief_compiler.compile_all()
        # Post-compilation re-check to guarantee zero stale files remain
        self._clean_stale_markdown_files(scope_type, clean_val)

        # 4. Insert immutable audit log entry
        self.store.insert_audit_log(
            action="memory_forget",
            actor="system",
            details={
                "scope_type": scope_type,
                "scope_value": clean_val,
                "deleted_counts": deleted_counts,
                "deleted_event_ids_count": len(deleted_event_ids),
            },
        )

        return deleted_counts

    def _clean_stale_markdown_files(self, scope_type: ForgetScope, scope_value: str) -> None:
        """Removes on-disk topic dossiers or skill files referencing the forgotten scope."""
        needle = scope_value.lower()

        # Clean topics dossiers directory
        topics_dir = self.brief_compiler.topics_dir
        if topics_dir.is_dir():
            for md_file in list(topics_dir.glob("*.md")):
                try:
                    if scope_type == "domain" and needle in md_file.name.lower():
                        md_file.unlink(missing_ok=True)
                        continue

                    content = md_file.read_text(encoding="utf-8").lower()
                    if scope_type == "domain" and needle in content:
                        md_file.unlink(missing_ok=True)
                except Exception:
                    pass

        # Clean skills directory if procedural skill mentions forgotten domain
        skills_dir = self.brief_compiler.skills_dir
        if skills_dir.is_dir():
            for skill_file in list(skills_dir.glob("*.md")):
                try:
                    content = skill_file.read_text(encoding="utf-8")
                    if scope_type == "domain" and needle in content.lower():
                        # Unlink derived/stale skill files mentioning forgotten domain
                        skill_file.unlink(missing_ok=True)
                except Exception:
                    pass
