import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from cgd.domain.models import Profile

USER_CONFIG = Path.home() / ".config" / "cgd" / "config.toml"


def _default_data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "cgd"


class ProfileSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    temperature: float = 0.7
    # Enough for a file of about 700 lines, which has to be written in one piece.
    max_output_tokens: int = Field(default=8000, gt=0)
    max_thinking_tokens: int = Field(default=0, ge=0, description="0 turns thinking off")


def _default_profiles() -> dict[Profile, ProfileSettings]:
    return {
        Profile.CHAT: ProfileSettings(),
        Profile.REASON: ProfileSettings(
            temperature=0.6, max_output_tokens=6000, max_thinking_tokens=3000
        ),
        Profile.BACKGROUND: ProfileSettings(temperature=0, max_output_tokens=1200),
        Profile.TOOLS: ProfileSettings(temperature=0.2, max_output_tokens=4000),
    }


def _default_dirs() -> list[Path]:
    """The whole home directory. Its usual folders are named as well: they can be meant without
    the way to them, and cannot be deleted themselves."""
    home = Path.home()
    names = [
        "Desktop",
        "Documents",
        "Downloads",
        "Music",
        "Pictures",
        "Videos",
        "Public",
        "Templates",
    ]
    return [home, *(home / name for name in names), home / "Desktop" / "Projekte"]


class Settings(BaseSettings):
    """Precedence: CGD_* environment variables, user TOML file, these defaults."""

    model_config = SettingsConfigDict(
        env_prefix="CGD_", env_nested_delimiter="__", frozen=True, extra="forbid"
    )

    assistant_name: str = "CGD"
    data_dir: Path = Field(default_factory=_default_data_dir)
    read_dirs: list[Path] = Field(default_factory=_default_dirs)
    # Where files may be created and changed, as far as they are inside `read_dirs`.
    write_dirs: list[Path] = Field(default_factory=_default_dirs)
    # The working directory, which may always be read and changed.
    write_dir: Path = Field(default_factory=lambda: Path.home() / "cgd-workspace")
    approval_timeout_s: float = Field(default=1800, gt=0)
    # After this, an approval request can only be permitted with a click, not by voice.
    voice_approval_s: float = Field(default=300, gt=0)
    searxng_url: str = "http://127.0.0.1:8888"
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3.5:27b"
    # Ollama reloads the model when this changes, so every request uses the same value.
    context_tokens: int = Field(default=32768, gt=0)
    # Above the first value, older turns are summarised until only the second value remains.
    summarise_above_tokens: int = Field(default=16000, gt=0)
    keep_recent_tokens: int = Field(default=6000, gt=0)
    summarise_after_idle_s: float = Field(default=5, ge=0)
    speech_language: str = "de"  # empty: recognised for every recording
    speak_answers: bool = False  # whether "Vorlesen" is already ticked when the page opens
    listen_for_name: bool = False  # whether listening for "Hey CGD" starts with the page
    question_pause_s: float = Field(default=2, ge=1, le=10)  # silence that ends a spoken question
    conversation_pause_s: float = Field(default=1.3, ge=1, le=10)  # same, in conversation mode
    # How long mouse and keyboard must be untouched before the assistant uses them.
    control_pause_s: float = Field(default=3, ge=2, le=30)
    # How long sensitive data stay open after the user has said so. 0: until the session ends.
    sensitive_minutes: float = Field(default=30, ge=0, le=480)
    port: int = Field(default=8765, ge=1024, le=65535)
    connect_timeout_s: float = 5
    first_token_timeout_s: float = 60
    token_gap_timeout_s: float = 30
    # Ollama sends a tool call only when it is complete, and a long file takes minutes to write.
    tool_call_timeout_s: float = 400
    profiles: dict[Profile, ProfileSettings] = Field(default_factory=_default_profiles)

    def profile(self, profile: Profile) -> ProfileSettings:
        return self.profiles.get(profile) or _default_profiles()[profile]

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, env_settings, TomlConfigSettingsSource(settings_cls, USER_CONFIG)
