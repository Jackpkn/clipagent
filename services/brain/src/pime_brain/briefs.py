"""L0/L1 Briefs and Markdown / SKILL.md Compiler for PIME Brain."""

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any
from uuid import UUID

from pime_brain.config import PrivacyTier
from pime_brain.db import PostgresMemoryStore
from pime_brain.graph import BiTemporalGraphStore
from pime_brain.scrubber import scrub_secrets


def _sanitize_slug(raw: str) -> str:
    """Sanitizes raw text to a safe filename slug [a-z0-9_-], preventing path traversal."""
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]+", "_", raw.strip().lower())
    cleaned = cleaned.strip("_")
    return cleaned or "unnamed"


def _estimate_tokens(text: str) -> int:
    """Estimates tokens conservatively using len(text) // 4."""
    return len(text) // 4


def _parse_yaml_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    """Strict line-based YAML frontmatter parser avoiding external dependencies."""
    if not content.startswith("---"):
        return {}, content

    lines = content.splitlines()
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break

    if end_idx == -1:
        return {}, content

    frontmatter_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :]).lstrip()

    metadata: dict[str, Any] = {}
    current_key: str | None = None

    for line in frontmatter_lines:
        trimmed = line.strip()
        if not trimmed or trimmed.startswith("#"):
            continue

        if trimmed.startswith("- "):
            val = trimmed[2:].strip().strip('"').strip("'")
            if current_key:
                if not isinstance(metadata.get(current_key), list):
                    metadata[current_key] = []
                metadata[current_key].append(val)
            continue

        if ":" in trimmed:
            key, val = trimmed.split(":", 1)
            key = key.strip()
            val = val.strip()
            current_key = key

            if not val:
                metadata[key] = []
            else:
                low_val = val.lower()
                if low_val in ("true", "yes"):
                    metadata[key] = True
                elif low_val in ("false", "no"):
                    metadata[key] = False
                elif (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                    metadata[key] = val[1:-1]
                else:
                    try:
                        if "." in val:
                            metadata[key] = float(val)
                        else:
                            metadata[key] = int(val)
                    except ValueError:
                        metadata[key] = val
        else:
            current_key = None

    return metadata, body


class BriefCompiler:
    """Compiles consolidated memory planes into structured Markdown briefs and procedural skills."""

    def __init__(
        self,
        pime_dir: Path,
        store: PostgresMemoryStore,
        graph: BiTemporalGraphStore,
    ) -> None:
        self.pime_dir = Path(pime_dir).expanduser().resolve()
        self.store = store
        self.graph = graph

        self.briefs_dir = self.pime_dir / "briefs"
        self.topics_dir = self.briefs_dir / "topics"
        self.skills_dir = self.pime_dir / "skills" / "procedural"

        self.briefs_dir.mkdir(parents=True, exist_ok=True)
        self.topics_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)

    def compile_all(self) -> dict[str, Path]:
        """Compiles L0, L1, topic dossiers, and returns mapping of paths."""
        paths: dict[str, Path] = {}
        paths["l0"] = self._compile_l0()
        paths["l1"] = self._compile_l1()
        self._compile_topics()
        return paths

    def render_l0(self, max_privacy_tier: PrivacyTier = "local_only") -> str:
        """Renders L0 identity Markdown strictly bounded to <= 600 estimated tokens, respecting max_privacy_tier."""
        cog_mems = self.store.list_memories(
            plane="cognitive", status="active", max_privacy_tier=max_privacy_tier, limit=10
        )
        sem_mems = self.store.list_memories(
            plane="semantic", status="active", max_privacy_tier=max_privacy_tier, limit=15
        )
        proc_mems = self.store.list_memories(
            plane="learning", status="active", max_privacy_tier=max_privacy_tier, limit=10
        )
        confirmed_intents = self.store.list_intent_hypotheses(
            statuses=["confirmed"], max_privacy_tier=max_privacy_tier
        )

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        lines: list[str] = [
            "# L0 Identity & Core Constraints",
            f"*Updated: {now_iso}*",
            "",
            "## Core Identity & Role",
        ]

        if cog_mems:
            for m in cog_mems:
                lines.append(f"- {m.summary}")
        else:
            lines.append("- Independent software engineer & researcher.")

        lines.extend([
            "",
            "## Confirmed Goals",
        ])

        if confirmed_intents:
            for intent in confirmed_intents:
                lines.append(f"- **{intent.title}**: {intent.latent_goal}")
        else:
            lines.append("- None confirmed yet.")

        lines.extend([
            "",
            "## Key Preferences & Constraints",
        ])

        if sem_mems or proc_mems:
            for m in proc_mems[:5]:
                lines.append(f"- [Rule] {m.summary}")
            for m in sem_mems[:6]:
                lines.append(f"- {m.summary}")
        else:
            lines.append("- Privacy-first local tooling.")

        full_text = "\n".join(lines).strip() + "\n"
        if max_privacy_tier != "local_only":
            full_text = scrub_secrets(full_text)

        # Strictly enforce <= 600 estimated tokens (len(full_text) // 4 <= 600)
        max_chars = 600 * 4
        notice = "\n<!-- truncated <= 600 tokens -->"
        notice_len = len(notice)

        if len(full_text) > max_chars:
            trimmed_lines = []
            cur_len = 0
            budget = max_chars - notice_len
            for line in full_text.splitlines():
                if cur_len + len(line) + 1 > budget:
                    break
                trimmed_lines.append(line)
                cur_len += len(line) + 1
            full_text = "\n".join(trimmed_lines) + notice + "\n"
            # Hard-clamp as absolute invariant guarantee
            if len(full_text) > max_chars:
                full_text = full_text[:max_chars].rstrip() + "\n"

        return full_text

    def _compile_l0(self) -> Path:
        """Writes briefs/L0_identity.md strictly bounded to <= 600 estimated tokens."""
        full_text = self.render_l0(max_privacy_tier="local_only")
        out_path = self.briefs_dir / "L0_identity.md"
        out_path.write_text(full_text, encoding="utf-8")
        return out_path

    def render_l1(self, max_privacy_tier: PrivacyTier = "local_only") -> str:
        """Renders briefs/L1_active_state.md cleanly respecting max_privacy_tier."""
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines: list[str] = [
            "# L1 Active State",
            f"*Updated: {now_iso}*",
            "",
            "## Confirmed Facts / Preferences",
        ]

        active_mems = self.store.list_memories(
            status="active", max_privacy_tier=max_privacy_tier, limit=20
        )
        if active_mems:
            for m in active_mems:
                detail_suffix = f": {m.detail}" if m.detail else ""
                lines.append(f"- [{m.plane}] {m.summary}{detail_suffix}")
        else:
            lines.append("- No confirmed facts recorded.")

        lines.extend([
            "",
            "## Active Hypotheses",
        ])

        intents = self.store.list_intent_hypotheses(
            statuses=["confirmed", "active", "emerging"], max_privacy_tier=max_privacy_tier
        )
        if intents:
            for intent in intents:
                sup_cnt = len(intent.supporting_evidence)
                contra_cnt = len(intent.contradictory_evidence)
                lines.append(
                    f"- **[{intent.status.upper()}]** {intent.title} (confidence: {intent.confidence:.2f})\n"
                    f"  - Goal: {intent.latent_goal}\n"
                    f"  - Evidence: {sup_cnt} supporting, {contra_cnt} contradictory"
                )
        else:
            lines.append("- No active hypotheses currently tracked.")

        lines.extend([
            "",
            "## Open Watch Loops",
        ])

        loops = self.store.list_open_loops(status="active")
        if loops:
            for loop in loops:
                next_chk = (
                    loop.next_check_at.strftime("%Y-%m-%d %H:%M UTC")
                    if loop.next_check_at
                    else "pending"
                )
                lines.append(
                    f"- **[{loop.watch_type}]** {loop.sanitized_query_or_url} "
                    f"(cadence: {loop.cadence_hours}h, next check: {next_chk})"
                )
        else:
            lines.append("- No active watch loops scheduled.")

        lines.extend([
            "",
            "## Learning Topics",
        ])

        topics = self.store.list_learning_topics(limit=25)
        if topics:
            for t in topics:
                pct = int(t["mastery_estimate"] * 100)
                sig_cnt = len(t.get("demonstrated_signals") or [])
                gaps = ", ".join(t.get("gaps") or []) or "None identified"
                lines.append(
                    f"- **{t['concept_name']}** (mastery: {pct}%)\n"
                    f"  - Demonstrated signals: {sig_cnt}\n"
                    f"  - Gaps: {gaps}"
                )
        else:
            lines.append("- No active learning topics tracked.")

        full_text = "\n".join(lines).strip() + "\n"
        if max_privacy_tier != "local_only":
            full_text = scrub_secrets(full_text)
        return full_text

    def _compile_l1(self) -> Path:
        """Writes briefs/L1_active_state.md cleanly separating Confirmed Facts, Active Hypotheses, Open Watch Loops, and Learning Topics."""
        full_text = self.render_l1(max_privacy_tier="local_only")
        out_path = self.briefs_dir / "L1_active_state.md"
        out_path.write_text(full_text, encoding="utf-8")
        return out_path

    def _compile_topics(self) -> None:
        """Writes briefs/topics/<slug>.md dossiers for learning topics and active intents."""
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Learning topics dossiers
        topics = self.store.list_learning_topics(limit=50)
        for t in topics:
            slug = _sanitize_slug(t["topic_slug"])
            dossier_path = self.topics_dir / f"{slug}.md"
            if not dossier_path.resolve().is_relative_to(self.topics_dir):
                continue

            signals = t.get("demonstrated_signals") or []
            gaps = t.get("gaps") or []
            pct = int(t["mastery_estimate"] * 100)

            content = [
                f"# Learning Topic: {t['concept_name']}",
                f"*Updated: {now_iso}*",
                "",
                f"**Topic Slug:** `{slug}`  ",
                f"**Mastery Estimate:** {pct}%",
                "",
                "## Demonstrated Signals",
            ]
            if signals:
                for sig in signals:
                    sig_desc = sig.get("signal") or str(sig)
                    content.append(f"- {sig_desc}")
            else:
                content.append("- No signals recorded.")

            content.extend([
                "",
                "## Knowledge & Skill Gaps",
            ])
            if gaps:
                for gap in gaps:
                    content.append(f"- {gap}")
            else:
                content.append("- None recorded.")

            dossier_path.write_text("\n".join(content) + "\n", encoding="utf-8")

        # 2. Intent dossiers
        intents = self.store.list_intent_hypotheses(statuses=["confirmed", "active", "emerging"])
        for intent in intents:
            slug = _sanitize_slug(intent.title)
            dossier_path = self.topics_dir / f"intent_{slug}.md"
            if not dossier_path.resolve().is_relative_to(self.topics_dir):
                continue

            content = [
                f"# Intent Dossier: {intent.title}",
                f"*Updated: {now_iso}*",
                "",
                f"**Status:** `{intent.status}` | **Confidence:** {intent.confidence:.2f} | **Tier:** `{intent.privacy_tier}`",
                "",
                "## Latent Goal",
                intent.latent_goal,
                "",
                "## Supporting Evidence",
            ]
            for s in intent.supporting_evidence:
                content.append(
                    f"- [{s.get('source', 'unknown')}] {s.get('summary', '')} ({s.get('timestamp', '')})"
                )
            if not intent.supporting_evidence:
                content.append("- None.")

            content.extend([
                "",
                "## Contradictory Evidence",
            ])
            for c in intent.contradictory_evidence:
                content.append(
                    f"- [{c.get('source', 'unknown')}] {c.get('summary', '')} ({c.get('timestamp', '')})"
                )
            if not intent.contradictory_evidence:
                content.append("- None.")

            dossier_path.write_text("\n".join(content) + "\n", encoding="utf-8")

    def write_procedural_skill(
        self,
        name: str,
        slug: str,
        privacy_tier: PrivacyTier,
        triggers: list[str],
        guidance: str,
    ) -> Path | None:
        """Writes or updates skills/procedural/<slug>.md unless manual_override is true."""
        safe_slug = _sanitize_slug(slug)
        skill_path = self.skills_dir / f"{safe_slug}.md"
        if not skill_path.resolve().is_relative_to(self.skills_dir):
            return None

        # Check existing manual override
        if skill_path.is_file():
            existing_text = skill_path.read_text(encoding="utf-8")
            metadata, _ = _parse_yaml_frontmatter(existing_text)
            if metadata.get("manual_override") is True:
                # Strictly preserve manual edits
                return None

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines = [
            "---",
            f"name: {name}",
            f"slug: {safe_slug}",
            f"privacy_tier: {privacy_tier}",
            "manual_override: false",
            "triggers:",
        ]
        for tr in triggers:
            lines.append(f"  - {tr}")
        lines.extend([
            f"updated_at: {now_iso}",
            "---",
            f"# {name}",
            "",
            guidance.strip(),
            "",
        ])
        full_content = "\n".join(lines)
        skill_path.write_text(full_content, encoding="utf-8")
        return skill_path

    def read_manual_skill_overrides(self) -> list[dict[str, Any]]:
        """Scans skills/procedural/*.md and returns parsed skills with manual_override: true."""
        overrides: list[dict[str, Any]] = []
        for file in sorted(self.skills_dir.glob("*.md")):
            try:
                content = file.read_text(encoding="utf-8")
                metadata, body = _parse_yaml_frontmatter(content)
                if metadata.get("manual_override") is True:
                    overrides.append({
                        "name": metadata.get("name", file.stem),
                        "slug": metadata.get("slug", file.stem),
                        "privacy_tier": metadata.get("privacy_tier", "local_only"),
                        "manual_override": True,
                        "triggers": list(metadata.get("triggers") or []),
                        "updated_at": metadata.get("updated_at"),
                        "body": body,
                        "path": file,
                    })
            except Exception:
                pass
        return overrides
