"""App-wide settings (key → JSON value): default model, image pipeline,
content controls."""

from fastapi import APIRouter
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, SessionLocal


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[object] = mapped_column(JSON, nullable=True)


async def get_setting(key: str, default=None):
    async with SessionLocal() as s:
        row = await s.get(AppSetting, key)
        return row.value if row is not None and row.value is not None else default


async def set_setting(key: str, value) -> None:
    async with SessionLocal() as s:
        row = await s.get(AppSetting, key)
        if row is None:
            s.add(AppSetting(key=key, value=value))
        else:
            row.value = value
        await s.commit()


DEFAULT_STYLE = "painterly digital fantasy illustration, rich detail, dramatic cinematic lighting"

# Legacy fields remain on the wire for old clients, but no longer gate adult
# content or hide images.
CONTENT_POLICY = {"adult_mode": True, "blur_explicit": False, "blur_adult_thumbs": False}

DEFAULTS = {
    "default_model": "",
    # images
    "comfy_url": "http://127.0.0.1:8188",
    "comfy_dir": "",
    "image_steps": 25,
    "image_style": DEFAULT_STYLE,
    # content
    **CONTENT_POLICY,
    "adult_confirmed_at": None,
    # backups
    "backups_enabled": True,
    "backup_interval_hours": 6,
    "backup_keep": 10,
    # Discover's online consent and listing preference are independent.
    "discover_online": False,
    "discover_adult_listings": False,
    "discover_providers": ["chub", "risu"],
    "discover_max_mb": 25,
    # narrator reasoning: auto = fast turns, reasoning only for complex Ask/memory work
    "thinking_mode": "auto",
    # optional second voice preset key; "" keeps the original Elder Storyteller
    "voice_preset": "elder",
}


class SettingsOut(BaseModel):
    default_model: str = ""
    comfy_url: str = DEFAULTS["comfy_url"]
    comfy_dir: str = DEFAULTS["comfy_dir"]
    image_steps: int = 25
    image_style: str = DEFAULT_STYLE
    adult_mode: bool = True
    adult_confirmed_at: str | None = None
    blur_explicit: bool = False
    backups_enabled: bool = True
    backup_interval_hours: float = 6
    backup_keep: int = 10
    discover_online: bool = False
    discover_adult_listings: bool = False
    discover_providers: list[str] = ["chub", "risu"]
    discover_max_mb: int = 25
    blur_adult_thumbs: bool = False
    thinking_mode: Literal["auto", "on", "off"] = "auto"
    voice_preset: str = "elder"


class SettingsIn(BaseModel):
    default_model: str | None = None
    comfy_url: str | None = None
    comfy_dir: str | None = None
    image_steps: int | None = Field(default=None, ge=4, le=60)
    image_style: str | None = None
    adult_mode: bool | None = None
    confirm_adult: bool = False  # accepted for legacy clients; no confirmation gate
    blur_explicit: bool | None = None
    backups_enabled: bool | None = None
    backup_interval_hours: float | None = Field(default=None, ge=0.5, le=168)
    backup_keep: int | None = Field(default=None, ge=1, le=100)
    discover_online: bool | None = None
    discover_adult_listings: bool | None = Field(default=None, strict=True)
    discover_providers: list[str] | None = None
    discover_max_mb: int | None = Field(default=None, ge=1, le=200)
    blur_adult_thumbs: bool | None = None
    thinking_mode: Literal["auto", "on", "off"] | None = None
    voice_preset: str | None = Field(default=None, pattern="^[a-z]{1,20}$")


async def all_settings() -> SettingsOut:
    data = {k: await get_setting(k, v) for k, v in DEFAULTS.items()}
    data["discover_adult_listings"] = data["discover_adult_listings"] is True
    return SettingsOut(**{**data, **CONTENT_POLICY})


router = APIRouter()


@router.get("/settings", response_model=SettingsOut)
async def read_settings():
    return await all_settings()


@router.put("/settings", response_model=SettingsOut)
async def write_settings(body: SettingsIn):
    data = body.model_dump(exclude_unset=True, exclude={"confirm_adult"})
    for k, v in data.items():
        v = CONTENT_POLICY.get(k, v)  # normalize explicit legacy writes only
        if v is None:
            continue
        await set_setting(k, v.strip() if isinstance(v, str) else v)
    return await all_settings()
