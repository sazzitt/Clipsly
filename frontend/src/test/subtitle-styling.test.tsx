import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { ToastProvider } from "../components/ui/toast";
import { SubtitleStylingPanel } from "../features/subtitles/components/SubtitleStylingPanel";
import { api } from "../services/api";
import {
  FontMetadata,
  SubtitlePreset,
  SubtitleStyleConfig,
} from "../types/api";

const mockPresets: SubtitlePreset[] = [
  {
    id: "MINIMAL",
    name: "Minimal",
    description: "Clean, unobtrusive captions with subtle outline.",
    font_family: "Arial",
    font_size: 68,
    is_bold: false,
    is_italic: false,
    primary_color: "&H00FFFFFF",
    primary_color_hex: "#FFFFFF",
    secondary_color: "&H00E0E0E0",
    secondary_color_hex: "#E0E0E0",
    outline_color: "&H00000000",
    outline_color_hex: "#000000",
    back_color: "&H80000000",
    back_color_hex: "#00000080",
    outline_width: 2.0,
    shadow_depth: 0.0,
    alignment: 2,
    margin_l: 100,
    margin_r: 100,
    margin_v: 280,
    spacing: 1.0,
    border_style: 1,
    karaoke_mode: "none",
  },
  {
    id: "MODERN",
    name: "Modern",
    description: "Crisp contemporary styling with golden highlight accents.",
    font_family: "Montserrat",
    font_size: 76,
    is_bold: true,
    is_italic: false,
    primary_color: "&H00FFFFFF",
    primary_color_hex: "#FFFFFF",
    secondary_color: "&H0000D7FF",
    secondary_color_hex: "#FFD700",
    outline_color: "&H00000000",
    outline_color_hex: "#000000",
    back_color: "&H80000000",
    back_color_hex: "#00000080",
    outline_width: 4.0,
    shadow_depth: 2.0,
    alignment: 2,
    margin_l: 100,
    margin_r: 100,
    margin_v: 320,
    spacing: 1.5,
    border_style: 1,
    karaoke_mode: "kf",
  },
  {
    id: "BOLD",
    name: "Bold",
    description: "High-impact, punchy punchy captions.",
    font_family: "Impact",
    font_size: 92,
    is_bold: true,
    is_italic: false,
    primary_color: "&H0000FFFF",
    primary_color_hex: "#FFFF00",
    secondary_color: "&H00FFFFFF",
    secondary_color_hex: "#FFFFFF",
    outline_color: "&H00000000",
    outline_color_hex: "#000000",
    back_color: "&H99000000",
    back_color_hex: "#00000099",
    outline_width: 8.0,
    shadow_depth: 4.0,
    alignment: 2,
    margin_l: 80,
    margin_r: 80,
    margin_v: 360,
    spacing: 2.0,
    border_style: 1,
    karaoke_mode: "kf",
  },
  {
    id: "KARAOKE_AMBER",
    name: "Karaoke Amber",
    description: "Dynamic word-by-word karaoke sweep glowing with warm amber.",
    font_family: "Montserrat",
    font_size: 84,
    is_bold: true,
    is_italic: false,
    primary_color: "&H00FFFFFF",
    primary_color_hex: "#FFFFFF",
    secondary_color: "&H0000D7FF",
    secondary_color_hex: "#FFD700",
    outline_color: "&H00000000",
    outline_color_hex: "#000000",
    back_color: "&H80000000",
    back_color_hex: "#00000080",
    outline_width: 6.0,
    shadow_depth: 3.0,
    alignment: 2,
    margin_l: 90,
    margin_r: 90,
    margin_v: 380,
    spacing: 2.0,
    border_style: 1,
    karaoke_mode: "kf",
  },
  {
    id: "PODCAST",
    name: "Podcast",
    description: "Refined conversational typography.",
    font_family: "Roboto",
    font_size: 72,
    is_bold: true,
    is_italic: false,
    primary_color: "&H00F5F5F5",
    primary_color_hex: "#F5F5F5",
    secondary_color: "&H00FFC000",
    secondary_color_hex: "#00C0FF",
    outline_color: "&H001A1A1A",
    outline_color_hex: "#1A1A1A",
    back_color: "&H80000000",
    back_color_hex: "#00000080",
    outline_width: 3.5,
    shadow_depth: 2.0,
    alignment: 2,
    margin_l: 110,
    margin_r: 110,
    margin_v: 300,
    spacing: 1.0,
    border_style: 1,
    karaoke_mode: "k",
  },
  {
    id: "CINEMATIC",
    name: "Cinematic",
    description: "Letterbox cinematic subtitle style.",
    font_family: "Georgia",
    font_size: 64,
    is_bold: false,
    is_italic: false,
    primary_color: "&H00EEEEEE",
    primary_color_hex: "#EEEEEE",
    secondary_color: "&H00D0D0D0",
    secondary_color_hex: "#D0D0D0",
    outline_color: "&H00000000",
    outline_color_hex: "#000000",
    back_color: "&HA0000000",
    back_color_hex: "#000000A0",
    outline_width: 2.5,
    shadow_depth: 2.0,
    alignment: 2,
    margin_l: 120,
    margin_r: 120,
    margin_v: 240,
    spacing: 3.0,
    border_style: 1,
    karaoke_mode: "none",
  },
];

const mockFonts: FontMetadata[] = [
  { family: "Montserrat", is_available: false, category: "curated" },
  { family: "Arial", is_available: true, category: "curated" },
  { family: "Segoe UI", is_available: true, category: "curated" },
  { family: "Impact", is_available: true, category: "curated" },
  { family: "Georgia", is_available: true, category: "curated" },
  { family: "Calibri", is_available: true, category: "system" },
];

const mockInitialStyleConfig: SubtitleStyleConfig = {
  clip_id: "test-clip-1",
  track_id: "track-101",
  preset_name: "KARAOKE_AMBER",
  custom_style_overrides: null,
  resolved_style: mockPresets[3],
  resolved_font: "Arial",
  is_font_fallback: true,
};

describe("SubtitleStylingPanel (Phase 18.4)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();

    vi.spyOn(api.subtitles, "getPresets").mockResolvedValue({
      presets: mockPresets,
      default_preset: "KARAOKE_AMBER",
      total: 6,
    });

    vi.spyOn(api.subtitles, "getFonts").mockResolvedValue({
      fonts: mockFonts,
      total: mockFonts.length,
    });

    vi.spyOn(api.subtitles, "getClipStyle").mockResolvedValue(mockInitialStyleConfig);
    vi.spyOn(api.subtitles, "updateClipStyle").mockResolvedValue({
      ...mockInitialStyleConfig,
      preset_name: "BOLD",
      resolved_style: mockPresets[2],
      resolved_font: "Impact",
      is_font_fallback: false,
    });
    vi.spyOn(api.subtitles, "resetClipStyle").mockResolvedValue(mockInitialStyleConfig);
  });

  it("1. renders loading skeleton then displays preset grid and active preset badge", async () => {
    render(
      <ToastProvider>
        <SubtitleStylingPanel clipId="test-clip-1" />
      </ToastProvider>
    );

    // Initial loading skeleton
    expect(screen.getByTestId("subtitle-styling-loading")).toBeInTheDocument();

    // After resolution, panel renders
    await waitFor(() => {
      expect(screen.getByTestId("subtitle-styling-panel")).toBeInTheDocument();
    });

    // Check active preset badge
    expect(screen.getByTestId("active-preset-badge")).toHaveTextContent("KARAOKE_AMBER");

    // All 6 preset cards exist
    expect(screen.getByTestId("preset-card-MINIMAL")).toBeInTheDocument();
    expect(screen.getByTestId("preset-card-MODERN")).toBeInTheDocument();
    expect(screen.getByTestId("preset-card-BOLD")).toBeInTheDocument();
    expect(screen.getByTestId("preset-card-KARAOKE_AMBER")).toBeInTheDocument();
    expect(screen.getByTestId("preset-card-PODCAST")).toBeInTheDocument();
    expect(screen.getByTestId("preset-card-CINEMATIC")).toBeInTheDocument();
  });

  it("2. displays font fallback warning when requested font is not installed", async () => {
    render(
      <ToastProvider>
        <SubtitleStylingPanel clipId="test-clip-1" />
      </ToastProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("subtitle-styling-panel")).toBeInTheDocument();
    });

    expect(screen.getByTestId("font-fallback-warning")).toBeInTheDocument();
    expect(screen.getByTestId("font-fallback-warning")).toHaveTextContent("Arial");
  });

  it("3. selecting a preset card updates values in the customize controls", async () => {
    render(
      <ToastProvider>
        <SubtitleStylingPanel clipId="test-clip-1" />
      </ToastProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("subtitle-styling-panel")).toBeInTheDocument();
    });

    // Click on BOLD preset card
    fireEvent.click(screen.getByTestId("preset-card-BOLD"));

    // Check that primary color input updated to #FFFF00
    const primaryColorInput = screen.getByTestId("primary-color-input") as HTMLInputElement;
    expect(primaryColorInput.value).toBe("#FFFF00");
  });

  it("4. saves custom styling overrides and triggers callback on apply", async () => {
    const onStyleUpdated = vi.fn();

    render(
      <ToastProvider>
        <SubtitleStylingPanel clipId="test-clip-1" onStyleUpdated={onStyleUpdated} />
      </ToastProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("subtitle-styling-panel")).toBeInTheDocument();
    });

    // Change preset to BOLD
    fireEvent.click(screen.getByTestId("preset-card-BOLD"));

    // Click Apply & Save
    const applyBtn = screen.getByTestId("apply-style-button");
    fireEvent.click(applyBtn);

    await waitFor(() => {
      expect(api.subtitles.updateClipStyle).toHaveBeenCalledWith(
        "test-clip-1",
        expect.objectContaining({
          preset_name: "BOLD",
          recompile: true,
        })
      );
      expect(onStyleUpdated).toHaveBeenCalled();
    });
  });

  it("5. resets styling overrides when clicking Reset to Defaults", async () => {
    render(
      <ToastProvider>
        <SubtitleStylingPanel clipId="test-clip-1" />
      </ToastProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("subtitle-styling-panel")).toBeInTheDocument();
    });

    const resetBtn = screen.getByTestId("reset-style-button");
    fireEvent.click(resetBtn);

    await waitFor(() => {
      expect(api.subtitles.resetClipStyle).toHaveBeenCalledWith("test-clip-1");
    });
  });

  it("6. provides working download .ASS document link", async () => {
    render(
      <ToastProvider>
        <SubtitleStylingPanel clipId="test-clip-1" />
      </ToastProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("subtitle-styling-panel")).toBeInTheDocument();
    });

    const downloadLink = screen.getByTestId("download-ass-link") as HTMLAnchorElement;
    expect(downloadLink).toBeInTheDocument();
    expect(downloadLink.getAttribute("href")).toBe("/api/v1/clips/test-clip-1/subtitles.ass");
    expect(downloadLink.getAttribute("download")).toBe("test-clip-1.ass");
  });
});
