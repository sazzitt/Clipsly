import { StrictMode } from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ToastProvider } from "../components/ui/toast";
import { BackendHealthProvider } from "../components/providers/BackendHealthProvider";
import { GenerateClipModal } from "../features/clips/components/GenerateClipModal";
import { HighlightEditDialog } from "../features/highlights/components/HighlightEditDialog";
import { VideoDetailPage } from "../features/videos/VideoDetailPage";
import { StoragePage } from "../features/settings/StoragePage";
import { SettingsPage } from "../features/settings/SettingsPage";
import { api } from "../services/api";
import { Highlight, Video } from "../types/api";

const sampleVideo: Video = {
  id: "vid-p20-1",
  filename: "vid-p20-1.mp4",
  original_filename: "sample_podcast.mp4",
  storage_label: "Local SSD Storage",
  file_size_bytes: 10_485_760,
  duration_seconds: 310.0,
  width: 1280,
  height: 720,
  aspect_ratio: "16:9",
  fps: 30,
  video_codec: "h264",
  audio_codec: "aac",
  audio_sample_rate: 48000,
  audio_channels: 2,
  status: "ready",
  file_exists: true,
  created_at: "2026-12-01T00:00:00Z",
};

const sampleHighlight: Highlight = {
  id: "hl-p20-1",
  video_id: "vid-p20-1",
  rank: 1,
  start_ms: 160,
  end_ms: 28540,
  duration_ms: 28380,
  start_time: 0.16,
  end_time: 28.54,
  composite_score: 86.5,
  hook_score: 85,
  coherence_score: 90,
  density_score: 88,
  sentiment_score: 80,
  hook_sentence: "Wait! Stop scrolling right now!",
  summary: "High energy hook.",
  category: "QUESTION",
  status: "ACCEPTED",
  created_at: "2026-12-01T00:00:00Z",
};

describe("Phase 20: Final Integration & QA Regression Checks", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("1. GenerateClipModal accepts sub-100ms Whisper timestamps without HTML5 step blocking", async () => {
    const genClip = {
      id: "clip-p20-1",
      video_id: "vid-p20-1",
      title: "Hook Clip",
      start_ms: 160,
      end_ms: 28540,
      duration_ms: 28380,
      aspect_ratio_mode: "BLUR_PAD",
      status: "QUEUED",
      subtitle_enabled: true,
      subtitle_style_preset: "KARAOKE_AMBER",
      created_at: "2026-12-01T00:00:00Z",
    };
    const genSpy = vi.spyOn(api.clips, "generate").mockResolvedValue({
      job_id: "job-p20-1",
      clip_id: "clip-p20-1",
      video_id: "vid-p20-1",
      status: "QUEUED",
      message: "Queued",
      clip: genClip,
    });
    vi.spyOn(api.jobs, "get").mockResolvedValue({
      id: "job-p20-1",
      video_id: "vid-p20-1",
      job_type: "CLIP_GENERATION",
      status: "QUEUED",
      progress_percent: 0,
      current_step: "Queued",
      created_at: "2026-12-01T00:00:00Z",
    });

    render(
      <ToastProvider>
        <MemoryRouter>
          <GenerateClipModal
            isOpen={true}
            onClose={vi.fn()}
            videoId="vid-p20-1"
            highlightId="hl-p20-1"
            initialTitle="Hook Clip"
            initialStartMs={160}
            initialEndMs={28540}
            videoDurationSeconds={310.0}
          />
        </MemoryRouter>
      </ToastProvider>
    );

    const startInput = (await screen.findByLabelText("Start Timestamp (seconds)")) as HTMLInputElement;
    const endInput = screen.getByLabelText("End Timestamp (seconds)") as HTMLInputElement;
    expect(startInput.step).toBe("any");
    expect(endInput.step).toBe("any");
    expect(startInput.checkValidity()).toBe(true);
    expect(endInput.checkValidity()).toBe(true);
    expect(startInput.value).toBe("0.16");
    expect(endInput.value).toBe("28.54");

    fireEvent.click(screen.getByRole("button", { name: /Generate 9:16 Clip/i }));
    await waitFor(() => {
      expect(genSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          video_id: "vid-p20-1",
          start_ms: 160,
          end_ms: 28540,
        })
      );
    });
  });

  it("2. HighlightEditDialog uses step='any' so sub-100ms highlight timestamps stay valid", async () => {
    render(
      <HighlightEditDialog
        highlight={sampleHighlight}
        isOpen={true}
        onClose={vi.fn()}
        onSave={vi.fn()}
        videoDurationSeconds={310.0}
      />
    );

    const startInput = (await screen.findByLabelText("Start Time (seconds)")) as HTMLInputElement;
    const endInput = screen.getByLabelText("End Time (seconds)") as HTMLInputElement;
    expect(startInput.step).toBe("any");
    expect(endInput.step).toBe("any");
    expect(startInput.checkValidity()).toBe(true);
    expect(endInput.checkValidity()).toBe(true);
  });

  it("3. VideoDetailPage refreshes clips silently without unmounting GenerateClipModal on completion", async () => {
    const getVideoSpy = vi.spyOn(api.videos, "get").mockResolvedValue(sampleVideo);
    vi.spyOn(api.jobs, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 20,
      pages: 0,
    });
    vi.spyOn(api.transcripts, "get").mockRejectedValue(new Error("No transcript"));
    vi.spyOn(api.highlights, "list").mockResolvedValue([sampleHighlight]);
    vi.spyOn(api.clips, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 20,
      pages: 0,
    });
    const modalClip = {
      id: "clip-modal-1",
      video_id: sampleVideo.id,
      highlight_id: sampleHighlight.id,
      title: "Generated Highlight",
      start_ms: 160,
      end_ms: 28540,
      duration_ms: 28380,
      aspect_ratio_mode: "BLUR_PAD",
      conversion_mode: "BLUR_PAD",
      status: "COMPLETED",
      subtitle_enabled: true,
      subtitle_style_preset: "KARAOKE_AMBER",
      created_at: "2026-12-01T00:00:00Z",
    };
    vi.spyOn(api.clips, "generate").mockResolvedValue({
      job_id: "job-modal-1",
      clip_id: "clip-modal-1",
      video_id: sampleVideo.id,
      status: "QUEUED",
      message: "Queued",
      clip: { ...modalClip, status: "QUEUED" },
    });
    vi.spyOn(api.jobs, "get").mockResolvedValue({
      id: "job-modal-1",
      video_id: sampleVideo.id,
      job_type: "CLIP_GENERATION",
      status: "COMPLETED",
      progress_percent: 100,
      current_step: "Completed",
      created_at: "2026-12-01T00:00:00Z",
    });
    vi.spyOn(api.clips, "get").mockResolvedValue(modalClip);

    render(
      <ToastProvider>
        <MemoryRouter initialEntries={[`/video/${sampleVideo.id}`]}>
          <Routes>
            <Route path="/video/:id" element={<VideoDetailPage />} />
            <Route path="/studio/:clipId" element={<div data-testid="studio-route-target">Studio</div>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    );

    expect(await screen.findByRole("heading", { name: "sample_podcast.mp4" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Highlights/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Create 9:16 Clip/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Generate 9:16 Clip/i }));

    expect(await screen.findByText("9:16 Video Ready")).toBeInTheDocument();
    expect(screen.queryByTestId("video-detail-loading")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Open Studio/i })).toBeInTheDocument();
    expect(getVideoSpy).toHaveBeenCalledTimes(2);
  });

  it("4. StoragePage renders live dashboard & storage counts without Phase 18 placeholders", async () => {
    vi.spyOn(api.system, "getDashboard").mockResolvedValue({
      counts: {
        total_videos: 3,
        total_clips: 4,
        active_jobs: 0,
        completed_exports: 2,
        total_transcripts: 3,
        total_highlights: 5,
      },
      storage: {
        ssd_free_gb: 67.5,
        ssd_total_gb: 475.0,
        clipsly_storage_bytes: 52_428_800,
        storage_path: "C:\\Clipsly\\storage",
        is_critical: false,
      },
      hardware: {
        gpu_vram_used_mb: 1200,
        gpu_vram_total_mb: 4096,
        gpu_vram_free_mb: 2896,
        gpu_utilization_percent: 5,
        cpu_load_percent: 20,
        system_ram_used_gb: 8,
        system_ram_total_gb: 16,
        ssd_free_space_gb: 67.5,
      },
      system: {
        status: "healthy",
        version: "1.0.0",
        database_connected: true,
        cuda_available: true,
        nvenc_available: false,
        active_jobs_count: 0,
        uptime_seconds: 120,
      },
      recent_videos: [],
      recent_jobs: [],
    });
    vi.spyOn(api.clips, "list").mockResolvedValue({
      items: [
        {
          id: "c1",
          video_id: "v1",
          title: "C1",
          start_ms: 0,
          end_ms: 5000,
          duration_ms: 5000,
          aspect_ratio_mode: "BLUR_PAD",
          status: "COMPLETED",
          subtitle_enabled: true,
          subtitle_style_preset: "KARAOKE_AMBER",
          file_size_bytes: 2_097_152,
          created_at: "2026-12-01T00:00:00Z",
        },
      ],
      total: 1,
      page: 1,
      limit: 100,
      pages: 1,
    });
    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [
        {
          id: "e1",
          clip_id: "c1",
          video_id: "v1",
          output_filename: "e1.mp4",
          output_path: "storage/exports/e1.mp4",
          resolution: "1080x1920",
          fps: 30,
          encoder: "libx264",
          status: "COMPLETED",
          progress_percent: 100,
          file_size_bytes: 1_048_576,
          created_at: "2026-12-01T00:00:00Z",
        },
      ],
      total: 2,
      page: 1,
      limit: 100,
      pages: 1,
    });

    render(
      <ToastProvider>
        <MemoryRouter>
          <StoragePage />
        </MemoryRouter>
      </ToastProvider>
    );

    expect(await screen.findByTestId("storage-free-readout")).toHaveTextContent("67.5 GB Free");
    expect(screen.getByTestId("storage-uploads-stat")).toHaveTextContent("3 videos (50.0 MB)");
    expect(screen.getByTestId("storage-exports-stat")).toHaveTextContent("2 completed / 2 jobs (1.0 MB)");
    expect(screen.getByTestId("storage-clips-stat")).toHaveTextContent("4 clips (2.0 MB), 3 transcripts");
    expect(screen.getByTestId("storage-db-status")).toHaveTextContent("WAL Mode Connected");
    expect(screen.queryByText(/activate in Phase 18/i)).not.toBeInTheDocument();
  });

  it("5. SettingsPage reflects backend default Whisper model (base)", async () => {
    vi.spyOn(api.transcripts, "getModels").mockResolvedValue({
      models: [],
      default_model: "base",
      cuda_available: true,
      cpu_compute_types: ["int8"],
      cuda_compute_types: ["float16"],
    });

    render(
      <ToastProvider>
        <BackendHealthProvider autoPoll={false}>
          <MemoryRouter>
            <SettingsPage />
          </MemoryRouter>
        </BackendHealthProvider>
      </ToastProvider>
    );

    fireEvent.click(screen.getByRole("tab", { name: /Transcription Defaults/i }));
    expect(await screen.findByTestId("settings-default-whisper-model")).toHaveTextContent(
      "Default Model: Faster-Whisper base (Float16 CUDA)"
    );
  });

  it("6. StoragePage ignores React StrictMode mount-1 AbortError without flashing error alert", async () => {
    vi.spyOn(api.system, "getDashboard").mockImplementation(
      (signal?: AbortSignal) =>
        new Promise((resolve, reject) => {
          const rejectOnAbort = () => {
            const abortErr = new Error("canceled");
            abortErr.name = "AbortError";
            reject(abortErr);
          };
          if (signal?.aborted) {
            rejectOnAbort();
            return;
          }
          signal?.addEventListener("abort", rejectOnAbort, { once: true });
          queueMicrotask(() => {
            if (signal?.aborted) {
              return;
            }
            resolve({
              counts: {
                total_videos: 1,
                total_clips: 1,
                active_jobs: 0,
                completed_exports: 1,
                total_transcripts: 1,
                total_highlights: 1,
              },
              storage: {
                ssd_free_gb: 67.8,
                ssd_total_gb: 475.0,
                clipsly_storage_bytes: 10_485_760,
                storage_path: "storage",
                is_critical: false,
              },
              hardware: {
                gpu_vram_used_mb: 1200,
                gpu_vram_total_mb: 4096,
                gpu_vram_free_mb: 2896,
                gpu_utilization_percent: 5,
                cpu_load_percent: 20,
                system_ram_used_gb: 8,
                system_ram_total_gb: 16,
                ssd_free_space_gb: 67.8,
              },
              system: {
                status: "healthy",
                version: "1.0.0",
                database_connected: true,
                cuda_available: true,
                nvenc_available: false,
                active_jobs_count: 0,
                uptime_seconds: 120,
              },
              recent_videos: [],
              recent_jobs: [],
            });
          });
        })
    );
    vi.spyOn(api.clips, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 100,
      pages: 0,
    });
    vi.spyOn(api.exports, "list").mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      limit: 100,
      pages: 0,
    });

    render(
      <StrictMode>
        <ToastProvider>
          <MemoryRouter>
            <StoragePage />
          </MemoryRouter>
        </ToastProvider>
      </StrictMode>
    );

    expect(await screen.findByTestId("storage-free-readout")).toHaveTextContent("67.8 GB Free");
    expect(screen.getByTestId("storage-db-status")).toHaveTextContent("WAL Mode Connected");
    await waitFor(() => {
      expect(
        screen.queryByText(/Failed to fetch live workstation storage diagnostics/i)
      ).not.toBeInTheDocument();
    });
  });
});
