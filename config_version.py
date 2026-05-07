"""
config_version.py — Config versioning & tracking.

Every trade records:
- strategy version
- feature weights version
- risk config version

Allows tracing historical performance back to configs.

Why: without this, you can't explain why performance changed.
"""
import json
import logging
import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional

log = logging.getLogger(__name__)


@dataclass
class ConfigVersion:
    """Immutable config snapshot."""
    version_id: str  # hash-based
    created_at: str
    config_type: str  # strategy|weights|risk
    hash_value: str  # sha256 of config
    description: str
    config_data: Dict[str, Any]


class ConfigVersionManager:
    """Track configuration history."""

    def __init__(self, config_dir: str = "./configs"):
        self.config_dir = Path(config_dir)
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.version_log = self.config_dir / "versions.jsonl"
        self._current_versions: Dict[str, ConfigVersion] = {}

    def register_config(
        self,
        config_type: str,
        config_data: Dict[str, Any],
        description: str = "",
    ) -> ConfigVersion:
        """
        Register a new config version.
        
        Returns ConfigVersion object with hash and ID.
        """
        hash_value = self._compute_hash(config_data)
        version_id = f"{config_type}_{hash_value[:8]}"

        version = ConfigVersion(
            version_id=version_id,
            created_at=datetime.utcnow().isoformat() + "Z",
            config_type=config_type,
            hash_value=hash_value,
            description=description,
            config_data=config_data,
        )

        # Persist
        entry = {
            "version_id": version.version_id,
            "created_at": version.created_at,
            "config_type": version.config_type,
            "hash_value": version.hash_value,
            "description": version.description,
        }
        with open(self.version_log, 'a') as f:
            f.write(json.dumps(entry) + '\n')

        # Cache
        self._current_versions[config_type] = version

        log.info(f"Registered config version {version_id}: {description}")
        return version

    def get_current_version(self, config_type: str) -> Optional[ConfigVersion]:
        """Get active version for config type."""
        return self._current_versions.get(config_type)

    def get_current_versions(self) -> Dict[str, str]:
        """Get all active version IDs as a dict."""
        return {
            ctype: version.version_id
            for ctype, version in self._current_versions.items()
        }

    def export_versions(self) -> Dict[str, Any]:
        """Export all current versions for recording with trades."""
        return self.get_current_versions()

    def load_version_history(self) -> list:
        """Load all recorded versions."""
        if not self.version_log.exists():
            return []

        history = []
        with open(self.version_log, 'r') as f:
            for line in f:
                history.append(json.loads(line))
        return history

    @staticmethod
    def _compute_hash(data: Dict[str, Any]) -> str:
        """Compute SHA256 of config."""
        json_str = json.dumps(data, sort_keys=True)
        return hashlib.sha256(json_str.encode()).hexdigest()


# Global config version manager
_config_mgr: Optional[ConfigVersionManager] = None


def get_config_manager() -> ConfigVersionManager:
    """Get or create global config manager."""
    global _config_mgr
    if _config_mgr is None:
        _config_mgr = ConfigVersionManager()
    return _config_mgr


def create_feature_weights_version(weights: Dict[str, float]) -> str:
    """Register feature weights and return version ID."""
    mgr = get_config_manager()
    version = mgr.register_config(
        config_type="feature_weights",
        config_data=weights,
        description="Feature contribution weights",
    )
    return version.version_id


def create_risk_config_version(risk_config: Dict[str, Any]) -> str:
    """Register risk config and return version ID."""
    mgr = get_config_manager()
    version = mgr.register_config(
        config_type="risk_config",
        config_data=risk_config,
        description="Risk management parameters",
    )
    return version.version_id


def create_strategy_version(strategy_config: Dict[str, Any]) -> str:
    """Register strategy config and return version ID."""
    mgr = get_config_manager()
    version = mgr.register_config(
        config_type="strategy",
        config_data=strategy_config,
        description="Strategy parameters",
    )
    return version.version_id
