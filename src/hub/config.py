"""설정 로딩: 기본값 < config.toml < 환경변수(.env 포함) < CLI 플래그 (SPEC §6)."""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class GeneralCfg(BaseModel):
    data_dir: str = "data"
    wiki_dir: str = "wiki"
    log_dir: str = "logs"
    timezone: str = "Asia/Seoul"
    retention_days: int = 365
    overlap_minutes: int = 10
    search_tokenizer: Literal["trigram", "unicode61"] = "trigram"


class MeCfg(BaseModel):
    clickup_user_id: int = 0
    github_login: str = ""
    slack_user_id: str = ""
    display_name: str = "me"


class ClickUpCfg(BaseModel):
    enabled: bool = True
    team_ids: list[str] = []
    list_ids: list[str] = []
    backfill_days: int = 30
    page_size: int = Field(default=100, le=100)
    include_closed: bool = True
    comments_for_days: int = 30
    min_interval_s: float = 0.65


class GitHubCfg(BaseModel):
    enabled: bool = True
    repos: list[str] = []
    backfill_days: int = 30
    include_commits: bool = True
    include_pr_comments: bool = True
    min_interval_s: float = 0.1


class SlackCfg(BaseModel):
    enabled: bool = False
    workspace_url: str = ""
    channels: list[str] = []
    include_private: bool = False
    include_threads: bool = True
    max_threads_per_run: int = 200
    backfill_days: int = 14
    min_interval_s: float = 1.0
    ignore_subtypes: list[str] = [
        "channel_join",
        "channel_leave",
        "channel_topic",
        "channel_purpose",
        "channel_name",
    ]


class LlmCfg(BaseModel):
    enabled: bool = False
    provider: Literal["none", "openai-compatible", "anthropic"] = "none"
    model: str = ""
    base_url: str = ""
    max_input_chars: int = 48000
    batch_items: int = 40
    temperature: float = 0.0
    timeout_s: int = 90

    @property
    def active(self) -> bool:
        return self.enabled and self.provider != "none"


class CompileCfg(BaseModel):
    max_batches_per_run: int = 20
    backfill_max_batches: int = 5
    review_confidence_below: float = 0.6
    allow_new_pages: bool = True
    history_keep: int = 20


class RedactionCfg(BaseModel):
    enabled: bool = True
    replacement: str = "[REDACTED]"
    patterns: list[str] = [
        r"xox[abprs]-[A-Za-z0-9-]{10,}",
        r"gh[pousr]_[A-Za-z0-9]{20,}",
        r"github_pat_[A-Za-z0-9_]{20,}",
        r"sk-[A-Za-z0-9]{20,}",
        r"(?i)(password|passwd|secret|token)\s*[:=]\s*\S+",
    ]


class LaunchdCfg(BaseModel):
    label: str = "com.example.wikihub.daily"
    morning: str = "09:30"
    evening: str = "19:30"
    weekdays_only: bool = True


class Secrets(BaseSettings):
    """비밀값·환경 스위치. 값은 로그/예외 메시지에 절대 넣지 않는다."""

    model_config = SettingsConfigDict(extra="ignore", env_file_encoding="utf-8")

    clickup_api_token: SecretStr | None = None
    github_token: SecretStr | None = None
    slack_token: SecretStr | None = None
    enable_slack: bool | None = None
    hub_llm_api_key: SecretStr | None = None
    hub_llm_provider: str | None = None
    hub_llm_model: str | None = None
    hub_llm_base_url: str | None = None
    hub_log_level: str = "INFO"
    hub_token_source: Literal["env", "keychain"] = "env"
    hub_offline: bool = False


class Settings(BaseModel):
    root: Path
    general: GeneralCfg = GeneralCfg()
    me: MeCfg = MeCfg()
    clickup: ClickUpCfg = ClickUpCfg()
    github: GitHubCfg = GitHubCfg()
    slack: SlackCfg = SlackCfg()
    llm: LlmCfg = LlmCfg()
    compile: CompileCfg = CompileCfg()
    projects: dict[str, list[str]] = {}
    redaction: RedactionCfg = RedactionCfg()
    launchd: LaunchdCfg = LaunchdCfg()
    secrets: Secrets = Field(default_factory=Secrets)

    @property
    def data_dir(self) -> Path:
        return self.root / self.general.data_dir

    @property
    def wiki_dir(self) -> Path:
        return self.root / self.general.wiki_dir

    @property
    def log_dir(self) -> Path:
        return self.root / self.general.log_dir

    @property
    def db_path(self) -> Path:
        return self.data_dir / "hub.db"

    @property
    def offline(self) -> bool:
        return self.secrets.hub_offline

    def token(self, name: str) -> str | None:
        """name: clickup_api_token | github_token | slack_token | hub_llm_api_key."""
        if self.secrets.hub_token_source == "keychain":
            return _keychain(name)
        value = getattr(self.secrets, name)
        return value.get_secret_value() if value else None


def _keychain(name: str) -> str | None:
    r = subprocess.run(
        ["security", "find-generic-password", "-s", f"hub:{name}", "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    return r.stdout.strip() or None if r.returncode == 0 else None


def load_settings(root: Path | None = None, *, offline: bool = False) -> Settings:
    root = (root or Path(os.environ.get("HUB_ROOT", Path.cwd()))).resolve()
    cfg_path = root / "config.toml"
    data = tomllib.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    env_file = root / ".env"
    flags = {"hub_offline": True} if offline else {}
    secrets = Secrets(_env_file=env_file if env_file.exists() else None, **flags)  # type: ignore[call-arg]
    settings = Settings(root=root, secrets=secrets, **data)

    if secrets.enable_slack is not None:
        settings.slack.enabled = secrets.enable_slack
    if secrets.hub_llm_provider:
        settings.llm.provider = secrets.hub_llm_provider  # type: ignore[assignment]
    if secrets.hub_llm_model:
        settings.llm.model = secrets.hub_llm_model
    if secrets.hub_llm_base_url:
        settings.llm.base_url = secrets.hub_llm_base_url
    return Settings.model_validate(settings.model_dump() | {"secrets": secrets})
