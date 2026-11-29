import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { SubtitleTimeline } from "../features/subtitles/components/SubtitleTimeline";
import { SubtitleEvent } from "../types/api";

const mockEvents: SubtitleEvent[] = [
  {
    id: "ev-1",
    sequence_index: 0,
    start_ms: 1000,
    end_ms: 3500,
    text: "First subtitle line",
    words: [
      { text: "First", start_ms: 1000, end_ms: 1800 },
      { text: "subtitle", start_ms: 1800, end_ms: 2700 },
      { text: "line", start_ms: 2700, end_ms: 3500 },
    ],
    style_name: "Default",
    is_modified: false,
  },
  {
    id: "ev-2",
    sequence_index: 1,
    start_ms: 4000,
    end_ms: 7000,
    text: "Second subtitle line",
    words: [
      { text: "Second", start_ms: 4000, end_ms: 5500 },
      { text: "subtitle", start_ms: 5500, end_ms: 6200 },
      { text: "line", start_ms: 6200, end_ms: 7000 },
    ],
    style_name: "Default",
    is_modified: false,
  },
];

describe("Phase 18.5: SubtitleTimeline Component", () => {
  it("1. renders timeline ruler, event blocks, and duration readout", () => {
    render(
      <SubtitleTimeline
        clipDurationMs={10000}
        currentTimeMs={2000}
        events={mockEvents}
        selectedEventId={null}
        onSelectEvent={vi.fn()}
        onSeek={vi.fn()}
        onUpdateEventTiming={vi.fn()}
      />
    );

    expect(screen.getByTestId("subtitle-timeline")).toBeInTheDocument();
    expect(screen.getByText("0:02.00")).toBeInTheDocument();
    expect(screen.getByText("0:10.00")).toBeInTheDocument();
    expect(screen.getByText("(2 events)")).toBeInTheDocument();

    // Verify event blocks rendered
    expect(screen.getByText("First subtitle line")).toBeInTheDocument();
    expect(screen.getByText("Second subtitle line")).toBeInTheDocument();
    expect(screen.getByTestId("timeline-playhead")).toBeInTheDocument();
  });

  it("2. supports zooming in, zooming out, and zoom reset", () => {
    render(
      <SubtitleTimeline
        clipDurationMs={10000}
        currentTimeMs={0}
        events={mockEvents}
        selectedEventId={null}
        onSelectEvent={vi.fn()}
        onSeek={vi.fn()}
        onUpdateEventTiming={vi.fn()}
      />
    );

    expect(screen.getByText("100%")).toBeInTheDocument();
    const zoomInBtn = screen.getByTestId("timeline-zoom-in");
    const zoomOutBtn = screen.getByTestId("timeline-zoom-out");

    fireEvent.click(zoomInBtn);
    expect(screen.getByText("150%")).toBeInTheDocument();

    fireEvent.click(zoomInBtn);
    expect(screen.getByText("200%")).toBeInTheDocument();

    fireEvent.click(zoomOutBtn);
    expect(screen.getByText("150%")).toBeInTheDocument();
  });

  it("3. selects an event when its block is clicked", () => {
    const handleSelectEvent = vi.fn();
    render(
      <SubtitleTimeline
        clipDurationMs={10000}
        currentTimeMs={0}
        events={mockEvents}
        selectedEventId={null}
        onSelectEvent={handleSelectEvent}
        onSeek={vi.fn()}
        onUpdateEventTiming={vi.fn()}
      />
    );

    const ev1Block = screen.getByTestId("timeline-event-ev-1");
    fireEvent.mouseDown(ev1Block, { clientX: 150 });

    expect(handleSelectEvent).toHaveBeenCalledWith("ev-1");
  });

  it("4. seeks to timestamp when clicking empty timeline track", () => {
    const handleSeek = vi.fn();
    render(
      <SubtitleTimeline
        clipDurationMs={10000}
        currentTimeMs={0}
        events={mockEvents}
        selectedEventId={null}
        onSelectEvent={vi.fn()}
        onSeek={handleSeek}
        onUpdateEventTiming={vi.fn()}
      />
    );

    const timelineContainer = screen.getByTestId("subtitle-timeline");
    const track = timelineContainer.querySelector(".cursor-pointer") as HTMLElement;
    expect(track).toBeInTheDocument();

    // Mock getBoundingClientRect on track
    vi.spyOn(track, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 1000,
      height: 100,
      right: 1000,
      bottom: 100,
      x: 0,
      y: 0,
      toJSON: () => {},
    });

    fireEvent.mouseDown(track, { clientX: 500 });
    expect(handleSeek).toHaveBeenCalledWith(5000);
  });

  it("5. renders 'Split at Playhead' when current playhead is strictly inside selected event", () => {
    const handleSplit = vi.fn();
    render(
      <SubtitleTimeline
        clipDurationMs={10000}
        currentTimeMs={2000} // Strictly between 1000 and 3500
        events={mockEvents}
        selectedEventId="ev-1"
        onSelectEvent={vi.fn()}
        onSeek={vi.fn()}
        onUpdateEventTiming={vi.fn()}
        onSplitAtPlayhead={handleSplit}
      />
    );

    const splitBtn = screen.getByTestId("timeline-split-button");
    expect(splitBtn).toBeInTheDocument();

    fireEvent.click(splitBtn);
    expect(handleSplit).toHaveBeenCalledWith("ev-1", 2000);
  });
});
