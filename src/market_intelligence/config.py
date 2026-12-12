"""Configuration loading and strict validation.

Unknown keys, wrong types and secret-shaped keys are hard errors so that typos
cannot silently fall back to defaults and credentials cannot land in a file
that might be committed. Secrets belong in the macOS Keychain.
"""

from __future__ import annotations

import os
import re
import tomllib
from datetime import date
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigError

HARD_MAX_ASSETS = 50
# hyperliquid: public read-only market data; tiingo: listed stocks, needs the owner's key in the
# macOS Keychain AND a plan whose terms allow storage and backtesting (tiingo_plan = "power", see
# docs/providers/tiingo.md); fixture: synthetic demo data (demo assets only); legend: inactive,
# see docs/providers/legend.md.
KNOWN_PROVIDERS = ("hyperliquid", "tiingo", "fixture", "legend")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
# Matches whole key names or their final component (api_key, auth_token, password,
# client_secret) but not unrelated names such as max_tokens or token_budget.
SECRET_KEY = re.compile(
    r"(^|[_-])(api[_-]?key|apikey|secret|token|password|passwd|passphrase|private[_-]?key"
    r"|credentials?|bearer)$",
    re.I,
)


@dataclass(frozen=True)
class AppSection:
    environment: str = "research"
    research_only: bool = True


@dataclass(frozen=True)
class DataSection:
    dir: str = ""
    history_start: str = "2024-01-02"
    stale_after_periods: int = 1
    fetch_attempts: int = 3


@dataclass(frozen=True)
class WatchlistSection:
    max_assets: int = HARD_MAX_ASSETS


@dataclass(frozen=True)
class AnalysisSection:
    horizon_min_days: int = 1
    horizon_max_days: int = 5
    neutral_return_band: float = 0.0
    # Stage-1 screening thresholds (research configuration, not validated signals).
    screen_abs_roc20: float = 0.10
    screen_volume_z: float = 2.0
    candidate_queue_max: int = 10
    # Total research_candidates rows kept (history); the oldest low-value rows are pruned.
    candidate_history_max: int = 500


@dataclass(frozen=True)
class LoggingSection:
    level: str = "INFO"
    json: bool = False
    redact: bool = True


@dataclass(frozen=True)
class ProvidersSection:
    enabled: tuple[str, ...] = ("hyperliquid", "fixture")
    # Tiingo's Terms (updated 2026-12-03) forbid persistent storage (§1.6(a)) and backtesting /
    # predictive models (§1.7(c)) on Starter and trial plans. Atlas stores bars and backtests, so
    # Tiingo can be enabled only when the owner states they hold a Power plan.
    tiingo_plan: str = "none"


@dataclass(frozen=True)
class AlertsSection:
    enabled: bool = False
    cooldown_minutes: int = 240
    quiet_start: str = "22:00"
    quiet_end: str = "07:00"
    notify_hold: bool = False


@dataclass(frozen=True)
class SimSection:
    starting_balance: float = 100000.0
    fees_bps: float = 5.0
    spread_bps: float = 4.0
    slippage_bps: float = 3.0
    benchmark_asset_id: str = ""
    max_position_pct: float = 20.0


@dataclass(frozen=True)
class UISection:
    host: str = "127.0.0.1"
    port: int = 8765
    refresh_seconds: int = 60


@dataclass(frozen=True)
class ServiceSection:
    ingest_interval_minutes: int = 15
    analysis_interval_minutes: int = 60
    outcomes_interval_minutes: int = 30
    alerts_interval_minutes: int = 15
    discovery_interval_minutes: int = 1440  # Atlas selection, once a day
    tick_seconds: int = 300
    assets_per_tick: int = 10
    reduce_on_battery: bool = True
    reduce_on_memory_pressure: bool = True


@dataclass(frozen=True)
class ResearchSection:
    modules: tuple[str, ...] = ("technical", "quantitative", "market_context", "news_event",
                                "trader_pattern")
    max_ai_candidates: int = 5


@dataclass(frozen=True)
class AISection:
    ollama_enabled: bool = False
    ollama_model: str = "llama3.2:3b"
    ollama_timeout_s: float = 20.0
    ollama_max_queue: int = 5
    ollama_daily_calls: int = 50
    claude_enabled: bool = False
    claude_task_budget_usd: float = 0.0


SECTIONS: dict[str, type] = {
    "app": AppSection,
    "data": DataSection,
    "watchlist": WatchlistSection,
    "analysis": AnalysisSection,
    "logging": LoggingSection,
    "providers": ProvidersSection,
    "alerts": AlertsSection,
    "service": ServiceSection,
    "sim": SimSection,
    "ui": UISection,
    "research": ResearchSection,
    "ai": AISection,
}


@dataclass(frozen=True)
class Config:
    app: AppSection = AppSection()
    data: DataSection = DataSection()
    watchlist: WatchlistSection = WatchlistSection()
    analysis: AnalysisSection = AnalysisSection()
    logging: LoggingSection = LoggingSection()
    providers: ProvidersSection = ProvidersSection()
    alerts: AlertsSection = AlertsSection()
    service: ServiceSection = ServiceSection()
    sim: SimSection = SimSection()
    ui: UISection = UISection()
    research: ResearchSection = ResearchSection()
    ai: AISection = AISection()
    source: Path | None = None

    @classmethod
    def defaults(cls) -> "Config":
        return cls()

    @classmethod
    def discover(cls, explicit: str | Path | None = None) -> "Config":
        """--config > $MI_CONFIG > ./config/config.toml > built-in defaults."""
        if explicit:
            return cls.load(Path(explicit))
        env = os.environ.get("MI_CONFIG")
        if env:
            return cls.load(Path(env))
        local = Path.cwd() / "config" / "config.toml"
        if local.is_file():
            return cls.load(local)
        return cls.defaults()

    @classmethod
    def load(cls, path: Path | str) -> "Config":
        path = Path(path)
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ConfigError(str(path), "file not found") from None
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(str(path), f"invalid TOML: {exc}") from None
        return cls.from_dict(raw, source=path)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], source: Path | None = None) -> "Config":
        _reject_secrets(raw, "")
        sections: dict[str, Any] = {}
        for name, value in raw.items():
            if name not in SECTIONS:
                raise ConfigError(name, f"unknown section (allowed: {', '.join(SECTIONS)})")
            if not isinstance(value, dict):
                raise ConfigError(name, "must be a table")
            sections[name] = _build_section(name, SECTIONS[name], value)
        cfg = cls(**sections, source=source)
        _validate(cfg)
        return cfg


def _reject_secrets(node: Any, prefix: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            dotted = f"{prefix}.{key}" if prefix else key
            if SECRET_KEY.search(key):
                raise ConfigError(
                    dotted,
                    "secret-like keys are not allowed in config files; "
                    "store credentials in the macOS Keychain",
                )
            _reject_secrets(value, dotted)


def _build_section(name: str, section_cls: type, values: dict[str, Any]):
    defaults = section_cls()
    kwargs = {}
    for key, value in values.items():
        field = f"{name}.{key}"
        if not hasattr(defaults, key):
            raise ConfigError(field, "unknown key")
        expected = getattr(defaults, key)
        kwargs[key] = _coerce(field, value, expected)
    return section_cls(**kwargs)


def _coerce(field: str, value: Any, expected: Any) -> Any:
    # bool is a subclass of int in Python, so check it explicitly first.
    if isinstance(expected, bool):
        if not isinstance(value, bool):
            raise ConfigError(field, "must be true or false")
        return value
    if isinstance(expected, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(field, "must be an integer")
        return value
    if isinstance(expected, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(field, "must be a number")
        return float(value)
    if isinstance(expected, str):
        if not isinstance(value, str):
            raise ConfigError(field, "must be a string")
        return value
    if isinstance(expected, tuple):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(field, "must be a list of strings")
        return tuple(value)
    raise ConfigError(field, "unsupported type")  # pragma: no cover


def _validate(cfg: Config) -> None:
    if cfg.app.environment != "research":
        raise ConfigError("app.environment", 'only "research" is supported')
    if cfg.app.research_only is not True:
        raise ConfigError("app.research_only", "must be true; this application has no execution path")
    if not 1 <= cfg.watchlist.max_assets <= HARD_MAX_ASSETS:
        raise ConfigError(
            "watchlist.max_assets", f"must be between 1 and {HARD_MAX_ASSETS} (hard cap)"
        )
    a = cfg.analysis
    if not 1 <= a.horizon_max_days <= 5:
        raise ConfigError("analysis.horizon_max_days", "must be between 1 and 5")
    if not 1 <= a.horizon_min_days <= a.horizon_max_days:
        raise ConfigError("analysis.horizon_min_days", "must be between 1 and horizon_max_days")
    if not 0.0 <= a.neutral_return_band < 0.1:
        raise ConfigError("analysis.neutral_return_band", "must be >= 0 and < 0.1")
    try:
        date.fromisoformat(cfg.data.history_start)
    except ValueError:
        raise ConfigError("data.history_start", "must be YYYY-MM-DD") from None
    if not 0 <= cfg.data.stale_after_periods <= 10:
        raise ConfigError("data.stale_after_periods", "must be between 0 and 10")
    if not 1 <= cfg.data.fetch_attempts <= 5:
        raise ConfigError("data.fetch_attempts", "must be between 1 and 5 (bounded retries)")
    if not 0 < a.screen_abs_roc20 < 1 or not 0 < a.screen_volume_z < 10:
        raise ConfigError("analysis.screen_abs_roc20", "screen thresholds out of range")
    if not 1 <= a.candidate_queue_max <= 50:
        raise ConfigError("analysis.candidate_queue_max", "must be between 1 and 50 (bounded queue)")
    if not max(50, a.candidate_queue_max) <= a.candidate_history_max <= 100_000:
        raise ConfigError("analysis.candidate_history_max",
                          "must be between 50 (and at least candidate_queue_max) and 100000 (bounded history)")
    if cfg.logging.level.upper() not in LOG_LEVELS:
        raise ConfigError("logging.level", f"must be one of {', '.join(LOG_LEVELS)}")
    unknown = [p for p in cfg.providers.enabled if p not in KNOWN_PROVIDERS]
    if unknown:
        raise ConfigError(
            "providers.enabled",
            f"unknown or unverified provider(s) {unknown}; available: {list(KNOWN_PROVIDERS)}",
        )
    if cfg.providers.tiingo_plan not in ("none", "power"):
        raise ConfigError("providers.tiingo_plan", 'must be "none" or "power"')
    if "tiingo" in cfg.providers.enabled and cfg.providers.tiingo_plan != "power":
        raise ConfigError(
            "providers.tiingo_plan",
            "Tiingo's Terms forbid storing data and backtesting on Starter/trial plans (§1.6(a), §1.7(c)); "
            'enable tiingo only with a Power plan and tiingo_plan = "power"',
        )
    from .research.base import MODULES

    unknown_modules = [m for m in cfg.research.modules if m not in MODULES]
    if unknown_modules:
        raise ConfigError("research.modules", f"unknown module(s) {unknown_modules}")
    if not 0 <= cfg.research.max_ai_candidates <= 20:
        raise ConfigError("research.max_ai_candidates", "must be between 0 and 20")
    a = cfg.ai
    if not 5 <= a.ollama_timeout_s <= 120:
        raise ConfigError("ai.ollama_timeout_s", "must be between 5 and 120 seconds")
    if not 1 <= a.ollama_max_queue <= 20:
        raise ConfigError("ai.ollama_max_queue", "must be between 1 and 20")
    if not 0 <= a.ollama_daily_calls <= 500:
        raise ConfigError("ai.ollama_daily_calls", "must be between 0 and 500")
    if a.claude_enabled and a.claude_task_budget_usd <= 0:
        raise ConfigError("ai.claude_task_budget_usd", "enabling Claude requires a positive task budget")
    if a.claude_enabled:
        raise ConfigError("ai.claude_enabled", "Claude is disabled in this build: no credentials are configured")
    al = cfg.alerts
    _clock_time = __import__("re").compile(r"^([01]\d|2[0-3]):[0-5]\d$")
    for field in ("quiet_start", "quiet_end"):
        if not _clock_time.match(getattr(al, field)):
            raise ConfigError(f"alerts.{field}", "must be HH:MM (24h)")
    if not 0 <= al.cooldown_minutes <= 1440:
        raise ConfigError("alerts.cooldown_minutes", "must be between 0 and 1440")
    sv = cfg.service
    for field in ("ingest_interval_minutes", "analysis_interval_minutes", "outcomes_interval_minutes",
                  "alerts_interval_minutes"):
        if not 1 <= getattr(sv, field) <= 1440:
            raise ConfigError(f"service.{field}", "must be between 1 and 1440 minutes")
    if not 360 <= sv.discovery_interval_minutes <= 10080:
        raise ConfigError("service.discovery_interval_minutes", "must be between 360 and 10080 minutes")
    if not 10 <= sv.tick_seconds <= 3600:
        raise ConfigError("service.tick_seconds", "must be between 10 and 3600")
    if not 1 <= sv.assets_per_tick <= 50:
        raise ConfigError("service.assets_per_tick", "must be between 1 and 50 (bounded work)")
    sim = cfg.sim
    if sim.starting_balance <= 0:
        raise ConfigError("sim.starting_balance", "must be positive (hypothetical balance)")
    for field in ("fees_bps", "spread_bps", "slippage_bps"):
        if not 0 <= getattr(sim, field) <= 200:
            raise ConfigError(f"sim.{field}", "must be between 0 and 200 bps")
    if not 0 < sim.max_position_pct <= 100:
        raise ConfigError("sim.max_position_pct", "must be between 0 and 100 (no leverage)")
    if cfg.ui.host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("ui.host", "the dashboard binds to loopback only")
    if not 1024 <= cfg.ui.port <= 65535:
        raise ConfigError("ui.port", "must be between 1024 and 65535")
