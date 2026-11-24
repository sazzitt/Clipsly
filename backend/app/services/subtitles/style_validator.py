"""Subtitle Style Validator and Color Conversion Utilities.

Validates subtitle styling properties against visual safety bounds for
1080x1920 vertical video production and handles bidirectional color conversion
between standard web hex formats (#RRGGBB, #RRGGBBAA) and ASS v4.00+ (&HAABBGGRR).
"""

import re
from typing import Any, Dict, Optional, Tuple
from pydantic import BaseModel, Field, field_validator


class SubtitleStyleValidationError(ValueError):
    """Raised when subtitle style attributes fail validation or bounds checking."""
    pass


# Strict regex patterns for color formats
WEB_HEX_RGB_PATTERN = re.compile(r"^#([0-9a-fA-F]{3})$")
WEB_HEX_RRGGBB_PATTERN = re.compile(r"^#([0-9a-fA-F]{6})$")
WEB_HEX_RRGGBBAA_PATTERN = re.compile(r"^#([0-9a-fA-F]{8})$")
ASS_COLOR_FULL_PATTERN = re.compile(r"^&[hH]([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$")
ASS_COLOR_SHORT_PATTERN = re.compile(r"^&[hH]([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$")

# Permitted alignment codes (ASS numpad standard 1-9)
VALID_ALIGNMENTS = {1, 2, 3, 4, 5, 6, 7, 8, 9}

# Permitted karaoke modes
VALID_KARAOKE_MODES = {"none", "k", "kf"}

# Permitted border styles
VALID_BORDER_STYLES = {1, 3}  # 1 = Outline + Drop Shadow, 3 = Opaque Box


def web_hex_to_ass_color(color: str) -> str:
    """Converts a web hex color (#RGB, #RRGGBB, or #RRGGBBAA) to ASS &HAABBGGRR format.

    Note on ASS Alpha:
    - Web opacity: 00 = fully transparent, FF = fully opaque.
    - ASS transparency: 00 = fully opaque, FF = fully transparent.
    - Thus: ass_alpha = 255 - web_alpha.

    If color is already in valid ASS &HAABBGGRR or &HBBGGRR format, normalizes to &HAABBGGRR.
    """
    if not color or not isinstance(color, str):
        raise SubtitleStyleValidationError("Color value must be a non-empty string.")

    s = color.strip()

    # Case 1: Already ASS format &HAABBGGRR
    m_ass_full = ASS_COLOR_FULL_PATTERN.match(s)
    if m_ass_full:
        return f"&H{m_ass_full.group(1).upper()}{m_ass_full.group(2).upper()}{m_ass_full.group(3).upper()}{m_ass_full.group(4).upper()}"

    # Case 2: Short ASS format &HBBGGRR (default opaque alpha 00)
    m_ass_short = ASS_COLOR_SHORT_PATTERN.match(s)
    if m_ass_short:
        return f"&H00{m_ass_short.group(1).upper()}{m_ass_short.group(2).upper()}{m_ass_short.group(3).upper()}"

    # Case 3: Web #RGB
    m_rgb = WEB_HEX_RGB_PATTERN.match(s)
    if m_rgb:
        hex_str = m_rgb.group(1)
        r = hex_str[0] * 2
        g = hex_str[1] * 2
        b = hex_str[2] * 2
        return f"&H00{b.upper()}{g.upper()}{r.upper()}"

    # Case 4: Web #RRGGBB
    m_rrggbb = WEB_HEX_RRGGBB_PATTERN.match(s)
    if m_rrggbb:
        hex_str = m_rrggbb.group(1)
        r = hex_str[0:2]
        g = hex_str[2:4]
        b = hex_str[4:6]
        return f"&H00{b.upper()}{g.upper()}{r.upper()}"

    # Case 5: Web #RRGGBBAA
    m_rgba = WEB_HEX_RRGGBBAA_PATTERN.match(s)
    if m_rgba:
        hex_str = m_rgba.group(1)
        r = hex_str[0:2]
        g = hex_str[2:4]
        b = hex_str[4:6]
        web_alpha = int(hex_str[6:8], 16)
        # Invert opacity to transparency
        ass_alpha = 255 - web_alpha
        return f"&H{ass_alpha:02X}{b.upper()}{g.upper()}{r.upper()}"

    raise SubtitleStyleValidationError(
        f"Invalid color format '{color}'. Expected '#RRGGBB', '#RRGGBBAA', '#RGB', or '&HAABBGGRR'."
    )


def ass_to_web_hex_color(ass_color: str) -> str:
    """Converts an ASS color (&HAABBGGRR or &HBBGGRR) to standard web hex format (#RRGGBB or #RRGGBBAA).

    If alpha is fully opaque (00 in ASS), outputs #RRGGBB.
    If alpha has partial transparency, outputs #RRGGBBAA.
    """
    if not ass_color or not isinstance(ass_color, str):
        raise SubtitleStyleValidationError("ASS color must be a non-empty string.")

    s = ass_color.strip()
    m_full = ASS_COLOR_FULL_PATTERN.match(s)
    if m_full:
        ass_alpha_hex = m_full.group(1)
        b = m_full.group(2)
        g = m_full.group(3)
        r = m_full.group(4)
        ass_alpha = int(ass_alpha_hex, 16)
        web_alpha = 255 - ass_alpha

        if web_alpha == 255:
            return f"#{r.upper()}{g.upper()}{b.upper()}"
        return f"#{r.upper()}{g.upper()}{b.upper()}{web_alpha:02X}"

    m_short = ASS_COLOR_SHORT_PATTERN.match(s)
    if m_short:
        b = m_short.group(1)
        g = m_short.group(2)
        r = m_short.group(3)
        return f"#{r.upper()}{g.upper()}{b.upper()}"

    raise SubtitleStyleValidationError(f"Invalid ASS color format '{ass_color}'.")


class SubtitleStyleOverrideSchema(BaseModel):
    """Schema validating partial or full custom subtitle style overrides."""
    font_family: Optional[str] = Field(None, min_length=1, max_length=100)
    font_size: Optional[int] = Field(None, ge=16, le=160)
    is_bold: Optional[bool] = None
    is_italic: Optional[bool] = None
    primary_color: Optional[str] = None
    secondary_color: Optional[str] = None
    outline_color: Optional[str] = None
    back_color: Optional[str] = None
    outline_width: Optional[float] = Field(None, ge=0.0, le=15.0)
    shadow_depth: Optional[float] = Field(None, ge=0.0, le=15.0)
    alignment: Optional[int] = Field(None, ge=1, le=9)
    margin_l: Optional[int] = Field(None, ge=0, le=400)
    margin_r: Optional[int] = Field(None, ge=0, le=400)
    margin_v: Optional[int] = Field(None, ge=0, le=800)
    spacing: Optional[float] = Field(None, ge=-5.0, le=20.0)
    border_style: Optional[int] = None
    karaoke_mode: Optional[str] = None

    @field_validator("primary_color", "secondary_color", "outline_color", "back_color")
    @classmethod
    def validate_and_normalize_color(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return web_hex_to_ass_color(v)

    @field_validator("border_style")
    @classmethod
    def validate_border_style(cls, v: Optional[int]) -> Optional[int]:
        if v is None:
            return None
        if v not in VALID_BORDER_STYLES:
            raise SubtitleStyleValidationError(f"border_style must be 1 or 3, got {v}")
        return v

    @field_validator("karaoke_mode")
    @classmethod
    def validate_karaoke_mode(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        mode = v.strip().lower()
        if mode not in VALID_KARAOKE_MODES:
            raise SubtitleStyleValidationError(
                f"karaoke_mode must be one of {VALID_KARAOKE_MODES}, got '{v}'"
            )
        return mode


ALLOWED_OVERRIDE_KEYS = {
    "font_family",
    "font_size",
    "is_bold",
    "is_italic",
    "primary_color",
    "secondary_color",
    "outline_color",
    "back_color",
    "outline_width",
    "shadow_depth",
    "alignment",
    "margin_l",
    "margin_r",
    "margin_v",
    "spacing",
    "border_style",
    "karaoke_mode",
}


def validate_custom_overrides(overrides: Dict[str, Any]) -> Dict[str, Any]:
    """Validates a dictionary of custom style overrides against safety bounds.

    Returns:
        Normalized dictionary with converted colors in ASS &HAABBGGRR format.

    Raises:
        SubtitleStyleValidationError: If invalid keys, out-of-range values, or malformed colors are supplied.
    """
    if not isinstance(overrides, dict):
        raise SubtitleStyleValidationError("Custom overrides must be a dictionary.")

    unknown_keys = set(overrides.keys()) - ALLOWED_OVERRIDE_KEYS
    if unknown_keys:
        raise SubtitleStyleValidationError(
            f"Disallowed override properties: {sorted(list(unknown_keys))}. Allowed keys: {sorted(list(ALLOWED_OVERRIDE_KEYS))}"
        )

    try:
        validated = SubtitleStyleOverrideSchema(**overrides)
        # Exclude unset fields so only provided overrides are returned
        return validated.model_dump(exclude_unset=True)
    except Exception as e:
        raise SubtitleStyleValidationError(f"Invalid style override values: {e}") from e
