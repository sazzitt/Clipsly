"""Tests for Font Discovery, Validation, and Fallback Resolution (Phase 18.4)."""

import pytest
from backend.app.services.subtitles.font_manager import FontManager, font_manager


class TestFontManager:
    """Tests for FontManager class and singleton instance."""

    def test_singleton_discovery_finds_fonts(self):
        fonts = font_manager.get_available_fonts()
        assert len(fonts) > 0
        families = [f.family.lower() for f in fonts]
        # Standard Windows fonts must be discovered
        assert "arial" in families or "segoe ui" in families

    def test_is_font_available(self):
        assert font_manager.is_font_available("Arial") is True
        assert font_manager.is_font_available("arial") is True
        assert font_manager.is_font_available("Segoe UI") is True
        assert font_manager.is_font_available("ThisFontDoesNotExistXYZ12345") is False
        assert font_manager.is_font_available("") is False
        assert font_manager.is_font_available(None) is False

    def test_resolve_font_with_fallback(self):
        # 1. Existing font returns itself without fallback
        resolved, is_fallback = font_manager.resolve_font_with_fallback("Arial")
        assert resolved.lower() == "arial"
        assert is_fallback is False

        # 2. Non-existent font falls back to fallback chain
        resolved_fb, is_fb = font_manager.resolve_font_with_fallback("SomeFakeFontName")
        assert is_fb is True
        assert resolved_fb.lower() in ["montserrat", "arial", "segoe ui", "tahoma", "sans-serif"]

    def test_validate_font(self):
        val_result = font_manager.validate_font("Arial")
        assert val_result.font_family == "Arial"
        assert val_result.is_available is True
        assert val_result.resolved_font.lower() == "arial"
        assert val_result.is_fallback is False

        val_fake = font_manager.validate_font("FictionalFontABC")
        assert val_fake.is_available is False
        assert val_fake.is_fallback is True
        assert val_fake.resolved_font != ""

    def test_cache_refresh(self):
        initial_count = len(font_manager.get_available_fonts())
        refreshed_count = font_manager.refresh_font_cache()
        assert refreshed_count > 0

    def test_no_filesystem_paths_in_font_metadata(self):
        fonts = font_manager.get_available_fonts()
        for f in fonts:
            assert "\\" not in f.family
            assert "/" not in f.family
            assert not f.family.endswith(".ttf")
            assert not f.family.endswith(".otf")
