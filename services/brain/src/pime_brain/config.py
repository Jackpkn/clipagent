"""PIME Brain configuration and environment initialization."""

from dataclasses import dataclass
import os
from pathlib import Path
import secrets
from typing import Literal

PrivacyTier = Literal["local_only", "sanitized_cloud", "public"]


@dataclass(frozen=True)
class BrainConfig:
    """Configuration settings for PIME Brain service."""

    pime_dir: Path
    auth_token: str
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5433
    postgres_db: str = "pime_brain"
    postgres_user: str = "pime"
    postgres_password: str = "pime_secret"
    falkordb_host: str = "127.0.0.1"
    falkordb_port: int = 6380
    api_host: str = "127.0.0.1"
    api_port: int = 8420
    embedding_model: str = "nomic-embed-text"
    embedding_dim: int = 768
    ollama_host: str = "http://127.0.0.1:11434"
    quietness_max_alerts_per_week: int = 2
    quietness_window_days: int = 7

    @property
    def pime_home(self) -> Path:
        """Returns root ~/.pime directory path."""
        return self.pime_dir

    @property
    def postgres_dsn(self) -> str:
        """Returns standard PostgreSQL connection URI."""
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}@"
            f"{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


def load_config(pime_dir: Path | str | None = None) -> BrainConfig:
    """Loads BrainConfig, ensuring ~/.pime directory structure and auth_token."""
    if pime_dir is None:
        env_dir = os.environ.get("PIME_DIR")
        target_dir = Path(env_dir) if env_dir else Path.home() / ".pime"
    else:
        target_dir = Path(pime_dir)

    target_dir = target_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    # Required directories for procedural skills, topic dossiers, and plan drafts
    (target_dir / "skills" / "procedural").mkdir(parents=True, exist_ok=True)
    (target_dir / "briefs" / "topics").mkdir(parents=True, exist_ok=True)
    (target_dir / "drafts").mkdir(parents=True, exist_ok=True)

    # 0600 bearer token
    token_file = target_dir / "auth_token"
    if token_file.is_file():
        token_file.chmod(0o600)
        token = token_file.read_text(encoding="utf-8").strip()
    else:
        token = secrets.token_hex(32)
        # Write token file with strict 0600 permissions
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(token_file), flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{token}\n")
        # Ensure mode explicitly
        token_file.chmod(0o600)

    # Optional environment overrides while preserving defaults
    postgres_host = os.environ.get("PIME_POSTGRES_HOST", "127.0.0.1")
    postgres_port = int(os.environ.get("PIME_POSTGRES_PORT", "5433"))
    postgres_db = os.environ.get("PIME_POSTGRES_DB", "pime_brain")
    postgres_user = os.environ.get("PIME_POSTGRES_USER", "pime")
    postgres_password = os.environ.get("PIME_POSTGRES_PASSWORD", "pime_secret")

    falkordb_host = os.environ.get("PIME_FALKORDB_HOST", "127.0.0.1")
    falkordb_port = int(os.environ.get("PIME_FALKORDB_PORT", "6380"))

    api_host = os.environ.get("PIME_API_HOST", "127.0.0.1")
    api_port = int(os.environ.get("PIME_API_PORT", "8420"))

    embedding_model = os.environ.get("PIME_EMBEDDING_MODEL", "nomic-embed-text")
    embedding_dim = int(os.environ.get("PIME_EMBEDDING_DIM", "768"))
    ollama_host = os.environ.get("PIME_OLLAMA_HOST", "http://127.0.0.1:11434")

    return BrainConfig(
        pime_dir=target_dir,
        auth_token=token,
        postgres_host=postgres_host,
        postgres_port=postgres_port,
        postgres_db=postgres_db,
        postgres_user=postgres_user,
        postgres_password=postgres_password,
        falkordb_host=falkordb_host,
        falkordb_port=falkordb_port,
        api_host=api_host,
        api_port=api_port,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        ollama_host=ollama_host,
    )
