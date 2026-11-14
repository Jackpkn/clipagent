"""Bi-Temporal FalkorDB Graph Engine and Personalized PageRank.

Provides BiTemporalGraphStore for entity-relationship property graph storage
with bi-temporal edge semantics (valid_at, invalid_at, source_event_id,
invalidated_by_event_id), Cypher injection safety, privacy-tier lattice
enforcement, and multi-hop Personalized PageRank expansion.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any
import uuid

from pime_brain.config import BrainConfig, PrivacyTier, load_config

IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_identifier(name: str, kind: str) -> str:
    """Validates label or relationship identifier to prevent Cypher injection."""
    if not isinstance(name, str) or not IDENTIFIER_PATTERN.match(name):
        raise ValueError(
            f"Invalid {kind}: {name!r}. Must match '^[A-Za-z_][A-Za-z0-9_]*$'."
        )
    return name


def allowed_tiers_for(max_tier: PrivacyTier) -> set[str]:
    """Returns set of allowed privacy tiers for given upper boundary."""
    if max_tier == "public":
        return {"public"}
    if max_tier == "sanitized_cloud":
        return {"public", "sanitized_cloud"}
    if max_tier == "local_only":
        return {"public", "sanitized_cloud", "local_only"}
    raise ValueError(f"Unknown privacy tier: {max_tier!r}")


@dataclass
class GraphQueryResult:
    """Lightweight result set double compatible with FalkorDB QueryResult."""

    result_set: list[list[Any]] = field(default_factory=list)


class _InMemoryGraph:
    """Hermetic in-memory FalkorDB double implementing .query() and .delete()."""

    def __init__(self, name: str = "brain_graph") -> None:
        self.name = name
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, Any]] = {}

    def delete(self) -> None:
        """Emulates graph.delete() by clearing all nodes and edges."""
        self.nodes.clear()
        self.edges.clear()

    def query(
        self,
        q: str,
        params: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> GraphQueryResult:
        """Executes Cypher query patterns against in-memory node and edge maps."""
        p = params or {}
        trimmed_q = q.strip()
        norm_q = " ".join(trimmed_q.split())

        # 1. Upsert node: MERGE (n:{label} {slug: $slug}) ...
        if trimmed_q.startswith("MERGE (n:"):
            m = re.search(r"MERGE\s*\(n:([A-Za-z0-9_]+)\s*\{slug:\s*\$slug\}\)", trimmed_q)
            label = m.group(1) if m else "Entity"
            slug = p["slug"]
            if slug in self.nodes:
                self.nodes[slug]["name"] = p["name"]
                self.nodes[slug]["aliases"] = list(p.get("aliases") or [])
                self.nodes[slug]["privacy_tier"] = p["privacy_tier"]
                self.nodes[slug]["updated_at"] = p.get("updated_at")
                self.nodes[slug]["label"] = label
            else:
                self.nodes[slug] = {
                    "slug": slug,
                    "label": label,
                    "name": p["name"],
                    "aliases": list(p.get("aliases") or []),
                    "privacy_tier": p["privacy_tier"],
                    "created_at": p.get("created_at"),
                    "updated_at": p.get("updated_at"),
                }
            return GraphQueryResult(result_set=[[slug]])

        # 2. Query seed nodes details: MATCH (n) WHERE n.slug IN $slugs AND n.privacy_tier IN $allowed_tiers
        if "WHERE n.slug IN $slugs AND n.privacy_tier IN $allowed_tiers" in norm_q:
            slugs = set(p.get("slugs", []))
            allowed = set(p.get("allowed_tiers", []))
            rows = [
                [n["slug"], [n["label"]], n["name"], n["privacy_tier"]]
                for n in self.nodes.values()
                if n["slug"] in slugs and n["privacy_tier"] in allowed
            ]
            return GraphQueryResult(result_set=rows)

        # 3. Check endpoints by slug list: MATCH (n) WHERE n.slug IN $slugs RETURN n.slug
        if "WHERE n.slug IN $slugs" in norm_q:
            slugs = p.get("slugs", [])
            rows = [[s] for s in slugs if s in self.nodes]
            return GraphQueryResult(result_set=rows)

        # 4. Get single node by slug: MATCH (n) WHERE n.slug = $slug ...
        if "WHERE n.slug = $slug" in norm_q:
            slug = p.get("slug")
            if slug and slug in self.nodes:
                n = self.nodes[slug]
                return GraphQueryResult(
                    result_set=[
                        [
                            n["slug"],
                            [n["label"]],
                            n["name"],
                            n.get("aliases", []),
                            n["privacy_tier"],
                            n.get("created_at"),
                        ]
                    ]
                )
            return GraphQueryResult(result_set=[])

        # 5. Exclusive relation invalidation
        if "SET e.invalid_at = $valid_at, e.invalidated_by_event_id = $source_event_id" in norm_q:
            m = re.search(r"-\[e:([A-Za-z0-9_]+)\]->", trimmed_q)
            rel_type = m.group(1) if m else ""
            src_slug = p["src_slug"]
            valid_at = float(p["valid_at"])
            by_event_id = p["source_event_id"]
            invalidated = []
            for e in self.edges.values():
                if (
                    e["src_slug"] == src_slug
                    and e["rel_type"] == rel_type
                    and (e["invalid_at"] is None or e["invalid_at"] > valid_at)
                    and e["valid_at"] <= valid_at
                ):
                    e["invalid_at"] = valid_at
                    e["invalidated_by_event_id"] = by_event_id
                    invalidated.append([e["edge_id"]])
            return GraphQueryResult(result_set=invalidated)

        # 5b. Check earliest future edge for exclusive out-of-order assertion
        if "ORDER BY e.valid_at ASC" in norm_q and "LIMIT 1" in norm_q:
            m = re.search(r"-\[e:([A-Za-z0-9_]+)\]->", trimmed_q)
            rel_type = m.group(1) if m else ""
            src_slug = p["src_slug"]
            valid_at = float(p["valid_at"])
            future_edges = [
                e
                for e in self.edges.values()
                if e["src_slug"] == src_slug
                and e["rel_type"] == rel_type
                and e["valid_at"] > valid_at
            ]
            if future_edges:
                future_edges.sort(key=lambda x: x["valid_at"])
                earliest = future_edges[0]
                return GraphQueryResult(
                    result_set=[[earliest["valid_at"], earliest["source_event_id"]]]
                )
            return GraphQueryResult(result_set=[])

        # 6. Create edge: MATCH (src ...), (dst ...) CREATE (src)-[e:...]->(dst)
        if "CREATE (src)-[e:" in trimmed_q:
            m = re.search(r"CREATE\s*\(src\)-\[e:([A-Za-z0-9_]+)", trimmed_q)
            rel_type = m.group(1) if m else ""
            edge_id = p["edge_id"]
            invalid_at_val = (
                float(p["invalid_at"]) if p.get("invalid_at") is not None else None
            )
            invalidated_by_val = p.get("invalidated_by_event_id")
            self.edges[edge_id] = {
                "edge_id": edge_id,
                "src_slug": p["src_slug"],
                "rel_type": rel_type,
                "dst_slug": p["dst_slug"],
                "valid_at": float(p["valid_at"]),
                "invalid_at": invalid_at_val,
                "created_at": float(p.get("created_at", 0.0)),
                "source_event_id": p.get("source_event_id", ""),
                "invalidated_by_event_id": invalidated_by_val,
                "confidence": float(p.get("confidence", 1.0)),
                "privacy_tier": p.get("privacy_tier", "local_only"),
            }
            return GraphQueryResult(result_set=[[edge_id]])

        # 7. Invalidate edge by edge_id: MATCH ()-[e {edge_id: $edge_id}]->() SET ...
        if "MATCH ()-[e {edge_id: $edge_id}]->()" in norm_q:
            edge_id = p.get("edge_id")
            if edge_id and edge_id in self.edges:
                self.edges[edge_id]["invalid_at"] = float(p["invalid_at"])
                self.edges[edge_id]["invalidated_by_event_id"] = p.get("by_event_id")
                return GraphQueryResult(result_set=[[edge_id]])
            return GraphQueryResult(result_set=[])

        # 8. Candidate nodes by allowed privacy tiers
        if "n.privacy_tier IN $allowed_tiers" in norm_q and "MATCH (n)" in norm_q and "$slugs" not in norm_q:
            allowed = set(p.get("allowed_tiers", []))
            rows = [
                [n["slug"], n["name"], n.get("aliases", []), n["privacy_tier"]]
                for n in self.nodes.values()
                if n["privacy_tier"] in allowed
            ]
            return GraphQueryResult(result_set=rows)

        # 9. Active/incident edges query: MATCH (src)-[e]->(dst) ...
        if "MATCH (src)-[e]->(dst)" in norm_q:
            allowed = set(p.get("allowed_tiers", []))
            frontier = set(p["frontier"]) if "frontier" in p else None
            as_of_ts = p.get("as_of_ts")
            check_active_null = "e.invalid_at IS NULL" in norm_q and as_of_ts is None
            src_filter = p.get("src_slug")
            dst_filter = p.get("dst_slug")
            rel_filter = p.get("rel_type")

            rows = []
            for e in self.edges.values():
                src_node = self.nodes.get(e["src_slug"])
                dst_node = self.nodes.get(e["dst_slug"])
                if not src_node or not dst_node:
                    continue

                if allowed:
                    if (
                        e["privacy_tier"] not in allowed
                        or src_node["privacy_tier"] not in allowed
                        or dst_node["privacy_tier"] not in allowed
                    ):
                        continue

                if frontier is not None:
                    if src_node["slug"] not in frontier and dst_node["slug"] not in frontier:
                        continue

                if src_filter is not None and e["src_slug"] != src_filter:
                    continue
                if dst_filter is not None and e["dst_slug"] != dst_filter:
                    continue
                if rel_filter is not None and e["rel_type"] != rel_filter:
                    continue

                # Temporal check
                if as_of_ts is not None:
                    if e["valid_at"] > as_of_ts:
                        continue
                    if e["invalid_at"] is not None and e["invalid_at"] <= as_of_ts:
                        continue
                elif check_active_null:
                    if e["invalid_at"] is not None:
                        continue

                rows.append([
                    src_node["slug"],
                    [src_node["label"]],
                    src_node["name"],
                    src_node["privacy_tier"],
                    e["rel_type"],
                    e["edge_id"],
                    e["confidence"],
                    e["valid_at"],
                    e["invalid_at"],
                    e["privacy_tier"],
                    e["source_event_id"],
                    e.get("invalidated_by_event_id"),
                    dst_node["slug"],
                    [dst_node["label"]],
                    dst_node["name"],
                    dst_node["privacy_tier"],
                ])
            return GraphQueryResult(result_set=rows)

        # 10. Prune: delete edges by source_event_id
        if "WHERE e.source_event_id IN $event_ids" in trimmed_q and "DELETE e" in trimmed_q:
            event_ids = set(p.get("event_ids", []))
            to_del = [
                eid
                for eid, ed in self.edges.items()
                if ed.get("source_event_id") in event_ids
            ]
            for eid in to_del:
                del self.edges[eid]
            return GraphQueryResult(result_set=[[len(to_del)]])

        # 11. Prune: clean invalidated_by_event_id references
        if "WHERE e.invalidated_by_event_id IN $event_ids" in trimmed_q:
            event_ids = set(p.get("event_ids", []))
            count = 0
            for ed in self.edges.values():
                if ed.get("invalidated_by_event_id") in event_ids:
                    ed["invalidated_by_event_id"] = None
                    ed["invalid_at"] = None
                    count += 1
            return GraphQueryResult(result_set=[[count]])

        # 12. Prune: delete orphaned nodes
        if "NOT (n)-[]-()" in trimmed_q and "DELETE n" in trimmed_q:
            active_slugs = set()
            for ed in self.edges.values():
                active_slugs.add(ed["src_slug"])
                active_slugs.add(ed["dst_slug"])
            orphans = [slug for slug in self.nodes if slug not in active_slugs]
            for slug in orphans:
                del self.nodes[slug]
            return GraphQueryResult(result_set=[[len(orphans)]])

        # Fallback
        return GraphQueryResult(result_set=[])


def create_in_memory_graph(name: str = "brain_graph") -> _InMemoryGraph:
    """Creates a standalone in-memory graph double."""
    return _InMemoryGraph(name=name)


class BiTemporalGraphStore:
    """Bi-temporal entity-relationship property graph store backed by FalkorDB."""

    def __init__(
        self,
        config: BrainConfig | None = None,
        *,
        graph_name: str = "brain_graph",
        graph: Any | None = None,
        client: Any | None = None,
    ) -> None:
        self.graph_name = graph_name
        self.config = config
        self._graph = graph
        self._client = client

    @classmethod
    def create_in_memory(cls, graph_name: str = "brain_graph") -> "BiTemporalGraphStore":
        """Instantiates store using hermetic in-memory graph double."""
        return cls(graph=create_in_memory_graph(name=graph_name), graph_name=graph_name)

    @property
    def graph(self) -> Any:
        """Returns active FalkorDB Graph instance, connecting lazily if necessary."""
        if self._graph is not None:
            return self._graph

        if self._client is not None:
            self._graph = self._client.select_graph(self.graph_name)
            return self._graph

        cfg = self.config or load_config()
        from falkordb import FalkorDB

        self._client = FalkorDB(host=cfg.falkordb_host, port=cfg.falkordb_port)
        self._graph = self._client.select_graph(self.graph_name)
        return self._graph

    def delete_graph(self) -> None:
        """Cleans or drops current graph idempotently, ignoring non-existent/empty keys."""
        if hasattr(self.graph, "delete"):
            try:
                self.graph.delete()
            except Exception as exc:
                err_msg = str(exc).lower()
                if "empty key" in err_msg or "does not exist" in err_msg or "not found" in err_msg:
                    return
                raise
        else:
            try:
                self.graph.query("MATCH (n) DETACH DELETE n")
            except Exception as exc:
                err_msg = str(exc).lower()
                if "empty key" in err_msg or "does not exist" in err_msg or "not found" in err_msg:
                    return
                raise

    def upsert_node(
        self,
        label: str,
        slug: str,
        name: str,
        *,
        aliases: list[str] = (),
        privacy_tier: PrivacyTier = "local_only",
    ) -> None:
        """Upserts entity node with identifier validation and parameterized properties."""
        _validate_identifier(label, "node label")
        if not slug or not isinstance(slug, str):
            raise ValueError("Node slug must be a non-empty string")
        if not name or not isinstance(name, str):
            raise ValueError("Node name must be a non-empty string")
        if privacy_tier not in ("public", "sanitized_cloud", "local_only"):
            raise ValueError(f"Invalid privacy tier: {privacy_tier!r}")

        now_ts = datetime.now(timezone.utc).timestamp()
        alias_list = list(aliases)

        q = f"""
        MERGE (n:{label} {{slug: $slug}})
        ON CREATE SET n.name = $name, n.aliases = $aliases, n.privacy_tier = $privacy_tier, n.created_at = $created_at
        ON MATCH SET n.name = $name, n.aliases = $aliases, n.privacy_tier = $privacy_tier, n.updated_at = $updated_at
        RETURN n.slug
        """
        params = {
            "slug": slug,
            "name": name,
            "aliases": alias_list,
            "privacy_tier": privacy_tier,
            "created_at": now_ts,
            "updated_at": now_ts,
        }
        self.graph.query(q, params)

    def get_node(self, slug: str) -> dict[str, Any] | None:
        """Retrieves node record by slug, or returns None if not found."""
        q = """
        MATCH (n)
        WHERE n.slug = $slug
        RETURN n.slug, labels(n), n.name, n.aliases, n.privacy_tier, n.created_at
        """
        res = self.graph.query(q, {"slug": slug})
        if not res.result_set:
            return None
        row = res.result_set[0]
        raw_labels = row[1]
        label_val = (
            raw_labels[0]
            if isinstance(raw_labels, (list, tuple)) and raw_labels
            else str(raw_labels or "")
        )
        return {
            "slug": row[0],
            "label": label_val,
            "name": row[2] or "",
            "aliases": list(row[3] or []),
            "privacy_tier": row[4],
            "created_at": row[5],
        }

    def assert_edge(
        self,
        src_slug: str,
        rel_type: str,
        dst_slug: str,
        *,
        valid_at: datetime,
        source_event_id: str,
        confidence: float = 1.0,
        privacy_tier: PrivacyTier = "local_only",
        exclusive_rel: bool = False,
        edge_id: str | None = None,
    ) -> str:
        """Asserts typed bi-temporal edge between nodes, handling exclusive invalidation."""
        _validate_identifier(rel_type, "relationship type")
        if not src_slug or not isinstance(src_slug, str):
            raise ValueError("src_slug must be a non-empty string")
        if not dst_slug or not isinstance(dst_slug, str):
            raise ValueError("dst_slug must be a non-empty string")
        if privacy_tier not in ("public", "sanitized_cloud", "local_only"):
            raise ValueError(f"Invalid privacy tier: {privacy_tier!r}")

        # Check endpoints exist
        check_q = "MATCH (n) WHERE n.slug IN $slugs RETURN n.slug"
        res = self.graph.query(check_q, {"slugs": [src_slug, dst_slug]})
        found_slugs = {row[0] for row in res.result_set}
        if src_slug not in found_slugs:
            raise ValueError(f"Source node not found: {src_slug!r}")
        if dst_slug not in found_slugs:
            raise ValueError(f"Destination node not found: {dst_slug!r}")

        valid_at_ts = valid_at.timestamp()
        now_ts = datetime.now(timezone.utc).timestamp()
        actual_edge_id = edge_id or str(uuid.uuid4())

        initial_invalid_at = None
        initial_invalidated_by = None

        # When exclusive_rel is True, handle bi-temporal invalidation and out-of-order bounds
        if exclusive_rel:
            # 1. Invalidate active/overlapping edges valid at or before this valid_at
            inval_q = f"""
            MATCH (src {{slug: $src_slug}})-[e:{rel_type}]->()
            WHERE (e.invalid_at IS NULL OR e.invalid_at > $valid_at) AND e.valid_at <= $valid_at
            SET e.invalid_at = $valid_at, e.invalidated_by_event_id = $source_event_id
            RETURN e.edge_id
            """
            self.graph.query(
                inval_q,
                {
                    "src_slug": src_slug,
                    "valid_at": valid_at_ts,
                    "source_event_id": source_event_id,
                },
            )

            # 2. Check if a future edge exists (out-of-order historical assertion)
            future_q = f"""
            MATCH (src {{slug: $src_slug}})-[e:{rel_type}]->()
            WHERE e.valid_at > $valid_at
            RETURN e.valid_at, e.source_event_id
            ORDER BY e.valid_at ASC
            LIMIT 1
            """
            future_res = self.graph.query(
                future_q,
                {
                    "src_slug": src_slug,
                    "valid_at": valid_at_ts,
                },
            )
            if future_res.result_set:
                earliest_future = future_res.result_set[0]
                initial_invalid_at = float(earliest_future[0])
                initial_invalidated_by = (
                    str(earliest_future[1]) if earliest_future[1] is not None else None
                )

        # Create new edge
        create_q = f"""
        MATCH (src {{slug: $src_slug}}), (dst {{slug: $dst_slug}})
        CREATE (src)-[e:{rel_type} {{
            edge_id: $edge_id,
            valid_at: $valid_at,
            invalid_at: $invalid_at,
            created_at: $created_at,
            source_event_id: $source_event_id,
            invalidated_by_event_id: $invalidated_by_event_id,
            confidence: $confidence,
            privacy_tier: $privacy_tier
        }}]->(dst)
        RETURN e.edge_id
        """
        params = {
            "src_slug": src_slug,
            "dst_slug": dst_slug,
            "edge_id": actual_edge_id,
            "valid_at": valid_at_ts,
            "invalid_at": initial_invalid_at,
            "created_at": now_ts,
            "source_event_id": source_event_id,
            "invalidated_by_event_id": initial_invalidated_by,
            "confidence": float(confidence),
            "privacy_tier": privacy_tier,
        }
        self.graph.query(create_q, params)
        return actual_edge_id

    def invalidate_edge(self, edge_id: str, invalid_at: datetime, by_event_id: str) -> None:
        """Manually invalidates existing edge at invalid_at timestamp."""
        if not edge_id:
            raise ValueError("edge_id must be a non-empty string")
        invalid_at_ts = invalid_at.timestamp()
        q = """
        MATCH ()-[e {edge_id: $edge_id}]->()
        SET e.invalid_at = $invalid_at, e.invalidated_by_event_id = $by_event_id
        RETURN e.edge_id
        """
        res = self.graph.query(
            q,
            {
                "edge_id": edge_id,
                "invalid_at": invalid_at_ts,
                "by_event_id": by_event_id,
            },
        )
        if not res.result_set:
            raise ValueError(f"Edge not found for invalidation: {edge_id!r}")

    def get_edges(
        self,
        src_slug: str | None = None,
        rel_type: str | None = None,
        dst_slug: str | None = None,
        *,
        as_of: datetime | None = None,
        include_invalid: bool = False,
        max_privacy_tier: PrivacyTier = "local_only",
    ) -> list[dict[str, Any]]:
        """Queries edges respecting privacy tier boundary and bi-temporal validity."""
        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))
        params: dict[str, Any] = {"allowed_tiers": allowed_tiers}
        where_clauses = [
            "e.privacy_tier IN $allowed_tiers",
            "src.privacy_tier IN $allowed_tiers",
            "dst.privacy_tier IN $allowed_tiers",
        ]
        if src_slug is not None:
            where_clauses.append("src.slug = $src_slug")
            params["src_slug"] = src_slug
        if dst_slug is not None:
            where_clauses.append("dst.slug = $dst_slug")
            params["dst_slug"] = dst_slug
        if rel_type is not None:
            _validate_identifier(rel_type, "relationship type")
            where_clauses.append("type(e) = $rel_type")
            params["rel_type"] = rel_type

        if not include_invalid:
            if as_of is None:
                where_clauses.append("e.invalid_at IS NULL")
            else:
                where_clauses.append(
                    "e.valid_at <= $as_of_ts AND (e.invalid_at IS NULL OR e.invalid_at > $as_of_ts)"
                )
                params["as_of_ts"] = as_of.timestamp()

        where_sql = " AND ".join(where_clauses)
        query = f"""
        MATCH (src)-[e]->(dst)
        WHERE {where_sql}
        RETURN src.slug, labels(src), src.name, src.privacy_tier,
               type(e), e.edge_id, e.confidence, e.valid_at, e.invalid_at, e.privacy_tier, e.source_event_id, e.invalidated_by_event_id,
               dst.slug, labels(dst), dst.name, dst.privacy_tier
        """
        rows = self.graph.query(query, params).result_set
        results = []
        for row in rows:
            src_lbl = row[1]
            src_label = (
                src_lbl[0]
                if isinstance(src_lbl, (list, tuple)) and src_lbl
                else str(src_lbl or "")
            )
            dst_lbl = row[13]
            dst_label = (
                dst_lbl[0]
                if isinstance(dst_lbl, (list, tuple)) and dst_lbl
                else str(dst_lbl or "")
            )
            results.append({
                "src_slug": row[0],
                "src_label": src_label,
                "src_name": row[2] or "",
                "src_privacy_tier": row[3],
                "rel_type": row[4],
                "edge_id": row[5],
                "confidence": float(row[6]) if row[6] is not None else 1.0,
                "valid_at": float(row[7]) if row[7] is not None else 0.0,
                "invalid_at": float(row[8]) if row[8] is not None else None,
                "privacy_tier": row[9],
                "source_event_id": row[10] or "",
                "invalidated_by_event_id": row[11],
                "dst_slug": row[12],
                "dst_label": dst_label,
                "dst_name": row[14] or "",
                "dst_privacy_tier": row[15],
            })
        return results

    def match_seed_slugs(
        self,
        tokens: list[str],
        *,
        max_privacy_tier: PrivacyTier = "local_only",
    ) -> list[str]:
        """Matches input tokens against entity slugs, names, and aliases within privacy tier."""
        if not tokens:
            return []
        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))
        q = """
        MATCH (n)
        WHERE n.privacy_tier IN $allowed_tiers
        RETURN n.slug, n.name, n.aliases, n.privacy_tier
        """
        rows = self.graph.query(q, {"allowed_tiers": allowed_tiers}).result_set

        matched: list[str] = []
        seen = set()
        cleaned_tokens = [t.strip().lower() for t in tokens if t.strip()]

        for row in rows:
            slug = str(row[0])
            name = str(row[1] or "")
            aliases = [str(a) for a in (row[2] or [])]

            slug_lower = slug.lower()
            name_lower = name.lower()
            alias_lowers = [a.lower() for a in aliases]

            name_words = set(re.findall(r"\b[\w\-]+\b", name_lower))
            alias_words: set[str] = set()
            for a in alias_lowers:
                alias_words.update(re.findall(r"\b[\w\-]+\b", a))
            slug_parts = set(re.split(r"[\-_\s]+", slug_lower))

            for tok in cleaned_tokens:
                # 1. Exact match against slug or any alias
                if tok == slug_lower or tok in alias_lowers:
                    if slug not in seen:
                        seen.add(slug)
                        matched.append(slug)
                    break

                # 2. Bounded match for tokens >= 3 chars (prevents short stopword false positives)
                if len(tok) >= 3:
                    if (
                        tok == name_lower
                        or tok in name_words
                        or tok in alias_words
                        or tok in slug_parts
                        or (len(tok) >= 4 and (tok in slug_lower or any(tok in a for a in alias_lowers)))
                    ):
                        if slug not in seen:
                            seen.add(slug)
                            matched.append(slug)
                        break

        return matched

    def expand_pagerank(
        self,
        seed_slugs: list[str],
        *,
        as_of: datetime | None = None,
        max_hops: int = 2,
        max_privacy_tier: PrivacyTier = "local_only",
        top_k: int = 12,
        alpha: float = 0.85,
        max_iter: int = 25,
    ) -> list[dict[str, Any]]:
        """Collects active allowed subgraph reachable from seeds and executes power-iteration PPR."""
        if not seed_slugs:
            return []

        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))

        # 1. Fetch seed node details
        seed_q = """
        MATCH (n)
        WHERE n.slug IN $slugs AND n.privacy_tier IN $allowed_tiers
        RETURN n.slug, labels(n), n.name, n.privacy_tier
        """
        seed_rows = self.graph.query(
            seed_q, {"slugs": seed_slugs, "allowed_tiers": allowed_tiers}
        ).result_set

        collected_nodes: dict[str, dict[str, Any]] = {}
        for row in seed_rows:
            raw_lbl = row[1]
            lbl = (
                raw_lbl[0]
                if isinstance(raw_lbl, (list, tuple)) and raw_lbl
                else str(raw_lbl or "")
            )
            collected_nodes[row[0]] = {
                "slug": row[0],
                "label": lbl,
                "name": row[2] or "",
                "privacy_tier": row[3],
            }

        if not collected_nodes:
            return []

        # 2. Frontier-based BFS active subgraph collection
        frontier = set(collected_nodes.keys())
        visited_edges: dict[str, dict[str, Any]] = {}

        for _ in range(max_hops):
            if not frontier:
                break

            params: dict[str, Any] = {
                "frontier": list(frontier),
                "allowed_tiers": allowed_tiers,
            }
            if as_of is None:
                temporal_clause = "e.invalid_at IS NULL"
            else:
                temporal_clause = (
                    "e.valid_at <= $as_of_ts AND (e.invalid_at IS NULL OR e.invalid_at > $as_of_ts)"
                )
                params["as_of_ts"] = as_of.timestamp()

            q = f"""
            MATCH (src)-[e]->(dst)
            WHERE (src.slug IN $frontier OR dst.slug IN $frontier)
              AND e.privacy_tier IN $allowed_tiers
              AND src.privacy_tier IN $allowed_tiers
              AND dst.privacy_tier IN $allowed_tiers
              AND {temporal_clause}
            RETURN src.slug, labels(src), src.name, src.privacy_tier,
                   type(e), e.edge_id, e.confidence, e.valid_at, e.invalid_at, e.privacy_tier, e.source_event_id, e.invalidated_by_event_id,
                   dst.slug, labels(dst), dst.name, dst.privacy_tier
            """
            rows = self.graph.query(q, params).result_set
            next_frontier = set()

            for row in rows:
                src_slug = row[0]
                src_lbl = row[1]
                src_label = (
                    src_lbl[0]
                    if isinstance(src_lbl, (list, tuple)) and src_lbl
                    else str(src_lbl or "")
                )
                if src_slug not in collected_nodes:
                    collected_nodes[src_slug] = {
                        "slug": src_slug,
                        "label": src_label,
                        "name": row[2] or "",
                        "privacy_tier": row[3],
                    }
                    next_frontier.add(src_slug)

                dst_slug = row[12]
                dst_lbl = row[13]
                dst_label = (
                    dst_lbl[0]
                    if isinstance(dst_lbl, (list, tuple)) and dst_lbl
                    else str(dst_lbl or "")
                )
                if dst_slug not in collected_nodes:
                    collected_nodes[dst_slug] = {
                        "slug": dst_slug,
                        "label": dst_label,
                        "name": row[14] or "",
                        "privacy_tier": row[15],
                    }
                    next_frontier.add(dst_slug)

                edge_id = row[5]
                if edge_id not in visited_edges:
                    visited_edges[edge_id] = {
                        "edge_id": edge_id,
                        "src_slug": src_slug,
                        "rel_type": row[4],
                        "dst_slug": dst_slug,
                        "confidence": float(row[6]) if row[6] is not None else 1.0,
                        "valid_at": float(row[7]) if row[7] is not None else 0.0,
                        "invalid_at": float(row[8]) if row[8] is not None else None,
                        "privacy_tier": row[9],
                        "source_event_id": row[10] or "",
                        "invalidated_by_event_id": row[11],
                    }

            frontier = next_frontier

        # 3. Personalized PageRank power iteration
        V = list(collected_nodes.keys())
        if not V:
            return []

        valid_seeds = [s for s in seed_slugs if s in collected_nodes]
        if not valid_seeds:
            valid_seeds = V

        teleport = {
            u: (1.0 / len(valid_seeds) if u in valid_seeds else 0.0) for u in V
        }

        adj: dict[str, dict[str, float]] = {u: {} for u in V}
        for e in visited_edges.values():
            u = e["src_slug"]
            v = e["dst_slug"]
            w = max(float(e["confidence"]), 0.01)
            if u in adj and v in adj:
                adj[u][v] = adj[u].get(v, 0.0) + w
                adj[v][u] = adj[v].get(u, 0.0) + 0.5 * w

        p = teleport.copy()
        for _ in range(max_iter):
            p_next = {u: (1.0 - alpha) * teleport[u] for u in V}
            for u in V:
                tot = sum(adj[u].values())
                if tot > 0:
                    for v, weight in adj[u].items():
                        p_next[v] += alpha * p[u] * (weight / tot)
                else:
                    for v in V:
                        p_next[v] += alpha * p[u] * teleport[v]

            diff = sum(abs(p_next[u] - p[u]) for u in V)
            p = p_next
            if diff < 1e-6:
                break

        # 4. Format top_k ranked results
        sorted_slugs = sorted(V, key=lambda u: p[u], reverse=True)[:top_k]
        results = []
        for slug in sorted_slugs:
            node = collected_nodes[slug]
            incident = [
                e
                for e in visited_edges.values()
                if e["src_slug"] == slug or e["dst_slug"] == slug
            ]
            facts = [
                f"({e['src_slug']})-[:{e['rel_type']}]->({e['dst_slug']})"
                for e in incident
            ]
            results.append({
                "slug": slug,
                "name": node["name"],
                "label": node["label"],
                "privacy_tier": node["privacy_tier"],
                "score": float(p[slug]),
                "edges": incident,
                "facts": facts,
            })

        return results

    def prune_by_event_ids(self, event_ids: list[str]) -> int:
        """Prunes edges sourced by event_ids, cleans invalidation references, and deletes orphaned nodes."""
        if not event_ids:
            return 0

        # 1. Delete edges whose source_event_id is in event_ids
        del_edges_q = """
        MATCH ()-[e]->()
        WHERE e.source_event_id IN $event_ids
        DELETE e
        RETURN count(e)
        """
        res_del = self.graph.query(del_edges_q, {"event_ids": event_ids})
        pruned_count = res_del.result_set[0][0] if res_del.result_set else 0

        # 2. Clean invalidated_by_event_id references on remaining edges
        clean_inval_q = """
        MATCH ()-[e]->()
        WHERE e.invalidated_by_event_id IN $event_ids
        SET e.invalidated_by_event_id = null, e.invalid_at = null
        RETURN count(e)
        """
        self.graph.query(clean_inval_q, {"event_ids": event_ids})

        # 3. Remove orphaned nodes (nodes with 0 remaining edges)
        del_orphans_q = """
        MATCH (n)
        WHERE NOT (n)-[]-()
        DELETE n
        RETURN count(n)
        """
        self.graph.query(del_orphans_q, {})

        return int(pruned_count)

    def prune_by_domain(self, domain: str) -> int:
        """Prunes nodes and edges mentioning the domain, plus cleans orphans."""
        if not domain:
            return 0

        domain_lower = domain.lower()
        domain_slug = domain_lower.replace(".", "-")

        # In-memory graph double fast-path
        if hasattr(self.graph, "nodes") and hasattr(self.graph, "edges"):
            matching_slugs = {
                slug for slug, n in self.graph.nodes.items()
                if (
                    domain_lower in slug.lower()
                    or domain_slug in slug.lower()
                    or domain_lower in n.get("name", "").lower()
                    or domain_slug in n.get("name", "").lower()
                )
            }
            edges_to_del = [
                eid for eid, ed in self.graph.edges.items()
                if ed.get("src_slug") in matching_slugs or ed.get("dst_slug") in matching_slugs
            ]
            for eid in edges_to_del:
                self.graph.edges.pop(eid, None)
            for slug in matching_slugs:
                self.graph.nodes.pop(slug, None)

            active_slugs = set()
            for ed in self.graph.edges.values():
                active_slugs.add(ed["src_slug"])
                active_slugs.add(ed["dst_slug"])
            orphans = [slug for slug in self.graph.nodes if slug not in active_slugs]
            for slug in orphans:
                self.graph.nodes.pop(slug, None)

            return len(matching_slugs)

        # FalkorDB Cypher path
        del_q = """
        MATCH (n)
        WHERE toLower(n.slug) CONTAINS toLower($domain)
           OR toLower(n.slug) CONTAINS toLower($domain_slug)
           OR toLower(n.name) CONTAINS toLower($domain)
        DETACH DELETE n
        RETURN count(n)
        """
        res = self.graph.query(del_q, {"domain": domain_lower, "domain_slug": domain_slug})
        pruned_count = res.result_set[0][0] if res.result_set else 0

        del_orphans_q = """
        MATCH (n)
        WHERE NOT (n)-[]-()
        DELETE n
        RETURN count(n)
        """
        self.graph.query(del_orphans_q, {})

        return int(pruned_count)
