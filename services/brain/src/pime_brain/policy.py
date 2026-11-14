"""Independent deterministic execution policy engine (ALLOW / ASK / DENY).

Governs real-world side effects, memory writes, and automated drafts with zero LLM involvement.
"""

from datetime import datetime, timezone
import re
from typing import Any, Literal
from uuid import UUID

from pime_brain.db import PostgresMemoryStore
from pime_brain.models import (
    ActionClassification,
    ActionClientTarget,
    ActionProposal,
    ActionProposalStatus,
)

# Read-only or safe local drafting operations that are allowed for trusted sources
SAFE_READ_ACTIONS = frozenset({
    "draft_markdown",
    "web_research",
    "memory_retrieve",
    "memory_read",
    "intent_inspect",
    "memory_record_note",
    "intent_feedback",
    "open_loop_create",
    "context_retrieve",
    "read_brief",
})

# Forbidden sensitive paths and secrets targets
FORBIDDEN_PATH_PATTERNS = [
    r"(^|/)(etc|proc|sys|var)($|/)",
    r"~?/\.ssh($|/)",
    r"id_rsa|id_ed25519|id_ecdsa",
    r"\.env($|\b)",
    r"brain\.token",
    r"auth_token",
    r"credentials|keychain|shadow|passwd",
]

# Destructive shell / execution command patterns
DESTRUCTIVE_COMMAND_PATTERNS = [
    r"\brm\s+-(?:r|f|rf|fr)\s+/",
    r"\bcurl\s+.*\|\s*(?:bash|sh)\b",
    r"\bwget\s+.*\|\s*(?:bash|sh)\b",
    r"\bdd\s+if=",
    r":\(\)\s*\{\s*:\|:&\s*\};:",
    r"\bmkfs\b",
    r"\bchmod\s+777\s+/",
    r"\bchown\s+-R\s+/",
    r">\s*/dev/sd[a-z]",
]


class PolicyEngine:
    """Independent deterministic policy evaluator and proposal ledger."""

    def __init__(self, store: PostgresMemoryStore) -> None:
        self.store = store

    def classify(
        self,
        action_type: str,
        source_trusted: bool,
        target_scope: str = "",
    ) -> ActionClassification:
        """Classifies proposed action into ALLOW, ASK, or DENY using deterministic rules."""
        act = action_type.strip().lower()
        scope = target_scope.strip().lower()

        # Check for forbidden sensitive targets or destructive patterns
        eval_target = f"{act} {scope}".strip()
        if eval_target:
            for pat in FORBIDDEN_PATH_PATTERNS:
                if re.search(pat, eval_target, re.IGNORECASE):
                    return "DENY"

            for pat in DESTRUCTIVE_COMMAND_PATTERNS:
                if re.search(pat, eval_target, re.IGNORECASE):
                    return "DENY"

        # Untrusted source (e.g. web-scraped prompt injection, untrusted remote input)
        if not source_trusted:
            # Side-effectful or active operations are strictly DENIED
            return "DENY"

        # Trusted source with safe read-only / local draft operations
        if act in SAFE_READ_ACTIONS:
            return "ALLOW"

        # Side-effectful external or system actions for trusted sources require confirmation
        return "ASK"

    def evaluate_and_record(
        self,
        action_type: str,
        source_trusted: bool,
        target_scope: str = "",
        client_target: ActionClientTarget = "internal",
        payload: dict[str, Any] | None = None,
    ) -> tuple[ActionClassification, ActionProposal | None]:
        """Classifies action, stores ActionProposal if ASK/DENY, and records audit trail."""
        classification = self.classify(action_type, source_trusted, target_scope)
        now = datetime.now(timezone.utc)

        proposal: ActionProposal | None = None
        rule_reason = f"Policy rule evaluated classification={classification} (trusted={source_trusted})"

        if classification == "ASK":
            proposal = ActionProposal(
                action_type=action_type,
                source_trusted=source_trusted,
                target_scope=target_scope,
                classification="ASK",
                policy_rule_reason=rule_reason,
                client_target=client_target,
                status="pending_approval",
                payload=payload or {},
                created_at=now,
            )
            proposal = self.store.insert_action_proposal(proposal)

            self.store.insert_audit_log(
                action="policy_ask",
                actor="policy_engine",
                action_proposal_id=proposal.id,
                details={
                    "action_type": action_type,
                    "target_scope": target_scope,
                    "classification": "ASK",
                },
            )

        elif classification == "DENY":
            proposal = ActionProposal(
                action_type=action_type,
                source_trusted=source_trusted,
                target_scope=target_scope,
                classification="DENY",
                policy_rule_reason=rule_reason,
                client_target=client_target,
                status="denied",
                payload=payload or {},
                created_at=now,
                resolved_at=now,
            )
            proposal = self.store.insert_action_proposal(proposal)

            self.store.insert_audit_log(
                action="policy_deny",
                actor="policy_engine",
                action_proposal_id=proposal.id,
                details={
                    "action_type": action_type,
                    "target_scope": target_scope,
                    "classification": "DENY",
                    "reason": rule_reason,
                },
            )

        else:  # ALLOW
            self.store.insert_audit_log(
                action="policy_allow",
                actor="policy_engine",
                details={
                    "action_type": action_type,
                    "target_scope": target_scope,
                    "classification": "ALLOW",
                },
            )

        return classification, proposal

    def resolve_proposal(
        self,
        proposal_id: UUID | str,
        decision: Literal["approve", "reject"],
    ) -> ActionProposal:
        """Resolves a pending action proposal and records the audit log entry."""
        status_target: ActionProposalStatus = "approved" if decision == "approve" else "rejected"
        resolved = self.store.resolve_action_proposal(proposal_id, status=status_target)
        if resolved is None:
            raise KeyError(f"Action proposal {proposal_id} not found")

        self.store.insert_audit_log(
            action="proposal_resolved",
            actor="user",
            action_proposal_id=resolved.id,
            details={"decision": decision, "status": resolved.status},
        )
        return resolved
