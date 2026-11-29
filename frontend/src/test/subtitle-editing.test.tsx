import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { SubtitleEventEditor } from "../features/subtitles/components/SubtitleEventEditor";
import { SubtitleLiveOverlay } from "../features/subtitles/components/SubtitleLiveOverlay";
import { SubtitleEvent, SubtitleStyleConfig } from "../types/api";

const mockEvent: SubtitleEvent = {
  id: "ev-1",
  sequence_index: 0,
  start_ms: 1000,
  end_ms: 4000,
  text: "Welcome to Clipsly Studio!",
  words: [
    { text: "Welcome", start_ms: 1000, end_ms: 1800 },
    { text: "to", start_ms: 1800, end_ms: 2200 },
    { text: "Clipsly", start_ms: 2200, end_ms: 3100 },
    { text: "Studio!", start_ms: 3100, end_ms: 4000 },
  ],
  style_name: "Default",
  is_modified: false,
};

const mockStyleConfig: SubtitleStyleConfig = {
  clip_id: "clip-1",
  track_id: "track-1",
  preset_name: "KARAOKE_AMBER",
  custom_style_overrides: null,
  resolved_style: {
    id: "KARAOKE_AMBER",
    name: "Karaoke Amber",
    description: "Dynamic sweep",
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
  resolved_font: "Arial",
  is_font_fallback: true,
};

describe("Phase 18.5: SubtitleEventEditor Component", () => {
  it("1. renders empty state when no subtitle event is selected", () => {
    const handleCreate = vi.fn();
    render(
      <SubtitleEventEditor
        selectedEvent={null}
        clipDurationMs={10000}
        currentTimeMs={2500}
        canUndo={false}
        canRedo={false}
        onUndo={vi.fn()}
        onRedo={vi.fn()}
        onUpdateText={vi.fn()}
        onUpdateTiming={vi.fn()}
        onSplitEvent={vi.fn()}
        onMergeWithNext={vi.fn()}
        onDeleteEvent={vi.fn()}
        onCreateEvent={handleCreate}
        onSave={vi.fn()}
        hasUnsavedChanges={false}
        isSaving={false}
        nextEventExists={false}
      />
    );

    expect(screen.getByTestId("subtitle-event-editor-empty")).toBeInTheDocument();
    expect(screen.getByText("No Subtitle Event Selected")).toBeInTheDocument();

    const addBtn = screen.getByTestId("add-subtitle-at-playhead");
    fireEvent.click(addBtn);
    expect(handleCreate).toHaveBeenCalledWith(2500, 5500, "New subtitle caption");
  });

  it("2. renders selected event with text and start/end time inputs", () => {
    render(
      <SubtitleEventEditor
        selectedEvent={mockEvent}
        clipDurationMs={10000}
        currentTimeMs={2000}
        canUndo={true}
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
        hasUnsavedChanges={true}
        isSaving={false}
        nextEventExists={true}
      />
    );

    expect(screen.getByTestId("subtitle-event-editor")).toBeInTheDocument();
    expect(screen.getByText("#1")).toBeInTheDocument();
    expect(screen.getByText("3.00s (3000ms)")).toBeInTheDocument();
    expect(screen.getByText("Unsaved")).toBeInTheDocument();

    const textarea = screen.getByTestId("subtitle-text-input");
    expect(textarea).toHaveValue("Welcome to Clipsly Studio!");

    const startInput = screen.getByTestId("subtitle-start-input");
    expect(startInput).toHaveValue(1000);

    const endInput = screen.getByTestId("subtitle-end-input");
    expect(endInput).toHaveValue(4000);
  });

  it("3. handles text edit and fires onUpdateText", () => {
    const handleUpdateText = vi.fn();
    render(
      <SubtitleEventEditor
        selectedEvent={mockEvent}
        clipDurationMs={10000}
        currentTimeMs={2000}
        canUndo={false}
        canRedo={false}
        onUndo={vi.fn()}
        onRedo={vi.fn()}
        onUpdateText={handleUpdateText}
        onUpdateTiming={vi.fn()}
        onSplitEvent={vi.fn()}
        onMergeWithNext={vi.fn()}
        onDeleteEvent={vi.fn()}
        onCreateEvent={vi.fn()}
        onSave={vi.fn()}
        hasUnsavedChanges={false}
        isSaving={false}
        nextEventExists={true}
      />
    );

    const textarea = screen.getByTestId("subtitle-text-input");
    fireEvent.change(textarea, { target: { value: "Updated subtitle text!" } });

    expect(handleUpdateText).toHaveBeenCalledWith("ev-1", "Updated subtitle text!");
  });

  it("4. handles split, merge, and delete buttons", () => {
    const handleSplit = vi.fn();
    const handleMerge = vi.fn();
    const handleDelete = vi.fn();

    render(
      <SubtitleEventEditor
        selectedEvent={mockEvent}
        clipDurationMs={10000}
        currentTimeMs={2500} // Inside event: 1000 to 4000
        canUndo={false}
        canRedo={false}
        onUndo={vi.fn()}
        onRedo={vi.fn()}
        onUpdateText={vi.fn()}
        onUpdateTiming={vi.fn()}
        onSplitEvent={handleSplit}
        onMergeWithNext={handleMerge}
        onDeleteEvent={handleDelete}
        onCreateEvent={vi.fn()}
        onSave={vi.fn()}
        hasUnsavedChanges={false}
        isSaving={false}
        nextEventExists={true}
      />
    );

    const splitBtn = screen.getByTestId("editor-split-btn");
    fireEvent.click(splitBtn);
    expect(handleSplit).toHaveBeenCalledWith("ev-1", 2500);

    const mergeBtn = screen.getByTestId("editor-merge-btn");
    fireEvent.click(mergeBtn);
    expect(handleMerge).toHaveBeenCalledWith("ev-1");

    const deleteBtn = screen.getByTestId("editor-delete-btn");
    fireEvent.click(deleteBtn);
    expect(handleDelete).toHaveBeenCalledWith("ev-1");
  });

  it("5. validates invalid timing and shows error message", () => {
    render(
      <SubtitleEventEditor
        selectedEvent={mockEvent}
        clipDurationMs={10000}
        currentTimeMs={2000}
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
        nextEventExists={true}
      />
    );

    const startInput = screen.getByTestId("subtitle-start-input");
    // Change start to 5000 (which is > end_ms 4000)
    fireEvent.change(startInput, { target: { value: "5000" } });

    expect(screen.getByText("End time must be greater than start time.")).toBeInTheDocument();
  });
});

describe("Phase 18.5: SubtitleLiveOverlay Component", () => {
  it("6. renders active subtitle event text synchronized with current time", () => {
    render(
      <SubtitleLiveOverlay
        events={[mockEvent]}
        currentTimeMs={2500} // Active inside mockEvent
        styleConfig={mockStyleConfig}
        containerWidth={340}
        containerHeight={604}
      />
    );

    expect(screen.getByTestId("subtitle-live-overlay")).toBeInTheDocument();
    expect(screen.getByText("Welcome")).toBeInTheDocument();
    expect(screen.getByText("Clipsly")).toBeInTheDocument();
    expect(screen.getByTestId("active-karaoke-word")).toHaveTextContent("Clipsly");
  });

  it("7. returns null when no subtitle event is active at current time", () => {
    const { container } = render(
      <SubtitleLiveOverlay
        events={[mockEvent]}
        currentTimeMs={500} // Before mockEvent start_ms (1000)
        styleConfig={mockStyleConfig}
        containerWidth={340}
        containerHeight={604}
      />
    );

    expect(container.firstChild).toBeNull();
  });
});
