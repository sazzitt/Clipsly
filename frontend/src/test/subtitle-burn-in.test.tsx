import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { ToastProvider } from "../components/ui/toast";
import { StudioPage } from "../features/clips/StudioPage";
import { api, ClipslyApiError } from "../services/api";
import { Clip, ExportJob, SubtitleStyleConfig, SubtitleTrack } from "../types/api";

const mockClip: Clip = {
  id: "clip-burn-1",
  video_id: "vid-1",
  video_filename: "source.mp4",
  title: "Burn Test Clip",
  start_ms: 0,
  end_ms: 10000,
  duration_ms: 10000,
  aspect_ratio_mode: "BLUR_PAD",
  conversion_mode: "BLUR_PAD",
  status: "COMPLETED",
  output_path: "storage/clips/clip-burn-1.mp4",
  output_filename: "burn_clip.mp4",
  width: 1080,
  height: 1920,
  fps: 30,
  video_codec: "h264",
  audio_codec: "aac",
  file_size_bytes: 2048000,
  encoding_backend: "libx264",
  subtitle_enabled: true,
  subtitle_style_preset: "KARAOKE_AMBER",
  created_at: "2026-11-29T00:00:00Z",
};

const mockTrack: SubtitleTrack = {
  id: "track-1",
  clip_id: "clip-burn-1",
  preset_name: "KARAOKE_AMBER",
  is_enabled: true,
  is_active: true,
  language: "en",
  compile_status: "COMPILED",
  event_count: 1,
  events: [
    {
      id: "ev-1",
      sequence_index: 0,
      start_ms: 500,
      end_ms: 3500,
      text: "Hello burned captions",
      style_name: "Default",
      is_modified: false,
      words: [
        { text: "Hello", start_ms: 500, end_ms: 1400 },
        { text: "burned", start_ms: 1400, end_ms: 2400 },
        { text: "captions", start_ms: 2400, end_ms: 3500 },
      ],
    },
  ],
  created_at: "2026-11-29T00:00:00Z",
};

const mockStyle: SubtitleStyleConfig = {
  clip_id: "clip-burn-1",
  track_id: "track-1",
  preset_name: "KARAOKE_AMBER",
  custom_style_overrides: null,
  resolved_font: "Arial",
  is_font_fallback: true,
  resolved_style: {
    id: "KARAOKE_AMBER",
    name: "Karaoke Amber",
    description: "Sweep karaoke",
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
    outline_width: 6,
    shadow_depth: 3,
    alignment: 2,
    margin_l: 90,
    margin_r: 90,
    margin_v: 380,
    spacing: 2,
    border_style: 1,
    karaoke_mode: "kf",
  },
};

function renderStudio() {
  return render(
    <MemoryRouter initialEntries={["/studio/clip-burn-1"]}>
      <ToastProvider>
        <Routes>
          <Route path="/studio/:clipId" element={<StudioPage />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );
}

describe("Phase 18.6: Studio Subtitle Burn-In Render UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api.clips, "get").mockResolvedValue(mockClip);
    vi.spyOn(api.subtitles, "getTrack").mockResolvedValue(mockTrack);
    vi.spyOn(api.subtitles, "getClipStyle").mockResolvedValue(mockStyle);
    vi.spyOn(api.subtitles, "getPresets").mockResolvedValue({
      presets: [],
      default_preset: "KARAOKE_AMBER",
      total: 0,
    });
    vi.spyOn(api.subtitles, "getFonts").mockResolvedValue({ fonts: [], total: 0 });
  });

  it("triggers subtitle burn-in render, polls real progress, and unlocks download/preview on completion", async () => {
    const queuedExport: ExportJob = {
      id: "exp-100",
      clip_id: "clip-burn-1",
      clip_title: "Burn Test Clip",
      video_id: "vid-1",
      output_filename: "Burn_Test_Clip_exp-100_subtitled.mp4",
      output_path: "storage/exports/exp-100.mp4",
      resolution: "1080x1920",
      fps: 30,
      encoder: "libx264",
      status: "QUEUED",
      progress_percent: 0,
      file_exists: false,
      created_at: "2026-11-29T00:00:00Z",
    };

    const completedExport: ExportJob = {
      ...queuedExport,
      status: "COMPLETED",
      progress_percent: 100,
      render_time_seconds: 3.4,
      file_size_bytes: 3145728,
      file_exists: true,
    };

    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 1,
      pages: 0,
    });

    const renderSpy = vi.spyOn(api.exports, "renderClip").mockResolvedValue({
      job_id: "job-100",
      export_id: "exp-100",
      clip_id: "clip-burn-1",
      video_id: "vid-1",
      status: "QUEUED",
      encoder: "libx264",
      message: "Queued",
      export: queuedExport,
    });

    vi.spyOn(api.exports, "get").mockResolvedValue(completedExport);

    renderStudio();

    await waitFor(() => {
      expect(screen.getByTestId("subtitle-burn-in-card")).toBeInTheDocument();
      expect(screen.getByTestId("trigger-burn-in-btn")).not.toBeDisabled();
    });

    // No completed download link yet
    expect(screen.queryByTestId("download-burned-mp4-btn")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("trigger-burn-in-btn"));

    await waitFor(() => {
      expect(renderSpy).toHaveBeenCalledWith("clip-burn-1", {});
      expect(screen.getByTestId("cancel-burn-in-btn")).toBeInTheDocument();
    });

    // Wait for poll interval (~1s) to transition to COMPLETED
    await waitFor(
      () => {
        expect(screen.getByTestId("burn-in-completed-panel")).toBeInTheDocument();
      },
      { timeout: 3000 }
    );

    const downloadBtn = screen.getByTestId("download-burned-mp4-btn");
    expect(downloadBtn.getAttribute("href")).toBe("/api/v1/exports/exp-100/download");
    expect(screen.getByText("3.4s")).toBeInTheDocument();
    expect(screen.getByText("3.0 MB")).toBeInTheDocument();

    // Toggling Preview Burned switches video source and hides DOM live overlay to prevent double subtitles
    fireEvent.click(screen.getByTestId("toggle-burned-preview-btn"));
    await waitFor(() => {
      const video = screen.getByTestId("clip-video-player") as HTMLVideoElement;
      const source = video.querySelector("source");
      expect(source?.getAttribute("src")).toBe("/api/v1/exports/exp-100/stream");
      expect(screen.queryByTestId("subtitle-live-overlay")).not.toBeInTheDocument();
    });
  });

  it("cancels an active burn-in export job honestly", async () => {
    const renderingExport: ExportJob = {
      id: "exp-200",
      clip_id: "clip-burn-1",
      video_id: "vid-1",
      output_filename: "Burn_Test_Clip_exp-200_subtitled.mp4",
      resolution: "1080x1920",
      fps: 30,
      encoder: "libx264",
      status: "RENDERING",
      progress_percent: 42,
      file_exists: false,
      created_at: "2026-11-29T00:00:00Z",
    };

    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [renderingExport],
      total: 1,
      page: 1,
      limit: 1,
      pages: 1,
    });
    vi.spyOn(api.exports, "get").mockResolvedValue(renderingExport);
    const cancelSpy = vi.spyOn(api.exports, "cancel").mockResolvedValue({
      success: true,
      id: "exp-200",
      status: "CANCELLED",
      export: { ...renderingExport, status: "CANCELLED" },
    });

    renderStudio();

    await waitFor(() => {
      expect(screen.getByTestId("cancel-burn-in-btn")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("cancel-burn-in-btn"));

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith("exp-200");
      expect(screen.getByText(/Last burn-in render was cancelled/i)).toBeInTheDocument();
    });
  });

  it("displays backend rejection error when trigger fails and blocks burn when unsaved edits exist", async () => {
    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 1,
      pages: 0,
    });
    vi.spyOn(api.exports, "renderClip").mockRejectedValue(
      new ClipslyApiError(409, "Compiled ASS track required before burning.", "CONFLICT")
    );

    renderStudio();

    await waitFor(() => {
      expect(screen.getByTestId("trigger-burn-in-btn")).not.toBeDisabled();
    });

    fireEvent.click(screen.getByTestId("trigger-burn-in-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("burn-in-error-banner")).toHaveTextContent(
        "Compiled ASS track required before burning."
      );
    });

    // Simulate editing an event text in studio -> unsaved edits block burn-in until saved
    const timelineBlock = await screen.findByTestId("timeline-event-ev-1");
    fireEvent.mouseDown(timelineBlock);
    const textarea = await screen.findByDisplayValue("Hello burned captions");
    fireEvent.change(textarea, { target: { value: "Edited unsaved line" } });

    await waitFor(() => {
      expect(screen.getByTestId("unsaved-burn-warning")).toBeInTheDocument();
      expect(screen.getByTestId("trigger-burn-in-btn")).toBeDisabled();
    });
  });
});
