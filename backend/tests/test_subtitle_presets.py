"""Tests for Subtitle Presets, Style Validator, and Color Conversions (Phase 18.4)."""

import pytest

from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.services.subtitles.ass_generator import generate_ass_document
from backend.app.services.subtitles.presets import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET_ID,
    SubtitlePreset,
    get_preset,
    list_presets,
    resolve_style,
)
from backend.app.services.subtitles.style_validator import (
    SubtitleStyleValidationError,
    ass_to_web_hex_color,
    validate_custom_overrides,
    web_hex_to_ass_color,
)


class TestColorConversions:
    """Tests for web hex <-> ASS color conversions."""

    def test_web_hex_to_ass_opaque_rrggbb(self):
        # White
        assert web_hex_to_ass_color("#FFFFFF") == "&H00FFFFFF"
        # Black
        assert web_hex_to_ass_color("#000000") == "&H00000000"
        # Pure Red #FF0000 -> ASS &H000000FF (Blue=00, Green=00, Red=FF)
        assert web_hex_to_ass_color("#FF0000") == "&H000000FF"
        # Pure Green #00FF00 -> ASS &H0000FF00 (Blue=00, Green=FF, Red=00)
        assert web_hex_to_ass_color("#00FF00") == "&H0000FF00"
        # Pure Blue #0000FF -> ASS &H00FF0000 (Blue=FF, Green=00, Red=00)
        assert web_hex_to_ass_color("#0000FF") == "&H00FF0000"
        # Amber #FFD700 -> ASS &H0000D7FF (Blue=00, Green=D7, Red=FF)
        assert web_hex_to_ass_color("#FFD700") == "&H0000D7FF"

    def test_web_hex_to_ass_short_rgb(self):
        # #FFF -> #FFFFFF -> &H00FFFFFF
        assert web_hex_to_ass_color("#FFF") == "&H00FFFFFF"
        # #000 -> #000000 -> &H00000000
        assert web_hex_to_ass_color("#000") == "&H00000000"
        # #F00 -> #FF0000 -> &H000000FF
        assert web_hex_to_ass_color("#F00") == "&H000000FF"

    def test_web_hex_to_ass_with_alpha(self):
        # #00000080 -> 50% opacity (128) -> ASS alpha = 255 - 128 = 127 = 0x7F
        assert web_hex_to_ass_color("#00000080") == "&H7F000000"
        # #FFFFFF00 -> fully transparent (0) -> ASS alpha = 255 - 0 = 255 = 0xFF
        assert web_hex_to_ass_color("#FFFFFF00") == "&HFFFFFFFF"
        # #FFFFFF80 -> ASS alpha = 0x7F
        assert web_hex_to_ass_color("#FFFFFF80") == "&H7FFFFFFF"

    def test_ass_passthrough_and_normalization(self):
        assert web_hex_to_ass_color("&H00FFFFFF") == "&H00FFFFFF"
        assert web_hex_to_ass_color("&H80000000") == "&H80000000"
        # Lowercase normalized to uppercase
        assert web_hex_to_ass_color("&h00ffffff") == "&H00FFFFFF"

    def test_ass_to_web_hex_opaque(self):
        assert ass_to_web_hex_color("&H00FFFFFF") == "#FFFFFF"
        assert ass_to_web_hex_color("&H00000000") == "#000000"
        assert ass_to_web_hex_color("&H0000D7FF") == "#FFD700"
        assert ass_to_web_hex_color("&H0000FFFF") == "#FFFF00"

    def test_ass_to_web_hex_transparent(self):
        # ASS alpha 0x80 (128) -> web alpha 255 - 128 = 127 = 0x7F
        web_col = ass_to_web_hex_color("&H80000000")
        assert web_col.startswith("#000000")

    def test_invalid_color_raises_error(self):
        with pytest.raises(SubtitleStyleValidationError):
            web_hex_to_ass_color("not-a-color")
        with pytest.raises(SubtitleStyleValidationError):
            web_hex_to_ass_color("#ZZZZZZ")
        with pytest.raises(SubtitleStyleValidationError):
            web_hex_to_ass_color("")


class TestBuiltinPresets:
    """Tests for the six built-in presets and catalog retrieval."""

    def test_all_six_presets_defined(self):
        presets = list_presets()
        assert len(presets) == 6
        preset_ids = [p.id for p in presets]
        assert "MINIMAL" in preset_ids
        assert "MODERN" in preset_ids
        assert "BOLD" in preset_ids
        assert "KARAOKE_AMBER" in preset_ids
        assert "PODCAST" in preset_ids
        assert "CINEMATIC" in preset_ids

    def test_get_preset_case_insensitive(self):
        p1 = get_preset("minimal")
        assert p1 is not None
        assert p1.id == "MINIMAL"

        p2 = get_preset("MODERN")
        assert p2 is not None
        assert p2.id == "MODERN"

        p_none = get_preset("UNKNOWN_NONEXISTENT")
        assert p_none is None

    def test_preset_immutability(self):
        p_orig = get_preset("MINIMAL")
        orig_size = p_orig.font_size

        # Resolve style with override
        resolved = resolve_style("MINIMAL", {"font_size": 120})
        assert resolved.font_size == 120

        # Base preset in catalog must remain untouched
        p_after = get_preset("MINIMAL")
        assert p_after.font_size == orig_size
        assert BUILTIN_PRESETS["MINIMAL"].font_size == orig_size

    def test_presets_have_distinct_visual_characteristics(self):
        minimal = get_preset("MINIMAL")
        modern = get_preset("MODERN")
        bold = get_preset("BOLD")
        amber = get_preset("KARAOKE_AMBER")
        podcast = get_preset("PODCAST")
        cinematic = get_preset("CINEMATIC")

        # Karaoke modes
        assert minimal.karaoke_mode == "none"
        assert modern.karaoke_mode == "kf"
        assert bold.karaoke_mode == "kf"
        assert amber.karaoke_mode == "kf"
        assert podcast.karaoke_mode == "k"
        assert cinematic.karaoke_mode == "none"

        # Fonts
        assert minimal.font_family == "Arial"
        assert bold.font_family == "Impact"
        assert cinematic.font_family == "Georgia"

        # Sizes
        assert bold.font_size > minimal.font_size
        assert amber.outline_width > minimal.outline_width


class TestStyleOverridesAndValidation:
    """Tests for validating custom style overrides."""

    def test_valid_overrides(self):
        overrides = {
            "font_size": 90,
            "primary_color": "#FFCC00",
            "outline_width": 5.5,
            "shadow_depth": 2.5,
            "margin_v": 400,
            "karaoke_mode": "none",
        }
        validated = validate_custom_overrides(overrides)
        assert validated["font_size"] == 90
        assert validated["primary_color"] == "&H0000CCFF"
        assert validated["outline_width"] == 5.5
        assert validated["shadow_depth"] == 2.5
        assert validated["margin_v"] == 400
        assert validated["karaoke_mode"] == "none"

    def test_disallowed_keys_rejected(self):
        with pytest.raises(SubtitleStyleValidationError) as exc:
            validate_custom_overrides({"font_size": 80, "malicious_script": "DROP TABLE"})
        assert "Disallowed override properties" in str(exc.value)

    def test_font_size_out_of_bounds_rejected(self):
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"font_size": 10})  # min is 16
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"font_size": 200})  # max is 160

    def test_outline_and_shadow_out_of_bounds_rejected(self):
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"outline_width": -1.0})
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"outline_width": 25.0})  # max 15.0

    def test_invalid_alignment_rejected(self):
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"alignment": 0})
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"alignment": 10})

    def test_invalid_karaoke_mode_rejected(self):
        with pytest.raises(SubtitleStyleValidationError):
            validate_custom_overrides({"karaoke_mode": "invalid_mode"})

    def test_resolve_style_fallback_on_invalid_preset(self):
        resolved = resolve_style("TOTALLY_INVALID_PRESET")
        assert resolved.id == DEFAULT_PRESET_ID

    def test_resolve_style_with_json_string(self):
        json_str = '{"font_size": 100, "is_bold": false}'
        resolved = resolve_style("MODERN", json_str)
        assert resolved.font_size == 100
        assert resolved.is_bold is False


class TestAssDocumentCompilationWithPresets:
    """Tests compilation of ASS documents across all 6 presets and custom overrides."""

    def test_compile_ass_with_all_presets(self):
        for preset_id in ("MINIMAL", "MODERN", "BOLD", "KARAOKE_AMBER", "PODCAST", "CINEMATIC"):
            track = SubtitleTrack(
                id="test-track-1",
                clip_id="clip-test-1",
                preset_name=preset_id,
                is_enabled=True,
                is_active=True,
            )
            ev = SubtitleEvent(
                id="ev-1",
                track_id="test-track-1",
                sequence_index=0,
                start_ms=0,
                end_ms=2000,
                text="Clipsly video caption",
                words_json='[{"text":"Clipsly","start_ms":0,"end_ms":600},{"text":"video","start_ms":600,"end_ms":1200},{"text":"caption","start_ms":1200,"end_ms":2000}]',
            )
            track.events = [ev]

            ass_doc = generate_ass_document(track=track)
            assert "[Script Info]" in ass_doc
            assert "[V4+ Styles]" in ass_doc
            assert "[Events]" in ass_doc
            assert "PlayResX: 1080" in ass_doc
            assert "PlayResY: 1920" in ass_doc

            preset = get_preset(preset_id)
            if preset.karaoke_mode == "none":
                # Must not contain karaoke tags
                assert r"{\kf" not in ass_doc
                assert r"{\k" not in ass_doc
                assert "Clipsly video caption" in ass_doc
            elif preset.karaoke_mode == "k":
                assert r"{\k" in ass_doc
            elif preset.karaoke_mode == "kf":
                assert r"{\kf" in ass_doc

    def test_ffmpeg_libass_renders_all_six_presets(self):
        """Verifies that FFmpeg with libass parses and renders .ass documents for all 6 presets without error."""
        import os
        import subprocess

        for preset_id in ("MINIMAL", "MODERN", "BOLD", "KARAOKE_AMBER", "PODCAST", "CINEMATIC"):
            track = SubtitleTrack(
                id=f"test-track-{preset_id.lower()}",
                clip_id=f"clip-{preset_id.lower()}",
                preset_name=preset_id,
                is_enabled=True,
                is_active=True,
            )
            ev = SubtitleEvent(
                id=f"ev-{preset_id.lower()}",
                track_id=track.id,
                sequence_index=0,
                start_ms=0,
                end_ms=1000,
                text="Clipsly rendering test",
                words_json='[{"text":"Clipsly","start_ms":0,"end_ms":400},{"text":"rendering","start_ms":400,"end_ms":800},{"text":"test","start_ms":800,"end_ms":1000}]',
            )
            track.events = [ev]

            ass_doc = generate_ass_document(track=track)
            filename = f"temp_preset_{preset_id.lower()}_test.ass"

            with open(filename, "w", encoding="utf-8", newline="\n") as f:
                f.write(ass_doc)

            try:
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-f", "lavfi",
                    "-i", "color=c=black:s=1080x1920:d=0.2",
                    "-vf", f"ass={filename}",
                    "-frames:v", "1",
                    "-f", "null",
                    "-",
                ]
                proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                assert proc.returncode == 0, f"FFmpeg failed rendering preset {preset_id}: {proc.stderr}"
            finally:
                if os.path.exists(filename):
                    os.unlink(filename)
