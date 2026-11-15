"""Tests for event-driven consolidation, immediate recent-event recall, and CLI DB preflight."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from pime_brain.api import create_app
from pime_brain.briefs import BriefCompiler
from pime_brain.cli import _ensure_local_db_containers
from pime_brain.config import load_config
from pime_brain.db import PostgresMemoryStore, create_in_memory_connection_factory
from pime_brain.graph import BiTemporalGraphStore, create_in_memory_graph
from pime_brain.models import EventIn, RetrieveRequest
from pime_brain.retrieval import HybridRetriever


def test_retrieve_and_ask_include_recent_unconsolidated_events_respecting_tier_and_as_of(
    tmp_path: Path,
) -> None:
    cfg = load_config(tmp_path)
    store = PostgresMemoryStore(
        config=cfg, connection_factory=create_in_memory_connection_factory()
    )
    store.ensure_schema()
    graph = BiTemporalGraphStore(config=cfg, graph=create_in_memory_graph())
    bc = BriefCompiler(pime_dir=cfg.pime_dir, store=store, graph=graph)

    gw = MagicMock()
    gw.embed.return_value = [0.0] * 768
    gw.complete_text.side_effect = lambda **kwargs: f"ANSWERED FROM PROMPT:\n{kwargs['prompt']}"

    retriever = HybridRetriever(
        config=cfg,
        store=store,
        graph=graph,
        gateway=gw,
        brief_compiler=bc,
    )

    t1 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(days=2)

    store.ingest_event(
        EventIn(
            source="tori",
            event_type="user_note",
            timestamp=t1,
            domain_or_app="Tori",
            title="Staging deploy port",
            content_text="Staging deploy port is 9443 and rotates every Friday.",
            privacy_tier="local_only",
        )
    )
    store.ingest_event(
        EventIn(
            source="tori",
            event_type="user_note",
            timestamp=t1,
            domain_or_app="Tori",
            title="Quarterly OKR",
            content_text="Quarterly OKR deadline is Friday afternoon.",
            privacy_tier="sanitized_cloud",
        )
    )
    store.ingest_event(
        EventIn(
            source="tori",
            event_type="user_note",
            timestamp=t2,
            domain_or_app="Tori",
            title="Future migration date",
            content_text="Future migration date is scheduled for 2027.",
            privacy_tier="local_only",
        )
    )

    # Privacy isolation + zero LLM calls on retrieve()
    cloud_resp = retriever.retrieve(
        RetrieveRequest(
            query="What port is staging deploy using?",
            max_privacy_tier="sanitized_cloud",
        )
    )
    assert gw.complete_text.call_count == 0
    assert cloud_resp.recent_events == []

    # Immediate recall on local_only before consolidation
    local_resp = retriever.retrieve(
        RetrieveRequest(
            query="What port is staging deploy using?",
            max_privacy_tier="local_only",
        )
    )
    assert gw.complete_text.call_count == 0
    assert len(local_resp.recent_events) == 1
    assert "9443" in local_resp.recent_events[0]["snippet"]
    assert local_resp.recent_events[0]["privacy_tier"] == "local_only"

    # Temporal isolation via as_of
    past_resp = retriever.retrieve(
        RetrieveRequest(
            query="When is migration date?",
            max_privacy_tier="local_only",
            as_of=t1,
        )
    )
    assert past_resp.recent_events == []

    # Grounded /v1/ask includes unconsolidated recent observations
    ask_res = retriever.ask("What port is staging deploy using?", max_privacy_tier="local_only")
    assert gw.complete_text.call_count == 1
    assert "Recent Unconsolidated Observations" in ask_res["answer"]
    assert "9443" in ask_res["answer"]


def test_api_scheduler_wakes_on_event_ingest_and_skips_idle_consolidation(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PIME_SCHEDULER_STARTUP_DELAY_SECONDS", "0.02")
    monkeypatch.setenv("PIME_CONSOLIDATION_DEBOUNCE_SECONDS", "0.05")

    cfg = load_config(tmp_path)
    store = PostgresMemoryStore(
        config=cfg, connection_factory=create_in_memory_connection_factory()
    )
    store.ensure_schema()
    graph = BiTemporalGraphStore(config=cfg, graph=create_in_memory_graph())
    bc = BriefCompiler(pime_dir=cfg.pime_dir, store=store, graph=graph)
    gw = MagicMock()
    gw.embed.return_value = [0.0] * 768

    consolidated_calls: list[int] = []

    def _fake_consolidate(batch_limit: int = 50):
        pending = store.list_unconsolidated_events("local_only", limit=batch_limit)
        if pending:
            store.mark_events_consolidated([ev.id for ev in pending])
        consolidated_calls.append(len(pending))
        return {"events_processed": len(pending)}

    fake_refl = MagicMock()
    fake_refl.run_consolidation_cycle.side_effect = _fake_consolidate
    fake_wat = MagicMock()
    fake_wat.check_due_loops.return_value = []

    app = create_app(
        config=cfg,
        store=store,
        graph=graph,
        gateway=gw,
        brief_compiler=bc,
        reflector=fake_refl,
        watcher=fake_wat,
        start_scheduler=True,
        scheduler_interval_seconds=0.15,
    )

    headers = {"Authorization": f"Bearer {cfg.auth_token}"}
    with TestClient(app) as client:
        # Let startup check + one idle interval pass with 0 pending events
        time.sleep(0.22)
        assert consolidated_calls == []

        # Posting an event wakes debounced consolidation well before 1 hour
        resp = client.post(
            "/v1/events",
            headers=headers,
            json={
                "source": "tori",
                "event_type": "user_note",
                "title": "Wakeup test",
                "content_text": "Remember to renew SSL cert next week.",
                "privacy_tier": "local_only",
            },
        )
        assert resp.status_code == 202

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not consolidated_calls:
            time.sleep(0.03)

    assert consolidated_calls == [1]


def test_ensure_local_db_containers_starts_only_unreachable_loopback_ports(
    tmp_path: Path,
) -> None:
    cfg = load_config(tmp_path)

    with (
        patch("pime_brain.cli._tcp_reachable", return_value=True),
        patch("pime_brain.cli.subprocess.run") as mock_run,
    ):
        _ensure_local_db_containers(cfg, wait_seconds=0.1)
        mock_run.assert_not_called()

    call_states = {
        ("127.0.0.1", cfg.postgres_port): [False, True],
        ("127.0.0.1", cfg.falkordb_port): [True, True],
    }

    def _fake_tcp(host: str, port: int, timeout: float = 0.4) -> bool:
        seq = call_states[(host, port)]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    with (
        patch("pime_brain.cli._tcp_reachable", side_effect=_fake_tcp),
        patch("pime_brain.cli.shutil.which", return_value="/opt/homebrew/bin/docker"),
        patch("pime_brain.cli.subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=0)
        _ensure_local_db_containers(cfg, wait_seconds=0.5)
        mock_run.assert_called_once_with(
            ["/opt/homebrew/bin/docker", "start", "pime-postgres"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
