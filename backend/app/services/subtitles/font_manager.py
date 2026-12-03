"""Windows Font Discovery, Validation, and Fallback Management.

Provides local-first, zero-dependency, CPU-only font discovery on Windows 11.
Maintains a thread-safe in-memory cache of installed fonts and implements a
deterministic fallback chain for libass subtitle compilation:
    requested_font -> Montserrat -> Arial -> Segoe UI -> sans-serif

Security:
- Never exposes host filesystem paths or user profile directories to API clients.
- Sanitizes and validates all font family inputs.
"""

import logging
import os
import sys
import threading
from typing import Dict, List, Optional, Set, Tuple
from pydantic import BaseModel, Field

logger = logging.getLogger("clipsly.subtitles.font_manager")

# Standard Fallback Chain for Windows / libass (Latin + Devanagari support)
DEFAULT_FALLBACK_CHAIN = [
    "Montserrat",
    "Arial",
    "Segoe UI",
    "Nirmala UI",
    "Tahoma",
    "DejaVu Sans",
    "sans-serif",
]

# Preferred fallback chain when rendering Devanagari (Hindi / mixed Hindi-English) subtitles
DEVANAGARI_FALLBACK_CHAIN = [
    "Nirmala UI",
    "Noto Sans Devanagari",
    "Mangal",
    "Kokila",
    "Aparajita",
    "Arial Unicode MS",
    "DejaVu Sans",
    "FreeSans",
]

DEVANAGARI_CAPABLE_FONTS = {
    "nirmala ui",
    "nirmala ui bold",
    "nirmala text",
    "noto sans devanagari",
    "mangal",
    "kokila",
    "aparajita",
    "utsaah",
    "arial unicode ms",
    "freesans",
    "dejavu sans",
}

# Standard curated web-safe / system fonts to present to user in UI
CURATED_SUBTITLE_FONTS = [
    "Montserrat",
    "Arial",
    "Segoe UI",
    "Nirmala UI",
    "Impact",
    "Roboto",
    "Georgia",
    "Trebuchet MS",
    "Verdana",
    "Tahoma",
    "Courier New",
    "Noto Sans Devanagari",
    "Mangal",
]


class FontMetadata(BaseModel):
    """Sanitized metadata representation of an available font."""
    family: str = Field(..., description="Clean font family name (e.g. Arial, Segoe UI)")
    is_available: bool = Field(True, description="Whether the font is physically installed")
    category: str = Field("system", description="Font category: 'system', 'user', or 'curated'")


class FontValidationResult(BaseModel):
    """Result of validating a requested font family."""
    font_family: str
    is_available: bool
    resolved_font: str
    is_fallback: bool
    fallback_chain: List[str]


class FontManager:
    """Thread-safe font manager providing cached system font discovery and resolution."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._installed_fonts: Dict[str, str] = {}  # lowercase_name -> original_name
        self._initialized: bool = False

    def _discover_fonts_windows(self) -> Dict[str, str]:
        """Discovers fonts from Windows Registry and Fonts directory."""
        fonts: Dict[str, str] = {}

        # 1. Inspect Windows Registry (HKLM and HKCU)
        try:
            import winreg

            for root_key in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(
                        root_key, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
                    ) as k:
                        num_values = winreg.QueryInfoKey(k)[1]
                        for i in range(num_values):
                            val_name, _, _ = winreg.EnumValue(k, i)
                            # Strip format suffixes like ' (TrueType)' and split .ttc multi-face '&' entries
                            clean_name = val_name.split(" (")[0].strip()
                            for sub_name in clean_name.split(" & "):
                                trimmed = sub_name.strip()
                                if trimmed and trimmed.lower() not in fonts:
                                    fonts[trimmed.lower()] = trimmed
                except OSError:
                    pass
        except ImportError:
            pass

        # 2. Inspect Windows Fonts directory file names as secondary source
        windir = os.environ.get("WINDIR", r"C:\Windows")
        fonts_dir = os.path.join(windir, "Fonts")
        if os.path.isdir(fonts_dir):
            try:
                for entry in os.scandir(fonts_dir):
                    if entry.is_file() and entry.name.lower().endswith((".ttf", ".otf", ".ttc")):
                        # Remove extension and clean up
                        base_name = os.path.splitext(entry.name)[0]
                        clean_base = base_name.replace("-", " ").replace("_", " ").strip()
                        if clean_base and clean_base.lower() not in fonts:
                            fonts[clean_base.lower()] = clean_base
            except OSError:
                pass

        return fonts

    def _discover_fonts_generic(self) -> Dict[str, str]:
        """Fallback discovery for non-Windows (Linux CI or containers)."""
        fonts: Dict[str, str] = {
            "arial": "Arial",
            "segoe ui": "Segoe UI",
            "dejavu sans": "DejaVu Sans",
            "liberation sans": "Liberation Sans",
            "freesans": "FreeSans",
            "impact": "Impact",
            "georgia": "Georgia",
        }
        for font_dir in ("/usr/share/fonts", "/usr/local/share/fonts"):
            if os.path.isdir(font_dir):
                for root, _, files in os.walk(font_dir):
                    for f in files:
                        if f.lower().endswith((".ttf", ".otf")):
                            name = os.path.splitext(f)[0].replace("-", " ").strip()
                            if name:
                                fonts[name.lower()] = name
        return fonts

    def _ensure_initialized(self) -> None:
        """Loads system fonts into cache if not already loaded."""
        if not self._initialized:
            with self._lock:
                if not self._initialized:
                    if sys.platform == "win32":
                        self._installed_fonts = self._discover_fonts_windows()
                    else:
                        self._installed_fonts = self._discover_fonts_generic()
                    self._initialized = True
                    logger.info(
                        "FontManager initialized: %d fonts discovered.",
                        len(self._installed_fonts),
                    )

    def refresh_font_cache(self) -> int:
        """Forces an in-memory refresh of the font cache."""
        with self._lock:
            if sys.platform == "win32":
                self._installed_fonts = self._discover_fonts_windows()
            else:
                self._installed_fonts = self._discover_fonts_generic()
            self._initialized = True
            count = len(self._installed_fonts)
            logger.info("FontManager cache refreshed: %d fonts discovered.", count)
            return count

    def is_font_available(self, font_family: str) -> bool:
        """Checks if a font family is installed (case-insensitive)."""
        if not font_family or not font_family.strip():
            return False
        self._ensure_initialized()
        clean = font_family.strip().lower()
        return clean in self._installed_fonts

    def resolve_font_with_fallback(
        self,
        font_family: Optional[str] = None,
        custom_fallbacks: Optional[List[str]] = None,
    ) -> Tuple[str, bool]:
        """Resolves font family to an available font using the fallback chain.

        Returns:
            Tuple of (resolved_font_family_name, is_fallback_applied)
        """
        self._ensure_initialized()

        # If requested font is installed, return it directly
        if font_family and font_family.strip():
            clean = font_family.strip()
            if clean.lower() in self._installed_fonts:
                return (self._installed_fonts[clean.lower()], False)

        # Walk fallback chain
        chain = (custom_fallbacks or []) + DEFAULT_FALLBACK_CHAIN
        for candidate in chain:
            candidate_clean = candidate.strip()
            if candidate_clean.lower() in self._installed_fonts:
                return (self._installed_fonts[candidate_clean.lower()], True)

        # Final ultra-safe universal default
        return ("Arial", True)

    def resolve_font_for_text(
        self,
        font_family: Optional[str] = None,
        sample_text: str = "",
    ) -> Tuple[str, bool]:
        """Resolves a font family compatible with the Unicode scripts used in sample_text.

        If sample_text contains Devanagari glyphs (U+0900..U+097F) and the requested font
        does not cover Devanagari (e.g. Impact/Montserrat/Arial), switches to the first
        available Devanagari-capable font (e.g. Nirmala UI) to prevent tofu boxes in libass.
        """
        self._ensure_initialized()
        has_dev = any("\u0900" <= ch <= "\u097f" for ch in (sample_text or ""))
        if not has_dev:
            return self.resolve_font_with_fallback(font_family)

        if font_family and font_family.strip():
            clean = font_family.strip().lower()
            if clean in DEVANAGARI_CAPABLE_FONTS and clean in self._installed_fonts:
                return (self._installed_fonts[clean], False)

        for candidate in DEVANAGARI_FALLBACK_CHAIN:
            c_low = candidate.lower()
            if c_low in self._installed_fonts:
                return (self._installed_fonts[c_low], True)

        return ("Nirmala UI", True)

    def validate_font(self, font_family: str) -> FontValidationResult:
        """Validates a font family and returns its fallback resolution."""
        is_available = self.is_font_available(font_family)
        resolved_font, is_fallback = self.resolve_font_with_fallback(font_family)
        return FontValidationResult(
            font_family=font_family.strip() if font_family else "",
            is_available=is_available,
            resolved_font=resolved_font,
            is_fallback=is_fallback,
            fallback_chain=DEFAULT_FALLBACK_CHAIN,
        )

    def get_available_fonts(self) -> List[FontMetadata]:
        """Returns sanitized metadata for available fonts."""
        self._ensure_initialized()

        result: List[FontMetadata] = []
        seen_families: Set[str] = set()

        # First add curated subtitle fonts with their installation status
        for font in CURATED_SUBTITLE_FONTS:
            is_avail = font.lower() in self._installed_fonts
            result.append(
                FontMetadata(
                    family=font,
                    is_available=is_avail,
                    category="curated",
                )
            )
            seen_families.add(font.lower())

        # Then add remaining installed fonts sorted alphabetically
        sorted_installed = sorted(
            self._installed_fonts.values(),
            key=lambda x: x.lower(),
        )
        for font in sorted_installed:
            if font.lower() not in seen_families:
                result.append(
                    FontMetadata(
                        family=font,
                        is_available=True,
                        category="system",
                    )
                )
                seen_families.add(font.lower())

        return result


# Singleton instance
font_manager = FontManager()
