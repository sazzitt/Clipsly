"""Subtitle Styling Presets Catalog and Resolution Engine.

Defines six distinct, professionally designed visual presets optimized for
1080x1920 9:16 vertical video production:
1. MINIMAL: Clean, unobtrusive white text with subtle black outline.
2. MODERN: Contemporary typography with golden highlight accents.
3. BOLD: High-impact, punchy punchy captions with thick stroke for maximum visibility.
4. KARAOKE_AMBER: Dynamic word-by-word karaoke sweep glowing with warm amber highlights.
5. PODCAST: Refined conversational typography suited for interviews and long-form audio.
6. CINEMATIC: Letterbox cinematic subtitle style with wider character tracking and elegant framing.

Guarantees:
- Built-in presets are immutable.
- Custom user overrides are isolated and can be cleanly reset.
- Resolution cleanly merges preset defaults with validated overrides.
"""

from copy import deepcopy
import json
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field

from backend.app.services.subtitles.style_validator import (
    ass_to_web_hex_color,
    validate_custom_overrides,
    web_hex_to_ass_color,
)


class SubtitlePreset(BaseModel):
    """Immutable configuration model for a subtitle visual preset."""
    id: str = Field(..., description="Canonical preset identifier (uppercase)")
    name: str = Field(..., description="Human-readable preset name")
    description: str = Field(..., description="Editorial style description")
    font_family: str = Field(..., description="Default font family")
    font_size: int = Field(..., ge=16, le=160, description="Font size in pt/px for 1080x1920 canvas")
    is_bold: bool = Field(True, description="Whether text is bold")
    is_italic: bool = Field(False, description="Whether text is italic")
    primary_color: str = Field(..., description="ASS color &HAABBGGRR for spoken text")
    secondary_color: str = Field(..., description="ASS color &HAABBGGRR for pre-karaoke / accent")
    outline_color: str = Field(..., description="ASS color &HAABBGGRR for stroke")
    back_color: str = Field(..., description="ASS color &HAABBGGRR for drop shadow")
    outline_width: float = Field(..., ge=0.0, le=15.0, description="Stroke outline width in px")
    shadow_depth: float = Field(..., ge=0.0, le=15.0, description="Drop shadow offset in px")
    alignment: int = Field(2, ge=1, le=9, description="ASS numpad alignment (2 = Bottom-Center)")
    margin_l: int = Field(100, ge=0, le=400, description="Left margin px")
    margin_r: int = Field(100, ge=0, le=400, description="Right margin px")
    margin_v: int = Field(360, ge=0, le=800, description="Vertical margin px from bottom")
    spacing: float = Field(1.5, ge=-5.0, le=20.0, description="Letter spacing px")
    border_style: int = Field(1, description="1 = Outline+Shadow, 3 = Opaque Box")
    karaoke_mode: str = Field("kf", description="'none', 'k', or 'kf'")

    def to_api_dict(self) -> Dict[str, Any]:
        """Serializes preset to JSON-friendly dictionary including web hex colors."""
        d = self.model_dump()
        d["primary_color_hex"] = ass_to_web_hex_color(self.primary_color)
        d["secondary_color_hex"] = ass_to_web_hex_color(self.secondary_color)
        d["outline_color_hex"] = ass_to_web_hex_color(self.outline_color)
        d["back_color_hex"] = ass_to_web_hex_color(self.back_color)
        return d


# 1. MINIMAL: Clean, unobtrusive white text with subtle black outline
PRESET_MINIMAL = SubtitlePreset(
    id="MINIMAL",
    name="Minimal",
    description="Clean, unobtrusive captions with subtle outline for maximum clarity.",
    font_family="Arial",
    font_size=68,
    is_bold=False,
    is_italic=False,
    primary_color="&H00FFFFFF",     # White
    secondary_color="&H00E0E0E0",   # Soft silver
    outline_color="&H00000000",     # Black
    back_color="&H80000000",        # 50% semi-transparent shadow
    outline_width=2.0,
    shadow_depth=0.0,
    alignment=2,
    margin_l=100,
    margin_r=100,
    margin_v=280,
    spacing=1.0,
    border_style=1,
    karaoke_mode="none",
)

# 2. MODERN: Contemporary typography with golden highlight accents
PRESET_MODERN = SubtitlePreset(
    id="MODERN",
    name="Modern",
    description="Crisp contemporary styling with golden highlight accents.",
    font_family="Montserrat",
    font_size=76,
    is_bold=True,
    is_italic=False,
    primary_color="&H00FFFFFF",     # White
    secondary_color="&H0000D7FF",   # Amber / Gold accent (#FFD700)
    outline_color="&H00000000",     # Black
    back_color="&H80000000",
    outline_width=4.0,
    shadow_depth=2.0,
    alignment=2,
    margin_l=100,
    margin_r=100,
    margin_v=320,
    spacing=1.5,
    border_style=1,
    karaoke_mode="kf",
)

# 3. BOLD: High-impact, punchy punchy captions with thick stroke for maximum visibility
PRESET_BOLD = SubtitlePreset(
    id="BOLD",
    name="Bold",
    description="High-impact, punchy punchy captions with thick stroke for maximum visibility.",
    font_family="Impact",
    font_size=92,
    is_bold=True,
    is_italic=False,
    primary_color="&H0000FFFF",     # Bright Yellow (#FFFF00)
    secondary_color="&H00FFFFFF",   # White (#FFFFFF)
    outline_color="&H00000000",     # Black
    back_color="&H99000000",        # 60% black shadow
    outline_width=8.0,
    shadow_depth=4.0,
    alignment=2,
    margin_l=80,
    margin_r=80,
    margin_v=360,
    spacing=2.0,
    border_style=1,
    karaoke_mode="kf",
)

# 4. KARAOKE_AMBER: Dynamic word-by-word karaoke sweep glowing with warm amber highlights
PRESET_KARAOKE_AMBER = SubtitlePreset(
    id="KARAOKE_AMBER",
    name="Karaoke Amber",
    description="Dynamic word-by-word karaoke sweep glowing with warm amber highlights.",
    font_family="Montserrat",
    font_size=84,
    is_bold=True,
    is_italic=False,
    primary_color="&H00FFFFFF",     # White spoken
    secondary_color="&H0000D7FF",   # Warm Amber target (#FFD700)
    outline_color="&H00000000",     # Black
    back_color="&H80000000",        # 50% black shadow
    outline_width=6.0,
    shadow_depth=3.0,
    alignment=2,
    margin_l=90,
    margin_r=90,
    margin_v=380,
    spacing=2.0,
    border_style=1,
    karaoke_mode="kf",
)

# 5. PODCAST: Refined conversational typography suited for interviews and long-form audio
PRESET_PODCAST = SubtitlePreset(
    id="PODCAST",
    name="Podcast",
    description="Refined conversational typography suited for interviews, storytelling, and long-form audio clips.",
    font_family="Roboto",
    font_size=72,
    is_bold=True,
    is_italic=False,
    primary_color="&H00F5F5F5",     # Off-white (#F5F5F5)
    secondary_color="&H00FFC000",   # Soft cyan/gold accent
    outline_color="&H001A1A1A",     # Charcoal black
    back_color="&H80000000",
    outline_width=3.5,
    shadow_depth=2.0,
    alignment=2,
    margin_l=110,
    margin_r=110,
    margin_v=300,
    spacing=1.0,
    border_style=1,
    karaoke_mode="k",
)

# 6. CINEMATIC: Letterbox cinematic subtitle style with wider character tracking and elegant framing
PRESET_CINEMATIC = SubtitlePreset(
    id="CINEMATIC",
    name="Cinematic",
    description="Letterbox cinematic subtitle style with wider character tracking and elegant framing.",
    font_family="Georgia",
    font_size=64,
    is_bold=False,
    is_italic=False,
    primary_color="&H00EEEEEE",     # Subtle soft white (#EEEEEE)
    secondary_color="&H00D0D0D0",   # Muted grey
    outline_color="&H00000000",     # Black
    back_color="&HA0000000",        # Subdued drop shadow
    outline_width=2.5,
    shadow_depth=2.0,
    alignment=2,
    margin_l=120,
    margin_r=120,
    margin_v=240,
    spacing=3.0,
    border_style=1,
    karaoke_mode="none",
)

BUILTIN_PRESETS: Dict[str, SubtitlePreset] = {
    "MINIMAL": PRESET_MINIMAL,
    "MODERN": PRESET_MODERN,
    "BOLD": PRESET_BOLD,
    "KARAOKE_AMBER": PRESET_KARAOKE_AMBER,
    "PODCAST": PRESET_PODCAST,
    "CINEMATIC": PRESET_CINEMATIC,
}

DEFAULT_PRESET_ID = "KARAOKE_AMBER"


def list_presets() -> List[SubtitlePreset]:
    """Returns all available built-in subtitle presets in canonical order."""
    return [
        PRESET_MINIMAL,
        PRESET_MODERN,
        PRESET_BOLD,
        PRESET_KARAOKE_AMBER,
        PRESET_PODCAST,
        PRESET_CINEMATIC,
    ]


def get_preset(preset_id: str) -> Optional[SubtitlePreset]:
    """Retrieves a built-in preset by its identifier (case-insensitive)."""
    if not preset_id:
        return None
    key = preset_id.strip().upper()
    preset = BUILTIN_PRESETS.get(key)
    if preset:
        return deepcopy(preset)
    return None


def resolve_style(
    preset_name: Optional[str] = None,
    custom_overrides: Optional[Union[Dict[str, Any], str]] = None,
) -> SubtitlePreset:
    """Resolves effective subtitle style by merging preset defaults with validated custom overrides.

    Guarantees:
    - Never mutates the built-in preset catalogs.
    - If preset_name is null/empty or unrecognized, falls back to DEFAULT_PRESET_ID (KARAOKE_AMBER).
    - If custom_overrides is a JSON string, it is parsed safely.
    - Custom overrides are strictly validated with bounds checking before being applied.
    """
    key = (preset_name or DEFAULT_PRESET_ID).strip().upper()
    base_preset = BUILTIN_PRESETS.get(key)
    if not base_preset:
        base_preset = BUILTIN_PRESETS[DEFAULT_PRESET_ID]

    # Create isolated copy of base preset
    resolved_dict = base_preset.model_dump()

    # Parse overrides if string
    overrides_dict: Optional[Dict[str, Any]] = None
    if isinstance(custom_overrides, str) and custom_overrides.strip():
        try:
            overrides_dict = json.loads(custom_overrides)
        except Exception:
            overrides_dict = None
    elif isinstance(custom_overrides, dict):
        overrides_dict = custom_overrides

    # Apply validated overrides
    if overrides_dict:
        validated_overrides = validate_custom_overrides(overrides_dict)
        resolved_dict.update(validated_overrides)

    return SubtitlePreset(**resolved_dict)
