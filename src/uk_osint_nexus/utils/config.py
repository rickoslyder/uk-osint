"""Configuration management for UK OSINT Nexus."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..primitives.sources import SourceId

# Try to load from .env if python-dotenv is available
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


@dataclass
class Config:
    """Application configuration."""

    # API Keys (loaded from environment)
    companies_house_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("COMPANIES_HOUSE_API_KEY")
    )
    mot_history_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("MOT_HISTORY_API_KEY")
    )
    charity_commission_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("CHARITY_COMMISSION_API_KEY")
    )
    fca_api_key: Optional[str] = field(default_factory=lambda: os.getenv("FCA_API_KEY"))
    fca_email: Optional[str] = field(default_factory=lambda: os.getenv("FCA_EMAIL"))
    dvla_api_key: Optional[str] = field(default_factory=lambda: os.getenv("DVLA_API_KEY"))

    # Rate limits (requests per second)
    companies_house_rate_limit: float = 2.0
    mot_history_rate_limit: float = 1.0
    bailii_rate_limit: float = 1.0
    contracts_finder_rate_limit: float = 2.0

    # Cache settings
    cache_enabled: bool = True
    cache_ttl_seconds: int = 3600  # 1 hour default
    cache_dir: Path = field(default_factory=lambda: Path.home() / ".cache" / "uk-osint-nexus")

    # Database
    database_path: Path = field(
        default_factory=lambda: Path.home() / ".local" / "share" / "uk-osint-nexus" / "osint.db"
    )

    # Export settings
    export_dir: Path = field(default_factory=lambda: Path.cwd() / "osint_exports")

    def __post_init__(self) -> None:
        """Ensure local cache/data directories exist when filesystem is writable."""
        for directory in (self.cache_dir, self.database_path.parent):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    def has_companies_house_key(self) -> bool:
        """Check if Companies House API key is configured."""
        return bool(self.companies_house_api_key)

    def has_mot_history_key(self) -> bool:
        """Check if MOT History API key is configured."""
        return bool(self.mot_history_api_key)

    def has_charity_commission_key(self) -> bool:
        """Check if Charity Commission API key is configured."""
        return bool(self.charity_commission_api_key)

    def has_fca_credentials(self) -> bool:
        """Check if FCA Register credentials are configured."""
        return bool(self.fca_api_key and self.fca_email)

    def has_dvla_key(self) -> bool:
        """Check if DVLA API key is configured."""
        return bool(self.dvla_api_key)

    def has_key_for_source(self, source_id: SourceId) -> bool:
        """Return whether credentials are present for ``source_id``."""
        if source_id in (
            SourceId.COMPANIES_HOUSE,
            SourceId.DISQUALIFIED_DIRECTORS,
            SourceId.PSC_REGISTER,
        ):
            return self.has_companies_house_key()
        if source_id == SourceId.MOT_HISTORY:
            return self.has_mot_history_key()
        if source_id == SourceId.CHARITY_COMMISSION:
            return self.has_charity_commission_key()
        if source_id == SourceId.FCA_REGISTER:
            return self.has_fca_credentials()
        if source_id == SourceId.DVLA_VEHICLE:
            return self.has_dvla_key()
        return True


# Global config instance
_config: Optional[Config] = None


def get_config() -> Config:
    """Get the global configuration instance."""
    global _config
    if _config is None:
        _config = Config()
    return _config


def set_config(config: Config) -> None:
    """Set the global configuration instance."""
    global _config
    _config = config
