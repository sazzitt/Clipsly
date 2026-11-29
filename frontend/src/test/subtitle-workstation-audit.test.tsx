import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, renderHook, act, waitFor } from "@testing-library/react";
import {
  useSubtitleWorkstation,
  MAX_SUBTITLE_HISTORY,
} from "../features/subtitles/hooks/useSubtitleWorkstation";
import { SubtitleLiveOverlay } from "../features/subtitles/components/SubtitleLiveOverlay";
import { SubtitleEventEditor } from "../features/subtitles/components/SubtitleEventEditor";
import { api } from "../services/api";
import { SubtitleEvent, SubtitleStyleConfig, SubtitleTrack } from "../types/api";

const initialEvents: SubtitleEvent[] = [
  {
    id: "ev-1",
    sequence_index: 0,
    start_ms: 500,
    end_ms: 2500,
    text: "Hello Clipsly world",
    style_name: "Default",
    is_modified: false,
    words: [
      { text: "Hello", start_ms: 500, end_ms: 1100 },
      { text: "Clipsly", start_ms: 1100, end_ms: 1800 },
      { text: "world", start_ms: 1800, end_ms: 2500 },
    ],
  },
  {
    id: "ev-2",
    sequence_index: 1,
    start_ms: 3000,
    end_ms: 5500,
    text: "AI video editor",
    style_name: "Default",
    is_modified: false,
    words: [
      { text: "AI", start_ms: 3000, end_ms: 3700 },
      { text: "video", start_ms: 3700, end_ms: 4600 },
      { text: "editor", start_ms: 4600, end_ms: 5500 },
    ],
  },
];

const mockTrack: SubtitleTrack = {
  id: "track-1",
  clip_id: "clip-1",
  preset_name: "KARAOKE_AMBER",
  is_enabled: true,
  is_active: true,
  language: "en",
  compile_status: "COMPILED",
  event_count: 2,
  events: initialEvents,
  created_at: "2026-11-29T00:00:00Z",
};

const mockStyleConfig: SubtitleStyleConfig = {
  clip_id: "clip-1",
  track_id: "track-1",
  preset_name: "KARAOKE_AMBER",
  custom_style_overrides: null,
  resolved_font: "Arial",
  is_font_fallback: false,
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

describe("Phase 18.5.1: Subtitle Workstation Integration & Audit Tests", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api.subtitles, "getClipStyle").mockResolvedValue(mockStyleConfig);
    vi.spyOn(api.subtitles, "getTrack").mockResolvedValue(mockTrack);
  });

  it("supports edit, split, merge, delete, undo/redo, dirty-state tracking, and atomic saveAll", async () => {
    const batchSpy = vi.spyOn(api.subtitles, "batchUpdateEvents").mockResolvedValue({
      ...mockTrack,
      events: [
        {
          ...initialEvents[0],
          text: "Edited Line 1",
          is_modified: true,
        },
      ],
      event_count: 1,
    });

    const { result } = renderHook(() =>
      useSubtitleWorkstation({ clipId: "clip-1", clipDurationMs: 10000 })
    );

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.events).toHaveLength(2);
    expect(result.current.hasUnsavedChanges).toBe(false);
    expect(result.current.canUndo).toBe(false);

    // 1. Edit text -> dirty becomes true, words update locally
    act(() => {
      result.current.updateEventText("ev-1", "Edited Hello Clipsly");
    });
    expect(result.current.hasUnsavedChanges).toBe(true);
    expect(result.current.canUndo).toBe(true);
    expect(result.current.events[0].text).toBe("Edited Hello Clipsly");

    // 2. Undo all the way back -> dirty resets cleanly to false
    act(() => {
      result.current.undo();
    });
    expect(result.current.events[0].text).toBe("Hello Clipsly world");
    expect(result.current.hasUnsavedChanges).toBe(false);

    // 3. Redo -> dirty restores to true
    act(() => {
      result.current.redo();
    });
    expect(result.current.events[0].text).toBe("Edited Hello Clipsly");
    expect(result.current.hasUnsavedChanges).toBe(true);

    // 4. Split ev-1 at 1500ms -> creates 2 parts cleanly -> total 3 events
    act(() => {
      result.current.splitEvent("ev-1", 1500);
    });
    expect(result.current.events).toHaveLength(3);
    expect(result.current.events[0].end_ms).toBe(1500);
    expect(result.current.events[1].start_ms).toBe(1500);

    // 5. Undo split -> back to 2 events
    act(() => {
      result.current.undo();
    });
    expect(result.current.events).toHaveLength(2);

    // 6. Merge ev-1 and ev-2 -> 1 event
    act(() => {
      result.current.mergeEvents(["ev-1", "ev-2"]);
    });
    expect(result.current.events).toHaveLength(1);
    expect(result.current.events[0].start_ms).toBe(500);
    expect(result.current.events[0].end_ms).toBe(5500);

    // 7. Delete the remaining event -> 0 events, undo still works!
    act(() => {
      result.current.deleteEvent("ev-1");
    });
    expect(result.current.events).toHaveLength(0);

    act(() => {
      result.current.undo();
    });
    expect(result.current.events).toHaveLength(1);

    // 8. Save via batchUpdateEvents with replace_all: true
    let savedOk = false;
    await act(async () => {
      savedOk = await result.current.saveAll();
    });
    expect(savedOk).toBe(true);
    expect(batchSpy).toHaveBeenCalledWith(
      "clip-1",
      expect.objectContaining({ replace_all: true })
    );
    expect(result.current.hasUnsavedChanges).toBe(false);
  });

  it("enforces MAX_SUBTITLE_HISTORY = 30 cap and ignores intermediate drag ticks until commitHistorySnapshot", async () => {
    const { result } = renderHook(() =>
      useSubtitleWorkstation({ clipId: "clip-1", clipDurationMs: 10000 })
    );
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    // Simulate 40 continuous drag ticks with commitHistory=false
    for (let i = 1; i <= 40; i++) {
      act(() => {
        result.current.updateEventTiming("ev-1", 500 + i * 5, 2500 + i * 5, false);
      });
    }
    // Undo stack must still only have initial state (length 1) until mouseup commit!
    expect(result.current.historyLength).toBe(1);

    act(() => {
      result.current.commitHistorySnapshot();
    });
    expect(result.current.historyLength).toBe(2);

    // Perform 35 discrete text edits -> historyLength stays capped at 30
    for (let i = 1; i <= 35; i++) {
      act(() => {
        result.current.updateEventText("ev-1", `Edit step ${i}`);
      });
    }
    expect(result.current.historyLength).toBe(MAX_SUBTITLE_HISTORY);
    expect(result.current.historyIndex).toBe(MAX_SUBTITLE_HISTORY - 1);
  });

  it("clamps timeline timing edits to prevent neighbor overlap", async () => {
    const { result } = renderHook(() =>
      useSubtitleWorkstation({ clipId: "clip-1", clipDurationMs: 10000 })
    );
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    // Try expanding ev-1 [500, 2500] past ev-2 [3000, 5500]
    act(() => {
      result.current.updateEventTiming("ev-1", 500, 4200);
    });
    // Must clamp at ev-2.start_ms (3000)
    expect(result.current.events[0].end_ms).toBe(3000);
  });

  it("renders none, k, and kf karaoke modes accurately in SubtitleLiveOverlay", () => {
    // 1. Mode: none -> plain unified text
    const noneStyle: SubtitleStyleConfig = {
      ...mockStyleConfig,
      resolved_style: { ...mockStyleConfig.resolved_style, karaoke_mode: "none" },
    };
    const { rerender } = render(
      <SubtitleLiveOverlay
        events={initialEvents}
        currentTimeMs={1450}
        styleConfig={noneStyle}
      />
    );
    expect(screen.getByText("Hello Clipsly world")).toBeInTheDocument();

    // 2. Mode: k -> instant highlight
    const kStyle: SubtitleStyleConfig = {
      ...mockStyleConfig,
      resolved_style: { ...mockStyleConfig.resolved_style, karaoke_mode: "k" },
    };
    rerender(
      <SubtitleLiveOverlay
        events={initialEvents}
        currentTimeMs={1450}
        styleConfig={kStyle}
      />
    );
    expect(screen.getByTestId("active-karaoke-word")).toHaveTextContent("Clipsly");

    // 3. Mode: kf -> subpixel sweep percentage (1450 - 1100) / (1800 - 1100) = 50.00%
    rerender(
      <SubtitleLiveOverlay
        events={initialEvents}
        currentTimeMs={1450}
        styleConfig={mockStyleConfig}
      />
    );
    const activeWord = screen.getByTestId("active-karaoke-word");
    expect(activeWord).toHaveTextContent("Clipsly");
    expect(activeWord.getAttribute("data-sweep-pct")).toBe("50.00");
    // Ensure DOM text node is NOT duplicated
    expect(screen.getByText("Hello")).toBeInTheDocument();
  });

  it("exposes undo, redo, and save toolbar even in SubtitleEventEditor empty state & allows backspace in ms inputs", () => {
    const onUndo = vi.fn();
    const onSave = vi.fn();

    const { rerender } = render(
      <SubtitleEventEditor
        selectedEvent={null}
        clipDurationMs={10000}
        currentTimeMs={0}
        canUndo={true}
        canRedo={false}
        onUndo={onUndo}
        onRedo={vi.fn()}
        onUpdateText={vi.fn()}
        onUpdateTiming={vi.fn()}
        onSplitEvent={vi.fn()}
        onMergeWithNext={vi.fn()}
        onDeleteEvent={vi.fn()}
        onCreateEvent={vi.fn()}
        onSave={onSave}
        hasUnsavedChanges={true}
        isSaving={false}
        nextEventExists={false}
      />
    );

    expect(screen.getByTestId("editor-undo-btn")).not.toBeDisabled();
    fireEvent.click(screen.getByTestId("editor-undo-btn"));
    expect(onUndo).toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("editor-save-btn"));
    expect(onSave).toHaveBeenCalled();

    // Now test clearing ms input & neighbor overlap warning
    rerender(
      <SubtitleEventEditor
        selectedEvent={initialEvents[1]}
        clipDurationMs={10000}
        currentTimeMs={3500}
        canUndo={true}
        canRedo={false}
        onUndo={onUndo}
        onRedo={vi.fn()}
        onUpdateText={vi.fn()}
        onUpdateTiming={vi.fn()}
        onSplitEvent={vi.fn()}
        onMergeWithNext={vi.fn()}
        onDeleteEvent={vi.fn()}
        onCreateEvent={vi.fn()}
        onSave={onSave}
        hasUnsavedChanges={false}
        isSaving={false}
        nextEventExists={false}
        prevEventEndMs={2500}
      />
    );

    const startInput = screen.getByTestId("subtitle-start-input") as HTMLInputElement;
    // Allow clearing to empty string cleanly while typing
    fireEvent.change(startInput, { target: { value: "" } });
    expect(startInput.value).toBe("");

    // Overlap with prevEventEndMs (2500)
    fireEvent.change(startInput, { target: { value: "2000" } });
    expect(screen.getByTestId("editor-timing-error")).toHaveTextContent("overlap previous event");
  });
});
