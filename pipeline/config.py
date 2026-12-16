"""Load pipeline/config.yaml, filling ${VAR} from the environment and .env."""
import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1"


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def load_config() -> dict:
    _load_dotenv(ROOT / ".env")
    text = (ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8")
    text = re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), text)
    return yaml.safe_load(text)


def user_agent_suffix(cfg: dict) -> str:
    email = cfg.get("contact_email")
    if not email:
        raise SystemExit("CONTACT_EMAIL is not set in .env; the scraper must identify a contact.")
    return f"atl-permit-heatmap/{VERSION} (personal research archive; contact: {email})"
