import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Routes, Route, useNavigate } from "react-router-dom";
import { ToastProvider } from "../components/ui/toast";
import { StudioPage } from "../features/clips/StudioPage";
import { api, ClipslyApiError } from "../services/api";
import { Clip, ExportJob, SubtitleStyleConfig, SubtitleTrack } from "../types/api";

const baseClip: Clip = {
  id: "clip-p19-1",
  video_id: "vid-p19-1",
  video_filename: "interview_raw.mp4",
  video_duration_ms: 60000,
  source_width: 1920,
  source_height: 1080,
  source_fps: 30,
  source_has_audio: true,
  title: "Phase 19 Editor Clip",
  start_ms: 5000,
  end_ms: 20000,
  duration_ms: 15000,
  aspect_ratio_mode: "BLUR_PAD",
  conversion_mode: "BLUR_PAD",
  rendered_start_ms: 5000,
  rendered_end_ms: 20000,
  rendered_conversion_mode: "BLUR_PAD",
  media_needs_rerender: false,
  status: "COMPLETED",
  output_path: "storage/clips/clip-p19-1.mp4",
  output_filename: "clip-p19-1.mp4",
  width: 1080,
  height: 1920,
  fps: 30,
  video_codec: "h264",
  audio_codec: "aac",
  file_size_bytes: 5242880,
  encoding_backend: "libx264",
  subtitle_enabled: true,
  subtitle_style_preset: "KARAOKE_AMBER",
  created_at: "2026-12-01T00:00:00Z",
};

const baseTrack: SubtitleTrack = {
  id: "track-p19-1",
  clip_id: "clip-p19-1",
  preset_name: "KARAOKE_AMBER",
  is_enabled: true,
  is_active: true,
  language: "en",
  compile_status: "COMPILED",
  event_count: 1,
  events: [
    {
      id: "ev-p19-1",
      sequence_index: 0,
      start_ms: 0,
      end_ms: 4000,
      text: "Hello Phase 19 Studio",
      style_name: "Default",
      is_modified: false,
      words: [
        { text: "Hello", start_ms: 0, end_ms: 1200 },
        { text: "Phase", start_ms: 1200, end_ms: 2100 },
        { text: "19", start_ms: 2100, end_ms: 2800 },
        { text: "Studio", start_ms: 2800, end_ms: 4000 },
      ],
    },
  ],
  created_at: "2026-12-01T00:00:00Z",
};

const baseStyle: SubtitleStyleConfig = {
  clip_id: "clip-p19-1",
  track_id: "track-p19-1",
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

function renderEditor(clipId = "clip-p19-1") {
  return render(
    <MemoryRouter initialEntries={[`/studio/${clipId}`]}>
      <ToastProvider>
        <Routes>
          <Route path="/studio/:clipId" element={<StudioPage />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );
}

describe("Phase 19: Clip Editor, Preview & Export Workstation", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api.clips, "get").mockResolvedValue(baseClip);
    vi.spyOn(api.subtitles, "getTrack").mockResolvedValue(baseTrack);
    vi.spyOn(api.subtitles, "getClipStyle").mockResolvedValue(baseStyle);
    vi.spyOn(api.subtitles, "getPresets").mockResolvedValue({
      presets: [],
      default_preset: "KARAOKE_AMBER",
      total: 0,
    });
    vi.spyOn(api.subtitles, "getFonts").mockResolvedValue({ fonts: [], total: 0 });
    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 1,
      pages: 0,
    });
  });

  it("1. initializes editor with source bounds, unified timeline trim bar, and live preview indicator", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("clip-config-panel")).toBeInTheDocument();
    });

    expect(screen.getByTestId("clip-source-bound-label")).toHaveTextContent("Source: 0.00s – 60.00s");
    expect(screen.getByTestId("clip-source-trim-track")).toBeInTheDocument();
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("LIVE EDITOR PREVIEW");
    expect(screen.getByTestId("player-time-readout")).toHaveTextContent("0.0s / 15.0s");
    expect(screen.getByTestId("subtitle-live-overlay")).toBeInTheDocument();
    expect(screen.getByTestId("preview-burned-btn")).toBeDisabled();
  });

  it("2. supports HTML5 playback toggle and timeline seeking", async () => {
    renderEditor();

    const video = (await screen.findByTestId("clip-video-player")) as HTMLVideoElement;
    const playMock = vi.fn().mockResolvedValue(undefined);
    const pauseMock = vi.fn();
    Object.defineProperty(video, "play", { configurable: true, value: playMock });
    Object.defineProperty(video, "pause", { configurable: true, value: pauseMock });

    let pausedFlag = true;
    Object.defineProperty(video, "paused", {
      configurable: true,
      get: () => pausedFlag,
    });

    const playBtn = screen.getByTestId("player-play-btn");
    fireEvent.click(playBtn);
    expect(playMock).toHaveBeenCalledTimes(1);

    pausedFlag = false;
    fireEvent(video, new Event("play"));
    fireEvent.click(playBtn);
    expect(pauseMock).toHaveBeenCalledTimes(1);

    // Seek via timeline ruler/track click
    const trackSurface = screen.getByTestId("timeline-track-surface");
    vi.spyOn(trackSurface, "getBoundingClientRect").mockReturnValue({
      left: 0,
      width: 1000,
      top: 0,
      right: 1000,
      bottom: 100,
      height: 100,
      x: 0,
      y: 0,
      toJSON: () => {},
    });

    fireEvent.mouseDown(trackSurface, { clientX: 500 });
    expect(video.currentTime).toBeCloseTo(7.5, 1);
    expect(screen.getByTestId("player-time-readout")).toHaveTextContent("7.5s / 15.0s");
  });

  it("3. validates boundaries against source duration, tracks dirty state, and supports bounded undo/redo", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("clip-title-input")).toBeInTheDocument();
    });

    const startInput = screen.getByTestId("clip-start-input") as HTMLInputElement;
    const endInput = screen.getByTestId("clip-end-input") as HTMLInputElement;
    const saveBtn = screen.getByTestId("clip-config-save-btn");
    const rerenderBtn = screen.getByTestId("clip-config-rerender-btn");

    // Edit end boundary cleanly
    fireEvent.change(endInput, { target: { value: "25.00" } });
    expect(screen.getByTestId("clip-config-dirty-badge")).toBeInTheDocument();
    expect(screen.getByTestId("studio-unsaved-indicator")).toBeInTheDocument();
    expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("20.00s");
    expect(saveBtn).not.toBeDisabled();

    // Exceed source duration (60.00s) -> shows validation error & disables save/rerender
    fireEvent.change(endInput, { target: { value: "65.00" } });
    expect(screen.getByTestId("clip-config-error")).toHaveTextContent("exceeds source video duration");
    expect(saveBtn).toBeDisabled();
    expect(rerenderBtn).toBeDisabled();

    // Duration < 5.0s validation
    fireEvent.change(endInput, { target: { value: "8.00" } });
    expect(screen.getByTestId("clip-config-error")).toHaveTextContent("at least 5.0 seconds");

    // Negative start validation
    fireEvent.change(startInput, { target: { value: "-2" } });
    expect(screen.getByTestId("clip-config-error")).toHaveTextContent("cannot be negative");

    // Undo restores cleanly back step by step
    const undoBtn = screen.getByTestId("clip-config-undo-btn");
    const redoBtn = screen.getByTestId("clip-config-redo-btn");
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("20.00s");
    expect(screen.queryByTestId("clip-config-error")).not.toBeInTheDocument();

    // Undo one more time returns to saved snapshot and clears dirty badge automatically
    fireEvent.click(undoBtn);
    expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();

    // Redo re-applies 25.00s
    fireEvent.click(redoBtn);
    expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("20.00s");
    expect(screen.getByTestId("clip-config-dirty-badge")).toBeInTheDocument();

    // Discard restores saved snapshot
    fireEvent.click(screen.getByTestId("clip-config-discard-btn"));
    expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();
    expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("15.00s");
  });

  it("4. saves framing/boundary edits via PATCH, blocks stale burn-in, and runs in-place re-render", async () => {
    const savedStaleClip: Clip = {
      ...baseClip,
      title: "Updated Hook Clip",
      start_ms: 4000,
      end_ms: 22000,
      duration_ms: 18000,
      aspect_ratio_mode: "CROP_CENTER",
      conversion_mode: "CROP_CENTER",
      media_needs_rerender: true,
    };

    const updateSpy = vi.spyOn(api.clips, "update").mockResolvedValue(savedStaleClip);
    const generateNewSpy = vi.spyOn(api.clips, "generate");
    const renderInPlaceSpy = vi.spyOn(api.clips, "render").mockResolvedValue({
      job_id: "job-rerender-1",
      clip_id: "clip-p19-1",
      video_id: "vid-p19-1",
      status: "QUEUED",
      message: "Re-render queued",
      clip: { ...savedStaleClip, status: "QUEUED" },
    });
    vi.spyOn(api.jobs, "list").mockResolvedValue({
      items: [
        {
          id: "job-rerender-1",
          video_id: "vid-p19-1",
          job_type: "CLIP_GENERATION",
          status: "QUEUED",
          progress_percent: 15,
          current_step: "Re-encoding 9:16",
          created_at: "2026-12-01T00:00:00Z",
        },
      ],
      total: 1,
      page: 1,
      limit: 10,
      pages: 1,
    });

    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("clip-title-input")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByTestId("clip-title-input"), {
      target: { value: "Updated Hook Clip" },
    });
    fireEvent.change(screen.getByTestId("clip-start-input"), {
      target: { value: "4.00" },
    });
    fireEvent.change(screen.getByTestId("clip-end-input"), {
      target: { value: "22.00" },
    });
    fireEvent.click(screen.getByTestId("framing-mode-CROP_CENTER"));

    fireEvent.click(screen.getByTestId("clip-config-save-btn"));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("clip-p19-1", {
        title: "Updated Hook Clip",
        start_ms: 4000,
        end_ms: 22000,
        conversion_mode: "CROP_CENTER",
        aspect_ratio_mode: "CROP_CENTER",
      });
    });

    // Burn-in blocked while clip media_needs_rerender is true
    await waitFor(() => {
      expect(screen.getByTestId("rerender-required-burn-warning")).toBeInTheDocument();
      expect(screen.getByTestId("trigger-burn-in-btn")).toBeDisabled();
    });

    // Trigger in-place re-render (never duplicates clip via generate)
    fireEvent.click(screen.getByTestId("clip-config-rerender-btn"));
    await waitFor(() => {
      expect(renderInPlaceSpy).toHaveBeenCalledWith("clip-p19-1", {
        title: "Updated Hook Clip",
        start_ms: 4000,
        end_ms: 22000,
        conversion_mode: "CROP_CENTER",
        aspect_ratio_mode: "CROP_CENTER",
        force_cpu: false,
      });
    });
    expect(generateNewSpy).not.toHaveBeenCalled();
  });

  it("5. distinguishes Live vs Final Rendered Preview, hides DOM overlay on burned export, and preserves playhead time", async () => {
    const completedExport: ExportJob = {
      id: "exp-p19-final",
      clip_id: "clip-p19-1",
      video_id: "vid-p19-1",
      output_filename: "Phase_19_subtitled.mp4",
      output_path: "storage/exports/exp-p19-final.mp4",
      resolution: "1080x1920",
      fps: 30,
      encoder: "libx264",
      render_time_seconds: 4.5,
      file_size_bytes: 2800000,
      status: "COMPLETED",
      progress_percent: 100,
      file_exists: true,
      created_at: "2026-12-01T00:05:00Z",
    };

    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [completedExport],
      total: 1,
      page: 1,
      limit: 1,
      pages: 1,
    });

    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("burn-in-completed-panel")).toBeInTheDocument();
    });

    const liveVideo = screen.getByTestId("clip-video-player") as HTMLVideoElement;
    liveVideo.currentTime = 4.25;
    expect(screen.getByTestId("subtitle-live-overlay")).toBeInTheDocument();
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("LIVE EDITOR PREVIEW");

    // Switch to Final Rendered Preview
    const burnedBtn = screen.getByTestId("preview-burned-btn");
    expect(burnedBtn).not.toBeDisabled();
    fireEvent.click(burnedBtn);

    await waitFor(() => {
      expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("FINAL RENDERED MP4 (libx264)");
      expect(screen.queryByTestId("subtitle-live-overlay")).not.toBeInTheDocument();
      const switchedVideo = screen.getByTestId("clip-video-player") as HTMLVideoElement;
      expect(switchedVideo.querySelector("source")?.getAttribute("src")).toBe(
        "/api/v1/exports/exp-p19-final/stream"
      );
      fireEvent.loadedMetadata(switchedVideo);
      expect(switchedVideo.currentTime).toBeCloseTo(4.25, 2);
    });
  });

  it("6. supports generating subtitles in Studio when clip has no subtitle track yet", async () => {
    vi.spyOn(api.subtitles, "getTrack")
      .mockRejectedValueOnce(new ClipslyApiError(404, "No active subtitle track found", "NOT_FOUND"))
      .mockResolvedValueOnce(baseTrack);
    vi.spyOn(api.subtitles, "getClipStyle")
      .mockRejectedValueOnce(new ClipslyApiError(404, "No active subtitle track found", "NOT_FOUND"))
      .mockResolvedValueOnce(baseStyle);

    const genTrackSpy = vi.spyOn(api.subtitles, "generateTrack").mockResolvedValue(baseTrack);

    renderEditor();

    const genBtn = await screen.findByTestId("generate-subtitles-btn");
    fireEvent.click(genBtn);

    await waitFor(() => {
      expect(genTrackSpy).toHaveBeenCalledWith(
        "clip-p19-1",
        expect.objectContaining({ preset_name: "KARAOKE_AMBER", language: "hinglish" })
      );
      expect(screen.getByTestId("timeline-event-ev-p19-1")).toBeInTheDocument();
    });
  });

  it("7. drags source trim handle on unified timeline, edits subtitle text alongside clip config, and persists across reload", async () => {
    const savedClipAfterEdit: Clip = {
      ...baseClip,
      title: "Trimmed Intro",
      start_ms: 5000,
      end_ms: 26000,
      duration_ms: 21000,
      media_needs_rerender: true,
    };

    const getSpy = vi.spyOn(api.clips, "get").mockResolvedValue(baseClip);
    vi.spyOn(api.clips, "update").mockResolvedValue(savedClipAfterEdit);
    const batchSpy = vi.spyOn(api.subtitles, "batchUpdateEvents").mockResolvedValue({
      ...baseTrack,
      events: [
        {
          ...baseTrack.events[0],
          text: "Edited in Phase 19",
          is_modified: true,
        },
      ],
    });

    const firstMount = renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("clip-trim-handle-end")).toBeInTheDocument();
    });

    const trimTrack = screen.getByTestId("clip-source-trim-track");
    vi.spyOn(trimTrack, "getBoundingClientRect").mockReturnValue({
      left: 0,
      width: 600,
      top: 0,
      right: 600,
      bottom: 28,
      height: 28,
      x: 0,
      y: 0,
      toJSON: () => {},
    });

    // Drag right trim handle +60px on 600px/60s bar => +6s (end_ms = 26000ms)
    const endHandle = screen.getByTestId("clip-trim-handle-end");
    fireEvent.mouseDown(endHandle, { clientX: 200 });
    fireEvent.mouseMove(window, { clientX: 260 });
    fireEvent.mouseUp(window);

    expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("21.00s");
    expect(screen.getByTestId("clip-config-dirty-badge")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("clip-title-input"), {
      target: { value: "Trimmed Intro" },
    });
    fireEvent.click(screen.getByTestId("clip-config-save-btn"));

    await waitFor(() => {
      expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();
    });

    // Also edit and save a subtitle caption in the same workflow
    fireEvent.mouseDown(screen.getByTestId("timeline-event-ev-p19-1"));
    const captionTextarea = await screen.findByDisplayValue("Hello Phase 19 Studio");
    fireEvent.change(captionTextarea, { target: { value: "Edited in Phase 19" } });
    fireEvent.click(screen.getByTestId("editor-save-btn"));

    await waitFor(() => {
      expect(batchSpy).toHaveBeenCalledTimes(1);
    });

    // Reload editor from backend state
    firstMount.unmount();
    getSpy.mockResolvedValueOnce(savedClipAfterEdit);
    renderEditor();

    await waitFor(() => {
      expect(screen.getByDisplayValue("Trimmed Intro")).toBeInTheDocument();
      expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("21.00s");
      expect(screen.getByTestId("rerender-required-burn-warning")).toBeInTheDocument();
    });
  });

  it("8. triggers burn-in export with real progress polling, cancellation, and download state", async () => {
    const queuedExport: ExportJob = {
      id: "exp-p19-2",
      clip_id: "clip-p19-1",
      video_id: "vid-p19-1",
      output_filename: "Phase19_Cancel_exp-p19-2_subtitled.mp4",
      resolution: "1080x1920",
      fps: 30,
      encoder: "libx264",
      status: "QUEUED",
      progress_percent: 0,
      file_exists: false,
      created_at: "2026-12-01T00:10:00Z",
    };

    vi.spyOn(api.exports, "renderClip").mockResolvedValue({
      job_id: "job-exp-2",
      export_id: "exp-p19-2",
      clip_id: "clip-p19-1",
      video_id: "vid-p19-1",
      status: "QUEUED",
      encoder: "libx264",
      message: "Queued",
      export: queuedExport,
    });
    vi.spyOn(api.exports, "get").mockResolvedValue({
      ...queuedExport,
      status: "RENDERING",
      progress_percent: 58,
    });
    const cancelSpy = vi.spyOn(api.exports, "cancel").mockResolvedValue({
      success: true,
      id: "exp-p19-2",
      status: "CANCELLED",
      export: { ...queuedExport, status: "CANCELLED" },
    });

    renderEditor();

    const triggerBtn = await screen.findByTestId("trigger-burn-in-btn");
    fireEvent.click(triggerBtn);

    await waitFor(
      () => {
        expect(screen.getByText("58%")).toBeInTheDocument();
        expect(screen.getByTestId("cancel-burn-in-btn")).toBeInTheDocument();
      },
      { timeout: 2500 }
    );

    fireEvent.click(screen.getByTestId("cancel-burn-in-btn"));

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith("exp-p19-2");
      expect(screen.getByText(/Last burn-in render was cancelled/i)).toBeInTheDocument();
    });
  });

  it("9. handles 30-snapshot bounded history, real decimal keystrokes, keyboard trim handles, clip switching, and out-of-range burn guard", async () => {
    const secondClip: Clip = {
      ...baseClip,
      id: "clip-p19-2",
      title: "Second Clip Workspace",
      start_ms: 10000,
      end_ms: 25000,
      duration_ms: 15000,
      rendered_start_ms: 10000,
      rendered_end_ms: 25000,
    };

    vi.spyOn(api.clips, "get").mockImplementation(async (id: string) =>
      id === "clip-p19-2" ? secondClip : baseClip
    );
    vi.spyOn(api.subtitles, "getTrack").mockImplementation(async (id: string) => {
      if (id === "clip-p19-2") {
        throw new ClipslyApiError(404, "No track", "NOT_FOUND");
      }
      return baseTrack;
    });

    const Switcher: React.FC = () => {
      const nav = useNavigate();
      return (
        <button type="button" data-testid="switch-clip-2" onClick={() => nav("/studio/clip-p19-2")}>
          Switch Clip 2
        </button>
      );
    };

    render(
      <MemoryRouter initialEntries={["/studio/clip-p19-1"]}>
        <ToastProvider>
          <Switcher />
          <Routes>
            <Route path="/studio/:clipId" element={<StudioPage />} />
          </Routes>
        </ToastProvider>
      </MemoryRouter>
    );

    const startInput = (await screen.findByTestId("clip-start-input")) as HTMLInputElement;

    // Simulate real focus + decimal keystroke sequence without auto-formatting clobbering
    fireEvent.focus(startInput);
    fireEvent.change(startInput, { target: { value: "3" } });
    expect(startInput.value).toBe("3");
    fireEvent.change(startInput, { target: { value: "3.2" } });
    expect(startInput.value).toBe("3.2");
    fireEvent.change(startInput, { target: { value: "3.25" } });
    expect(startInput.value).toBe("3.25");
    fireEvent.blur(startInput);
    expect(startInput.value).toBe("3.25");

    // Keyboard trim nudge on timeline handle
    const endHandle = screen.getByTestId("clip-trim-handle-end");
    fireEvent.keyDown(endHandle, { key: "ArrowRight", shiftKey: true });
    expect(screen.getByTestId("clip-duration-readout")).toHaveTextContent("17.75s");

    // Verify beforeunload guard activates when unsaved changes exist
    const unloadEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unloadEvent);
    expect(unloadEvent.defaultPrevented).toBe(true);

    // Stress bounded 30-snapshot history with 32 consecutive edits + repeated undo/redo
    const titleInput = screen.getByTestId("clip-title-input");
    for (let i = 1; i <= 32; i++) {
      fireEvent.change(titleInput, { target: { value: `History Step ${i}` } });
    }
    const undoBtn = screen.getByTestId("clip-config-undo-btn");
    const redoBtn = screen.getByTestId("clip-config-redo-btn");
    for (let i = 0; i < 29; i++) {
      fireEvent.click(undoBtn);
    }
    expect(undoBtn).toBeDisabled();
    // Bounded 30-snapshot history kept History Step 3..32 and evicted initial + Steps 1..2
    expect(screen.getByDisplayValue("History Step 3")).toBeInTheDocument();
    for (let i = 0; i < 29; i++) {
      fireEvent.click(redoBtn);
    }
    expect(screen.getByDisplayValue("History Step 32")).toBeInTheDocument();

    // Switching route to second clip cleanly isolates workspace state and resets dirty badge
    fireEvent.click(screen.getByTestId("switch-clip-2"));
    await waitFor(() => {
      expect(screen.getByDisplayValue("Second Clip Workspace")).toBeInTheDocument();
      expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();
      expect(screen.getByTestId("generate-subtitles-btn")).toBeInTheDocument();
    });
  });

  it("10. blocks burn-in and displays warning when subtitles exceed shortened clip duration and preserves preset on re-sync", async () => {
    const shrunkClip: Clip = {
      ...baseClip,
      duration_ms: 3500,
      end_ms: 8500,
      rendered_end_ms: 8500,
    };
    vi.spyOn(api.clips, "get").mockResolvedValue(shrunkClip);
    vi.spyOn(api.subtitles, "getTrack").mockResolvedValue({
      ...baseTrack,
      preset_name: "BOLD",
    });
    vi.spyOn(api.subtitles, "getClipStyle").mockResolvedValue({
      ...baseStyle,
      preset_name: "BOLD",
    });
    const genTrackSpy = vi.spyOn(api.subtitles, "generateTrack").mockResolvedValue({
      ...baseTrack,
      preset_name: "BOLD",
      events: [
        {
          ...baseTrack.events[0],
          end_ms: 3000,
        },
      ],
    });

    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("out-of-range-subtitles-warning")).toBeInTheDocument();
      expect(screen.getByTestId("trigger-burn-in-btn")).toBeDisabled();
    });

    fireEvent.click(screen.getByTestId("resync-subtitles-btn"));
    await waitFor(() => {
      expect(genTrackSpy).toHaveBeenCalledWith(
        "clip-p19-1",
        expect.objectContaining({ preset_name: "BOLD" })
      );
    });
  });

  it("11. verifies Save/Discard round-trip, reload reset, beforeunload/Link leave guards, Space key isolation, and stream cache-busting on re-render", async () => {
    const updatedFromServer: Clip = {
      ...baseClip,
      title: "Saved Studio Clip",
      start_ms: 1500,
      end_ms: 8500,
      duration_ms: 7000,
      conversion_mode: "CROP_CENTER",
      aspect_ratio_mode: "CROP_CENTER",
      media_needs_rerender: true,
    };

    const getSpy = vi.spyOn(api.clips, "get").mockResolvedValue(baseClip);
    const updateSpy = vi.spyOn(api.clips, "update").mockResolvedValue(updatedFromServer);
    vi.spyOn(api.clips, "render").mockResolvedValue({
      job_id: "job-rerender-v1",
      clip_id: baseClip.id,
      video_id: baseClip.video_id,
      status: "QUEUED",
      message: "Queued",
      clip: { ...updatedFromServer, status: "QUEUED" },
    });
    vi.spyOn(api.jobs, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 10,
      pages: 0,
    });

    const playSpy = vi.spyOn(HTMLVideoElement.prototype, "play").mockResolvedValue(undefined);
    const pauseSpy = vi.spyOn(HTMLVideoElement.prototype, "pause").mockImplementation(() => {});
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);

    const mountStudio = () =>
      render(
        <ToastProvider>
          <MemoryRouter initialEntries={[`/studio/${baseClip.id}`]}>
            <Routes>
              <Route path="/studio/:clipId" element={<StudioPage />} />
              <Route path="/clips" element={<div data-testid="clips-list-route">Clips Page</div>} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      );

    let view = mountStudio();
    try {
      const titleInput = (await screen.findByTestId("clip-title-input")) as HTMLInputElement;
      const originalTitle = titleInput.value;

      // 1. Clean state: beforeunload must NOT be prevented
      const cleanUnloadEvent = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(cleanUnloadEvent);
      expect(cleanUnloadEvent.defaultPrevented).toBe(false);

      // 2. Space key on interactive controls must NOT toggle playback; Space on non-control container toggles play
      const saveBtn = screen.getByTestId("clip-config-save-btn");
      saveBtn.focus();
      fireEvent.keyDown(saveBtn, { key: " ", code: "Space" });
      const radioCrop = screen.getByTestId("framing-mode-CROP_CENTER");
      radioCrop.focus();
      fireEvent.keyDown(radioCrop, { key: " ", code: "Space" });
      const subEventBtn = screen.getByTestId("timeline-event-ev-p19-1");
      subEventBtn.focus();
      fireEvent.keyDown(subEventBtn, { key: " ", code: "Space" });
      expect(playSpy).not.toHaveBeenCalled();

      fireEvent.keyDown(document.body, { key: " ", code: "Space" });
      expect(playSpy).toHaveBeenCalledTimes(1);

      // 3. Edit -> Discard reverts cleanly without calling PATCH
      fireEvent.change(titleInput, { target: { value: "Temporary Unsaved Edit" } });
      fireEvent.click(radioCrop);
      expect(screen.getByTestId("clip-config-dirty-badge")).toBeInTheDocument();

      fireEvent.click(screen.getByTestId("clip-config-discard-btn"));
      expect((screen.getByTestId("clip-title-input") as HTMLInputElement).value).toBe(originalTitle);
      expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();
      expect(updateSpy).not.toHaveBeenCalled();

      // 4. Dirty state: beforeunload IS prevented and Link confirmation dismiss keeps user in Studio
      fireEvent.change(screen.getByTestId("clip-title-input"), { target: { value: "Dirty Unsaved Title" } });
      expect(screen.getByTestId("clip-config-dirty-badge")).toBeInTheDocument();

      const dirtyUnloadEvent = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(dirtyUnloadEvent);
      expect(dirtyUnloadEvent.defaultPrevented).toBe(true);

      confirmSpy.mockReturnValueOnce(false);
      fireEvent.click(screen.getByText("Back to Clips"));
      expect(confirmSpy).toHaveBeenCalledTimes(1);
      expect(screen.queryByTestId("clips-list-route")).not.toBeInTheDocument();
      expect((screen.getByTestId("clip-title-input") as HTMLInputElement).value).toBe("Dirty Unsaved Title");

      // 5. Simulate page reload while dirty -> unsaved edits reset cleanly to persisted baseline
      view.unmount();
      view = mountStudio();
      await waitFor(() => {
        expect((screen.getByTestId("clip-title-input") as HTMLInputElement).value).toBe(originalTitle);
      });
      expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();

      // 6. Accept Link confirmation when dirty -> navigates to /clips
      fireEvent.change(screen.getByTestId("clip-title-input"), { target: { value: "Leave Accepted" } });
      confirmSpy.mockReturnValueOnce(true);
      fireEvent.click(screen.getByText("Back to Clips"));
      expect(confirmSpy).toHaveBeenCalledTimes(2);
      expect(await screen.findByTestId("clips-list-route")).toBeInTheDocument();

      // 7. Full Save + Re-render -> stream URL increments with ?v=1 cache-buster
      view.unmount();
      view = mountStudio();
      await screen.findByTestId("clip-title-input");

      const sourceBefore =
        screen.getByTestId("clip-video-player").querySelector("source")?.getAttribute("src") ?? "";
      expect(sourceBefore).not.toContain("?v=");

      fireEvent.change(screen.getByTestId("clip-title-input"), { target: { value: "Saved Studio Clip" } });
      fireEvent.change(screen.getByTestId("clip-start-input"), { target: { value: "1.5" } });
      fireEvent.change(screen.getByTestId("clip-end-input"), { target: { value: "8.5" } });
      fireEvent.click(screen.getByTestId("framing-mode-CROP_CENTER"));
      fireEvent.click(screen.getByTestId("clip-config-save-btn"));

      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledTimes(1);
      });
      expect(screen.queryByTestId("clip-config-dirty-badge")).not.toBeInTheDocument();

      getSpy.mockResolvedValue({
        ...updatedFromServer,
        status: "COMPLETED",
        rendered_start_ms: 1500,
        rendered_end_ms: 8500,
        rendered_conversion_mode: "CROP_CENTER",
        media_needs_rerender: false,
      });

      fireEvent.click(screen.getByTestId("clip-config-rerender-btn"));
      await waitFor(
        () => {
          const sourceAfter =
            screen.getByTestId("clip-video-player").querySelector("source")?.getAttribute("src") ?? "";
          expect(sourceAfter).toContain("?v=1");
        },
        { timeout: 6000 }
      );
    } finally {
      view.unmount();
      playSpy.mockRestore();
      pauseSpy.mockRestore();
      confirmSpy.mockRestore();
    }
  });
});
