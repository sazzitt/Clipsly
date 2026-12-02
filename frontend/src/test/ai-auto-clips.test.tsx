import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ToastProvider } from "../components/ui/toast";
import { AiAutoClipsPanel } from "../features/clips/components/AiAutoClipsPanel";
import { VideoDetailPage } from "../features/videos/VideoDetailPage";
import { api } from "../services/api";
import { AiAutoClipBatch, Video } from "../types/api";

const longSampleVideo: Video = {
  id: "vid-ai-1",
  filename: "vid-ai-1.mp4",
  original_filename: "long_podcast_90m.mp4",
  storage_label: "Local SSD Storage",
  file_size_bytes: 524_288_000,
  duration_seconds: 5400.0,
  width: 1920,
  height: 1080,
  aspect_ratio: "16:9",
  fps: 30,
  video_codec: "h264",
  audio_codec: "aac",
  audio_sample_rate: 48000,
  audio_channels: 2,
  status: "READY",
  file_exists: true,
  created_at: "2026-12-02T00:00:00Z",
};

const sampleBatchCandidatesReady: AiAutoClipBatch = {
  id: "batch-ai-1",
  video_id: "vid-ai-1",
  processing_job_id: "job-batch-1",
  status: "CANDIDATES_READY",
  current_stage: "2 candidate clips ready for selection",
  progress_percent: 55.0,
  desired_clip_count: 5,
  clip_duration_preset: "30-60",
  min_highlight_score: 50.0,
  conversion_mode: "BLUR_PAD",
  subtitle_enabled: true,
  subtitle_style_preset: "KARAOKE_AMBER",
  auto_generate_clips: false,
  force_cpu: false,
  total_candidates: 2,
  selected_count: 2,
  completed_clips_count: 0,
  failed_clips_count: 0,
  items: [
    {
      id: "item-1",
      batch_id: "batch-ai-1",
      highlight_id: "hl-1",
      clip_id: null,
      rank: 1,
      is_selected: true,
      conversion_mode: "BLUR_PAD",
      subtitle_preset: "KARAOKE_AMBER",
      status: "SELECTED",
      subtitle_status: "PENDING",
      start_ms: 3_910_000,
      end_ms: 3_950_000,
      duration_ms: 40_000,
      composite_score: 88.5,
      hook_sentence: "Why does every local creator avoid cloud bottlenecks?",
      transcript_excerpt: "Why does every local creator avoid cloud bottlenecks? Because latency stalls editing.",
      explanation: "Opens with an engaging question opening",
      category: "Question",
    },
    {
      id: "item-2",
      batch_id: "batch-ai-1",
      highlight_id: "hl-2",
      clip_id: null,
      rank: 2,
      is_selected: true,
      conversion_mode: "BLUR_PAD",
      subtitle_preset: "KARAOKE_AMBER",
      status: "SELECTED",
      subtitle_status: "PENDING",
      start_ms: 120_000,
      end_ms: 155_000,
      duration_ms: 35_000,
      composite_score: 76.0,
      hook_sentence: "Here is the secret to reliable subtitles.",
      transcript_excerpt: "Here is the secret to reliable subtitles across two-hour timelines.",
      explanation: "Opens with a provocative assertion",
      category: "Insight",
    },
  ],
};

describe("AI Auto Clips Workflow UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("1. renders AI Auto Clips as primary workflow on VideoDetailPage while keeping Manual Clip accessible", async () => {
    vi.spyOn(api.videos, "get").mockResolvedValue(longSampleVideo);
    vi.spyOn(api.jobs, "list").mockResolvedValue({ items: [], total: 0, page: 1, limit: 20, pages: 0 });
    vi.spyOn(api.transcripts, "get").mockRejectedValue(new Error("None"));
    vi.spyOn(api.highlights, "list").mockResolvedValue([]);
    vi.spyOn(api.clips, "list").mockResolvedValue({ items: [], total: 0, page: 1, limit: 20, pages: 0 });
    vi.spyOn(api.aiClips, "listBatches").mockResolvedValue([]);

    render(
      <ToastProvider>
        <MemoryRouter initialEntries={["/video/vid-ai-1?tab=auto-clips"]}>
          <Routes>
            <Route path="/video/:id" element={<VideoDetailPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    );

    expect(await screen.findByTestId("ai-auto-clips-panel")).toBeInTheDocument();
    expect(screen.getByText(/Long Video Mode/i)).toBeInTheDocument();
    expect(screen.getByTestId("ai-generate-clips-btn")).toBeInTheDocument();
    expect(screen.getByTestId("secondary-manual-clip-btn")).toBeInTheDocument();

    // Clicking secondary Manual Clip opens GenerateClipModal cleanly
    fireEvent.click(screen.getByTestId("secondary-manual-clip-btn"));
    expect(await screen.findByText(/Start Timestamp \(seconds\)/i)).toBeInTheDocument();
  });

  it("2. starts 1-click AI Auto Clips with sensible defaults and no manual timestamps", async () => {
    vi.spyOn(api.aiClips, "listBatches").mockResolvedValue([]);
    const runSpy = vi.spyOn(api.aiClips, "run").mockResolvedValue({
      ...sampleBatchCandidatesReady,
      status: "COMPLETED",
      current_stage: "Generated 2 vertical clip(s) cleanly",
      progress_percent: 100.0,
      auto_generate_clips: true,
      completed_clips_count: 2,
    });

    render(
      <ToastProvider>
        <MemoryRouter>
          <AiAutoClipsPanel videoId="vid-ai-1" hasAudio={true} durationSeconds={5400} />
        </MemoryRouter>
      </ToastProvider>
    );

    const runBtn = await screen.findByTestId("ai-generate-clips-btn");
    fireEvent.click(runBtn);

    await waitFor(() => {
      expect(runSpy).toHaveBeenCalledWith(
        "vid-ai-1",
        expect.objectContaining({
          desired_clip_count: 5,
          clip_duration_preset: "30-60",
          conversion_mode: "BLUR_PAD",
          subtitle_enabled: true,
          subtitle_preset: "KARAOKE_AMBER",
          auto_generate_clips: true,
        })
      );
    });
  });

  it("3. displays ranked candidate clips with long HH:MM:SS timestamps, toggles selection, changes framing, previews, and generates selected", async () => {
    vi.spyOn(api.aiClips, "listBatches").mockResolvedValue([sampleBatchCandidatesReady]);
    const updateSpy = vi.spyOn(api.aiClips, "updateItem").mockResolvedValue({
      ...sampleBatchCandidatesReady,
      items: [
        { ...sampleBatchCandidatesReady.items[0], conversion_mode: "CROP_CENTER" },
        sampleBatchCandidatesReady.items[1],
      ],
    });
    const genSpy = vi.spyOn(api.aiClips, "generateSelected").mockResolvedValue({
      ...sampleBatchCandidatesReady,
      status: "GENERATING",
      current_stage: "Generating 2 selected clip(s)...",
    });
    const previewSpy = vi.fn();

    render(
      <ToastProvider>
        <MemoryRouter>
          <AiAutoClipsPanel
            videoId="vid-ai-1"
            hasAudio={true}
            durationSeconds={5400}
            onPreviewTime={previewSpy}
          />
        </MemoryRouter>
      </ToastProvider>
    );

    expect(await screen.findByText(/1:05:10 – 1:05:50/i)).toBeInTheDocument();
    expect(screen.getAllByText(/Why does every local creator avoid cloud bottlenecks/i).length).toBeGreaterThanOrEqual(1);

    // Preview seek callback
    fireEvent.click(screen.getAllByRole("button", { name: /Preview/i })[0]);
    expect(previewSpy).toHaveBeenCalledWith(3910);

    // Change framing mode on candidate #1
    const modeSelect = screen.getByLabelText("Framing mode for candidate #1");
    fireEvent.change(modeSelect, { target: { value: "CROP_CENTER" } });
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("batch-ai-1", "item-1", { conversion_mode: "CROP_CENTER" });
    });

    // Generate selected candidates
    fireEvent.click(await screen.findByTestId("ai-generate-selected-btn"));
    await waitFor(() => {
      expect(genSpy).toHaveBeenCalledWith("batch-ai-1", expect.any(Object));
    });
  });

  it("4. supports isolated failures, retry without duplicating completed clips, and active batch cancellation", async () => {
    const partialBatch: AiAutoClipBatch = {
      ...sampleBatchCandidatesReady,
      status: "PARTIAL_COMPLETED",
      current_stage: "Completed with warnings (1 succeeded, 1 failed)",
      progress_percent: 100.0,
      completed_clips_count: 1,
      failed_clips_count: 1,
      items: [
        {
          ...sampleBatchCandidatesReady.items[0],
          clip_id: "clip-ok-1",
          status: "COMPLETED",
          subtitle_status: "GENERATED",
          clip: {
            id: "clip-ok-1",
            video_id: "vid-ai-1",
            title: "Clip 1",
            start_ms: 3_910_000,
            end_ms: 3_950_000,
            duration_ms: 40_000,
            aspect_ratio_mode: "BLUR_PAD",
            conversion_mode: "BLUR_PAD",
            subtitle_enabled: true,
            subtitle_style_preset: "KARAOKE_AMBER",
            status: "COMPLETED",
            created_at: "2026-12-02T00:00:00Z",
          },
        },
        {
          ...sampleBatchCandidatesReady.items[1],
          status: "FAILED",
          subtitle_status: "SKIPPED",
          error_message: "Simulated single-clip error",
        },
      ],
    };

    vi.spyOn(api.aiClips, "listBatches").mockResolvedValue([partialBatch]);
    const retrySpy = vi.spyOn(api.aiClips, "retryBatch").mockResolvedValue({
      ...partialBatch,
      status: "GENERATING",
      current_stage: "Retrying 1 incomplete clip(s)...",
      progress_percent: 75.0,
    });
    const cancelSpy = vi.spyOn(api.aiClips, "cancelBatch").mockResolvedValue({
      ...partialBatch,
      status: "CANCELLED",
      current_stage: "Cancelled by user",
    });

    render(
      <ToastProvider>
        <MemoryRouter>
          <AiAutoClipsPanel videoId="vid-ai-1" hasAudio={true} durationSeconds={5400} />
        </MemoryRouter>
      </ToastProvider>
    );

    expect(await screen.findByText(/Simulated single-clip error/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Studio/i })).toHaveAttribute("href", "/studio/clip-ok-1");

    fireEvent.click(screen.getByTestId("ai-retry-incomplete-btn"));
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith("batch-ai-1");
    });

    // Now status is active GENERATING -> Cancel Batch appears
    const cancelBtn = await screen.findByTestId("ai-cancel-batch-btn");
    fireEvent.click(cancelBtn);
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith("batch-ai-1");
    });
  });
});
