"""Central configuration for Glimpse."""

import glob
import logging
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if os.getenv("GLIMPSE_DEMO") != "1":
    load_dotenv(PROJECT_ROOT / ".env")

GLIMPSE_DATA_DIR = Path(os.getenv("GLIMPSE_DATA_DIR") or PROJECT_ROOT / "glimpse-data").resolve()
GLIMPSE_CONFIGS_DIR = Path(os.getenv("GLIMPSE_CONFIGS_DIR") or PROJECT_ROOT / "glimpse-config").resolve()
CANDIDATES_DIR = GLIMPSE_DATA_DIR / "candidates"
LOGS_DIR = GLIMPSE_DATA_DIR / "logs"
DEMO_MODE = os.getenv("GLIMPSE_DEMO") == "1" or any(
    (folder / ".synthetic").exists() for folder in (GLIMPSE_DATA_DIR, GLIMPSE_CONFIGS_DIR)
)


class GreenhouseConfig(BaseModel):
    client_id: str
    client_secret: str
    auth_url: str = "https://auth.greenhouse.io/token"
    api_base_url: str = "https://harvest.greenhouse.io/v3"


class TypesenseConfig(BaseModel):
    api_key: str
    host: str = "localhost"
    port: int = 8108
    protocol: str = "http"
    collection_name: str = "candidates"


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000


class JobConfig(BaseModel):
    name: str
    category: str
    greenhouse_job_ids: list[int] = []
    description: str = ""
    requirements: list[str] = []
    preferred_experience: list[str] = []
    jd_path: str = ""  # path to full job description markdown, relative to glimpse-config/


def get_greenhouse_config() -> GreenhouseConfig:
    if DEMO_MODE:
        raise RuntimeError("Greenhouse is disabled for generated data")
    client_id = os.getenv("GREENHOUSE_CLIENT_ID", "")
    client_secret = os.getenv("GREENHOUSE_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        raise ValueError(
            "GREENHOUSE_CLIENT_ID and GREENHOUSE_CLIENT_SECRET must be set in .env"
        )
    return GreenhouseConfig(client_id=client_id, client_secret=client_secret)


def get_typesense_config() -> TypesenseConfig:
    return TypesenseConfig(
        api_key=os.getenv("TYPESENSE_API_KEY", ""),
        host=os.getenv("TYPESENSE_HOST", "localhost"),
        port=int(os.getenv("TYPESENSE_PORT", "8108")),
    )


def get_server_config() -> ServerConfig:
    return ServerConfig(
        host=os.getenv("GLIMPSE_HOST", "127.0.0.1"),
        port=int(os.getenv("GLIMPSE_PORT", "8000")),
    )


def load_job_configs() -> list[JobConfig]:
    """Load job configs that have greenhouse_job_ids set."""
    configs = load_all_job_configs()
    return [c for c in configs if c.greenhouse_job_ids]


def load_all_job_configs() -> list[JobConfig]:
    """Load all job config YAML files from glimpse-config/jobs/."""
    jobs_dir = GLIMPSE_CONFIGS_DIR / "jobs"
    if not jobs_dir.exists():
        logger.warning("Jobs config directory not found: %s", jobs_dir)
        return []

    configs = []
    for path in sorted(jobs_dir.glob("*.yaml")):
        if path.name.startswith("."):
            continue
        try:
            with open(path) as f:
                data = yaml.safe_load(f)
            if data:
                configs.append(JobConfig(**data))
        except yaml.YAMLError as e:
            logger.warning("Failed to parse %s: %s", path, e)
        except Exception as e:
            logger.warning("Failed to load job config %s: %s", path, e)
    return configs
