"""Settings read from the environment."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    index_path: Path
    tokens_path: Path
    rate_limit: int = 60

    @classmethod
    def from_env(cls) -> "Settings":
        state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        return cls(
            index_path=Path(os.environ.get("WARROOM_API_INDEX", state / "warroom-api/index.sqlite")),
            tokens_path=Path(os.environ.get("WARROOM_API_TOKENS", config / "warroom-api/tokens.json")),
            rate_limit=int(os.environ.get("WARROOM_API_RATE_LIMIT", "60")),
        )
