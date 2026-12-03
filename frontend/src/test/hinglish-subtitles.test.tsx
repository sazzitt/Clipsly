import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { BackendHealthProvider } from "../components/providers/BackendHealthProvider";
import { ToastProvider } from "../components/ui/toast";
import { AiAutoClipsPanel } from "../features/clips/components/AiAutoClipsPanel";
import { SettingsPage } from "../features/settings/SettingsPage";
import { SubtitleEventEditor } from "../features/subtitles/components/SubtitleEventEditor";
import { api } from "../services/api";

describe("V1.2 Hinglish & Multilingual Subtitle UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("defaults AI Auto Clips subtitle language to Hinglish and passes explicit mode on run", async () => {
    vi.spyOn(api.aiClips, "listBatches").mockResolvedValue([]);
    vi.spyOn(api.subtitles, "getLanguages").mockResolvedValue({
      languages: [
        { id: "hinglish", label: "Hinglish (Roman Script)", description: "Default" },
        { id: "english", label: "English", description: "English" },
        { id: "hindi", label: "Hindi (Devanagari)", description: "Hindi" },
        { id: "auto", label: "Auto Detect", description: "Auto" },
      ],
      default_language: "hinglish",
      total: 4,
    });
    const runSpy = vi.spyOn(api.aiClips, "run").mockResolvedValue({
      id: "b-1",
      video_id: "vid-1",
      status: "QUEUED",
      current_stage: "Queued",
      progress_percent: 0,
      desired_clip_count: 5,
      clip_duration_preset: "30-60",
      min_highlight_score: 50,
      conversion_mode: "BLUR_PAD",
      subtitle_enabled: true,
      subtitle_style_preset: "KARAOKE_AMBER",
      subtitle_language: "hindi",
      auto_generate_clips: true,
      force_cpu: false,
      total_candidates: 0,
      selected_count: 0,
      completed_clips_count: 0,
      failed_clips_count: 0,
      items: [],
    });

    render(
      <MemoryRouter>
        <ToastProvider>
          <AiAutoClipsPanel videoId="vid-1" hasAudio={true} durationSeconds={600} />
        </ToastProvider>
      </MemoryRouter>
    );

    const select = (await screen.findByTestId("ai-subtitle-language-select")) as HTMLSelectElement;
    expect(select.value).toBe("hinglish");

    fireEvent.change(select, { target: { value: "hindi" } });
    expect(select.value).toBe("hindi");

    fireEvent.click(screen.getByTestId("ai-generate-clips-btn"));
    await waitFor(() => expect(runSpy).toHaveBeenCalledTimes(1));
    expect(runSpy.mock.calls[0][1]?.subtitle_language).toBe("hindi");
  });

  it("displays and saves persistent default subtitle language in SettingsPage", async () => {
    vi.spyOn(api.transcripts, "getModels").mockResolvedValue({
      models: [],
      default_model: "base",
      cuda_available: true,
      detected_gpu: "RTX 3050",
      cuda_compute_types: ["float16"],
      cpu_compute_types: ["int8"],
    });
    vi.spyOn(api.subtitles, "getLanguages").mockResolvedValue({
      languages: [],
      default_language: "hinglish",
      total: 4,
    });
    vi.spyOn(api.system, "getHealth").mockResolvedValue({
      status: "healthy",
      version: "1.0.0",
      database_connected: true,
      cuda_available: true,
      nvenc_available: false,
      active_jobs_count: 0,
      uptime_seconds: 10,
    });
    const updateSpy = vi
      .spyOn(api.system, "updateSetting")
      .mockResolvedValue({ success: true, setting: { key: "subtitle.default_language", value: "hindi" } });

    render(
      <MemoryRouter>
        <BackendHealthProvider>
          <ToastProvider>
            <SettingsPage />
          </ToastProvider>
        </BackendHealthProvider>
      </MemoryRouter>
    );

    // Navigate to Transcription Defaults tab
    fireEvent.click(screen.getByRole("tab", { name: /Transcription Defaults/i }));
    const langSelect = (await screen.findByTestId("settings-subtitle-language-select")) as HTMLSelectElement;
    expect(langSelect.value).toBe("hinglish");

    fireEvent.change(langSelect, { target: { value: "hindi" } });
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy).toHaveBeenCalledWith(
      expect.objectContaining({ key: "subtitle.default_language", value: "hindi" })
    );
    expect(await screen.findByTestId("settings-subtitle-lang-status")).toHaveTextContent(/Saved/i);
  });

  it("highlights flagged Needs Review events and original transcript reference in SubtitleEventEditor", () => {
    render(
      <SubtitleEventEditor
        selectedEvent={{
          id: "ev-1",
          sequence_index: 0,
          start_ms: 0,
          end_ms: 2500,
          text: "Guys आज हम प्रोजेक्ट 你好",
          original_text: "Guys आज हम प्रोजेक्ट 你好",
          words: [],
          style_name: "Default",
          is_modified: false,
          needs_review: true,
          review_reason: "Unexpected CJK characters detected in transcript; preserved original text for review.",
        }}
        clipDurationMs={5000}
        currentTimeMs={500}
        canUndo={false}
        canRedo={false}
        onUndo={vi.fn()}
        onRedo={vi.fn()}
        onUpdateText={vi.fn()}
        onUpdateTiming={vi.fn()}
        onSplitEvent={vi.fn()}
        onMergeWithNext={vi.fn()}
        onDeleteEvent={vi.fn()}
        onCreateEvent={vi.fn()}
        onSave={vi.fn()}
        hasUnsavedChanges={false}
        isSaving={false}
        nextEventExists={false}
      />
    );

    expect(screen.getByTestId("subtitle-event-needs-review-badge")).toBeInTheDocument();
    expect(screen.getByTestId("subtitle-original-transcript-ref")).toHaveTextContent(
      /Unexpected CJK characters detected/i
    );
    expect(screen.getByTestId("subtitle-original-transcript-ref")).toHaveTextContent(
      /Original Transcript:/i
    );
  });
});
