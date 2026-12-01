import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ZoomIn,
  ZoomOut,
  RotateCcw,
  Scissors,
  Clock,
  Sparkles,
} from "lucide-react";
import { SubtitleEvent } from "../../../types/api";
import { Button } from "../../../components/ui/button";

export interface SubtitleTimelineProps {
  clipDurationMs: number;
  currentTimeMs: number;
  events: SubtitleEvent[];
  selectedEventId: string | null;
  onSelectEvent: (eventId: string | null) => void;
  onSeek: (timeMs: number) => void;
  onUpdateEventTiming: (
    eventId: string,
    startMs: number,
    endMs: number,
    commitHistory?: boolean
  ) => void;
  onCommitTimingChange?: () => void;
  onSplitAtPlayhead?: (eventId: string, splitMs: number) => void;
  sourceDurationMs?: number | null;
  clipStartMs?: number;
  clipEndMs?: number;
  clipTitle?: string;
  onChangeClipBounds?: (startMs: number, endMs: number, commitHistory?: boolean) => void;
  onCommitClipBounds?: () => void;
}

function formatTimecode(ms: number): string {
  const totalSeconds = Math.max(0, ms) / 1000;
  const mins = Math.floor(totalSeconds / 60);
  const secs = (totalSeconds % 60).toFixed(2);
  const paddedSecs = totalSeconds % 60 < 10 ? `0${secs}` : secs;
  return `${mins}:${paddedSecs}`;
}

export const SubtitleTimeline: React.FC<SubtitleTimelineProps> = ({
  clipDurationMs,
  currentTimeMs,
  events,
  selectedEventId,
  onSelectEvent,
  onSeek,
  onUpdateEventTiming,
  onCommitTimingChange,
  onSplitAtPlayhead,
  sourceDurationMs,
  clipStartMs,
  clipEndMs,
  clipTitle,
  onChangeClipBounds,
  onCommitClipBounds,
}) => {
  const [zoomPercent, setZoomPercent] = useState<number>(100);
  const trackRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const sourceTrimRef = useRef<HTMLDivElement>(null);

  const draggingRef = useRef<{
    type:
      | "move"
      | "resize-left"
      | "resize-right"
      | "scrub"
      | "clip-move"
      | "clip-resize-start"
      | "clip-resize-end";
    eventId?: string;
    initialMouseX: number;
    initialStartMs: number;
    initialEndMs: number;
    minBoundMs: number;
    maxBoundMs: number;
    didModifyTiming: boolean;
  } | null>(null);

  // Zoom controls (100% - 600%)
  const handleZoomIn = () => setZoomPercent((prev) => Math.min(600, prev + 50));
  const handleZoomOut = () => setZoomPercent((prev) => Math.max(100, prev - 50));
  const handleZoomReset = () => setZoomPercent(100);

  const getMsFromClientX = useCallback(
    (clientX: number): number => {
      if (!trackRef.current) return 0;
      const rect = trackRef.current.getBoundingClientRect();
      if (rect.width <= 0) return 0;
      const relativeX = Math.max(0, Math.min(rect.width, clientX - rect.left));
      const ratio = relativeX / rect.width;
      return Math.round(ratio * clipDurationMs);
    },
    [clipDurationMs]
  );

  // Scrub timeline on ruler/track click
  const handleTrackMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest("[data-event-block]")) return;
    const ms = getMsFromClientX(e.clientX);
    onSeek(ms);

    draggingRef.current = {
      type: "scrub",
      initialMouseX: e.clientX,
      initialStartMs: ms,
      initialEndMs: ms,
      minBoundMs: 0,
      maxBoundMs: clipDurationMs,
      didModifyTiming: false,
    };
  };

  // Drag start on event block (compute non-overlap neighbor bounds at drag start)
  const handleEventMouseDown = (
    e: React.MouseEvent,
    event: SubtitleEvent,
    type: "move" | "resize-left" | "resize-right"
  ) => {
    e.stopPropagation();
    onSelectEvent(event.id);

    const sorted = [...events].sort((a, b) => a.start_ms - b.start_ms);
    const idx = sorted.findIndex((item) => item.id === event.id);
    const prevEnd = idx > 0 ? sorted[idx - 1].end_ms : 0;
    const nextStart =
      idx >= 0 && idx < sorted.length - 1 ? sorted[idx + 1].start_ms : clipDurationMs;

    draggingRef.current = {
      type,
      eventId: event.id,
      initialMouseX: e.clientX,
      initialStartMs: event.start_ms,
      initialEndMs: event.end_ms,
      minBoundMs: Math.max(0, prevEnd),
      maxBoundMs: Math.min(clipDurationMs, nextStart),
      didModifyTiming: false,
    };
  };

  const nudgeClipTrimKeyDown = (
    e: React.KeyboardEvent,
    type: "clip-move" | "clip-resize-start" | "clip-resize-end"
  ) => {
    if (
      !onChangeClipBounds ||
      !sourceDurationMs ||
      sourceDurationMs <= 0 ||
      clipStartMs === undefined ||
      clipEndMs === undefined
    ) {
      return;
    }
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    e.stopPropagation();

    const stepMs = e.shiftKey ? 1000 : 100;
    const delta = e.key === "ArrowRight" ? stepMs : -stepMs;
    const minClipDuration = 5000;

    if (type === "clip-move") {
      const span = clipEndMs - clipStartMs;
      let nextStart = Math.max(0, clipStartMs + delta);
      let nextEnd = nextStart + span;
      if (nextEnd > sourceDurationMs) {
        nextEnd = sourceDurationMs;
        nextStart = Math.max(0, nextEnd - span);
      }
      onChangeClipBounds(nextStart, nextEnd, true);
    } else if (type === "clip-resize-start") {
      const maxAllowedStart = Math.max(0, clipEndMs - minClipDuration);
      const nextStart = Math.max(0, Math.min(maxAllowedStart, clipStartMs + delta));
      onChangeClipBounds(nextStart, clipEndMs, true);
    } else if (type === "clip-resize-end") {
      const minAllowedEnd = Math.min(sourceDurationMs, clipStartMs + minClipDuration);
      const nextEnd = Math.min(sourceDurationMs, Math.max(minAllowedEnd, clipEndMs + delta));
      onChangeClipBounds(clipStartMs, nextEnd, true);
    }
  };

  const nudgeSubtitleKeyDown = (
    e: React.KeyboardEvent,
    ev: SubtitleEvent,
    type: "move" | "resize-left" | "resize-right"
  ) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    e.stopPropagation();
    const stepMs = e.shiftKey ? 1000 : 100;
    const delta = e.key === "ArrowRight" ? stepMs : -stepMs;
    if (type === "move") {
      const span = ev.end_ms - ev.start_ms;
      const nextStart = Math.max(0, ev.start_ms + delta);
      onUpdateEventTiming(ev.id, nextStart, nextStart + span, true);
    } else if (type === "resize-left") {
      onUpdateEventTiming(ev.id, Math.max(0, ev.start_ms + delta), ev.end_ms, true);
    } else {
      onUpdateEventTiming(ev.id, ev.start_ms, Math.max(ev.start_ms + 50, ev.end_ms + delta), true);
    }
  };

  const handleClipTrimMouseDown = (
    e: React.MouseEvent,
    type: "clip-move" | "clip-resize-start" | "clip-resize-end"
  ) => {
    if (
      !onChangeClipBounds ||
      !sourceDurationMs ||
      sourceDurationMs <= 0 ||
      clipStartMs === undefined ||
      clipEndMs === undefined
    ) {
      return;
    }
    e.stopPropagation();
    draggingRef.current = {
      type,
      initialMouseX: e.clientX,
      initialStartMs: clipStartMs,
      initialEndMs: clipEndMs,
      minBoundMs: 0,
      maxBoundMs: sourceDurationMs,
      didModifyTiming: false,
    };
  };

  // Global mousemove and mouseup listeners for smooth drag & scrub interactions
  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      if (!draggingRef.current) return;
      const {
        type,
        eventId,
        initialMouseX,
        initialStartMs,
        initialEndMs,
        minBoundMs,
        maxBoundMs,
      } = draggingRef.current;

      const isClipDrag =
        type === "clip-move" ||
        type === "clip-resize-start" ||
        type === "clip-resize-end";

      if (isClipDrag) {
        if (!sourceTrimRef.current || !onChangeClipBounds || !sourceDurationMs || sourceDurationMs <= 0) {
          return;
        }
        const trimWidth = sourceTrimRef.current.getBoundingClientRect().width;
        if (trimWidth <= 0) return;

        const deltaMs = Math.round(((e.clientX - initialMouseX) / trimWidth) * sourceDurationMs);
        const minClipDuration = 5000;

        if (type === "clip-move") {
          const span = initialEndMs - initialStartMs;
          let newStart = initialStartMs + deltaMs;
          let newEnd = newStart + span;
          if (newStart < minBoundMs) {
            newStart = minBoundMs;
            newEnd = newStart + span;
          }
          if (newEnd > maxBoundMs) {
            newEnd = maxBoundMs;
            newStart = Math.max(minBoundMs, newEnd - span);
          }
          if (newStart !== initialStartMs || newEnd !== initialEndMs) {
            draggingRef.current.didModifyTiming = true;
          }
          onChangeClipBounds(newStart, newEnd, false);
        } else if (type === "clip-resize-start") {
          const maxAllowedStart = Math.max(minBoundMs, initialEndMs - minClipDuration);
          const newStart = Math.max(minBoundMs, Math.min(maxAllowedStart, initialStartMs + deltaMs));
          if (newStart !== initialStartMs) {
            draggingRef.current.didModifyTiming = true;
          }
          onChangeClipBounds(newStart, initialEndMs, false);
        } else if (type === "clip-resize-end") {
          const minAllowedEnd = Math.min(maxBoundMs, initialStartMs + minClipDuration);
          const newEnd = Math.min(maxBoundMs, Math.max(minAllowedEnd, initialEndMs + deltaMs));
          if (newEnd !== initialEndMs) {
            draggingRef.current.didModifyTiming = true;
          }
          onChangeClipBounds(initialStartMs, newEnd, false);
        }
        return;
      }

      if (!trackRef.current) return;
      const trackWidth = trackRef.current.getBoundingClientRect().width;
      if (trackWidth <= 0) return;

      const deltaX = e.clientX - initialMouseX;
      const deltaMs = Math.round((deltaX / trackWidth) * clipDurationMs);

      if (type === "scrub") {
        const ms = getMsFromClientX(e.clientX);
        onSeek(ms);
      } else if (type === "move" && eventId) {
        const duration = initialEndMs - initialStartMs;
        let newStart = initialStartMs + deltaMs;
        let newEnd = newStart + duration;

        if (newStart < minBoundMs) {
          newStart = minBoundMs;
          newEnd = newStart + duration;
        }
        if (newEnd > maxBoundMs) {
          newEnd = maxBoundMs;
          newStart = Math.max(minBoundMs, newEnd - duration);
        }

        if (newStart !== initialStartMs || newEnd !== initialEndMs) {
          draggingRef.current.didModifyTiming = true;
        }
        onUpdateEventTiming(eventId, newStart, newEnd, false);
      } else if (type === "resize-left" && eventId) {
        let newStart = initialStartMs + deltaMs;
        newStart = Math.max(minBoundMs, Math.min(initialEndMs - 50, newStart));
        if (newStart !== initialStartMs) {
          draggingRef.current.didModifyTiming = true;
        }
        onUpdateEventTiming(eventId, newStart, initialEndMs, false);
      } else if (type === "resize-right" && eventId) {
        let newEnd = initialEndMs + deltaMs;
        newEnd = Math.min(maxBoundMs, Math.max(initialStartMs + 50, newEnd));
        if (newEnd !== initialEndMs) {
          draggingRef.current.didModifyTiming = true;
        }
        onUpdateEventTiming(eventId, initialStartMs, newEnd, false);
      }
    };

    const handleMouseUp = () => {
      const drag = draggingRef.current;
      draggingRef.current = null;
      if (!drag || !drag.didModifyTiming) return;
      if (
        drag.type === "clip-move" ||
        drag.type === "clip-resize-start" ||
        drag.type === "clip-resize-end"
      ) {
        onCommitClipBounds?.();
      } else if (onCommitTimingChange) {
        onCommitTimingChange();
      }
    };

    window.addEventListener("mousemove", handleMouseMove);
    window.addEventListener("mouseup", handleMouseUp);
    return () => {
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseup", handleMouseUp);
    };
  }, [
    clipDurationMs,
    sourceDurationMs,
    getMsFromClientX,
    onSeek,
    onUpdateEventTiming,
    onCommitTimingChange,
    onChangeClipBounds,
    onCommitClipBounds,
  ]);

  const selectedEvent = events.find((e) => e.id === selectedEventId);
  const canSplitAtPlayhead =
    selectedEvent &&
    currentTimeMs >= selectedEvent.start_ms + 50 &&
    currentTimeMs <= selectedEvent.end_ms - 50;

  // Ruler ticks (1s / 2s / 5s based on zoom)
  const durationSec = Math.ceil(clipDurationMs / 1000);
  const tickStepSec = zoomPercent >= 300 ? 1 : zoomPercent >= 150 ? 2 : 5;
  const tickMarks: number[] = [];
  for (let s = 0; s <= durationSec; s += tickStepSec) {
    tickMarks.push(s);
  }

  const playheadPercent =
    clipDurationMs > 0 ? Math.min(100, Math.max(0, (currentTimeMs / clipDurationMs) * 100)) : 0;

  return (
    <div
      className="w-full bg-zinc-950/90 border border-zinc-800 rounded-xl p-3 select-none flex flex-col gap-2.5 shadow-lg"
      data-testid="subtitle-timeline"
    >
      {/* Top Toolbar */}
      <div className="flex items-center justify-between px-1 text-xs">
        <div className="flex items-center gap-2 font-mono text-zinc-300">
          <Clock className="h-3.5 w-3.5 text-primary" />
          <span className="font-semibold text-primary" data-testid="timeline-current-time">
            {formatTimecode(currentTimeMs)}
          </span>
          <span className="text-zinc-500">/</span>
          <span className="text-zinc-400">{formatTimecode(clipDurationMs)}</span>
          <span className="text-[10px] text-zinc-500 font-sans ml-1">
            ({events.length} {events.length === 1 ? "event" : "events"})
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {canSplitAtPlayhead && onSplitAtPlayhead && selectedEvent && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => onSplitAtPlayhead(selectedEvent.id, currentTimeMs)}
              className="h-7 px-2 text-[11px] gap-1 border-primary/40 text-primary hover:bg-primary/10"
              title="Split selected subtitle at playhead"
              data-testid="timeline-split-button"
            >
              <Scissors className="h-3 w-3" />
              <span>Split at Playhead</span>
            </Button>
          )}

          <div className="flex items-center border border-zinc-800 rounded-md bg-zinc-900/80 px-1 py-0.5">
            <Button
              variant="ghost"
              size="icon"
              onClick={handleZoomOut}
              disabled={zoomPercent <= 100}
              className="h-6 w-6 text-zinc-400 hover:text-white"
              title="Zoom out"
              data-testid="timeline-zoom-out"
            >
              <ZoomOut className="h-3 w-3" />
            </Button>
            <span className="px-1.5 text-[10px] font-mono text-zinc-400 min-w-[40px] text-center">
              {zoomPercent}%
            </span>
            <Button
              variant="ghost"
              size="icon"
              onClick={handleZoomIn}
              disabled={zoomPercent >= 600}
              className="h-6 w-6 text-zinc-400 hover:text-white"
              title="Zoom in"
              data-testid="timeline-zoom-in"
            >
              <ZoomIn className="h-3 w-3" />
            </Button>
            {zoomPercent !== 100 && (
              <Button
                variant="ghost"
                size="icon"
                onClick={handleZoomReset}
                className="h-6 w-6 text-zinc-400 hover:text-white ml-0.5"
                title="Reset zoom"
                data-testid="timeline-zoom-reset"
              >
                <RotateCcw className="h-3 w-3" />
              </Button>
            )}
          </div>
        </div>
      </div>

      {/* Source Video Clip Trim Track (Unified Editor Boundary Bar) */}
      {sourceDurationMs &&
        sourceDurationMs > 0 &&
        clipStartMs !== undefined &&
        clipEndMs !== undefined && (
          <div className="space-y-1 px-1" data-testid="clip-source-trim-section">
            <div className="flex items-center justify-between text-[10px] font-mono text-zinc-400">
              <span>
                Source Trim Window:{" "}
                <strong className="text-violet-300">
                  {formatTimecode(clipStartMs)} – {formatTimecode(clipEndMs)}
                </strong>
              </span>
              <span>
                Clip {(Math.max(0, clipEndMs - clipStartMs) / 1000).toFixed(2)}s / Source{" "}
                {(sourceDurationMs / 1000).toFixed(2)}s
              </span>
            </div>
            <div
              ref={sourceTrimRef}
              className="relative h-7 rounded-md bg-zinc-900/90 border border-zinc-800 overflow-hidden"
              data-testid="clip-source-trim-track"
            >
              {(() => {
                const startPct = Math.max(0, Math.min(100, (clipStartMs / sourceDurationMs) * 100));
                const endPct = Math.max(startPct, Math.min(100, (clipEndMs / sourceDurationMs) * 100));
                const spanPct = Math.max(1, endPct - startPct);
                return (
                  <div
                    role="slider"
                    tabIndex={onChangeClipBounds ? 0 : -1}
                    aria-label="Source clip trim window"
                    aria-valuemin={0}
                    aria-valuemax={sourceDurationMs}
                    aria-valuenow={clipStartMs}
                    onMouseDown={(e) => handleClipTrimMouseDown(e, "clip-move")}
                    onKeyDown={(e) => nudgeClipTrimKeyDown(e, "clip-move")}
                    className={`absolute top-0.5 bottom-0.5 rounded border border-violet-500/80 bg-violet-500/20 flex items-center justify-center px-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                      onChangeClipBounds ? "cursor-grab active:cursor-grabbing" : ""
                    }`}
                    style={{ left: `${startPct}%`, width: `${spanPct}%` }}
                    data-testid="clip-source-trim-window"
                  >
                    {onChangeClipBounds && (
                      <div
                        role="slider"
                        tabIndex={0}
                        aria-label="Clip start trim handle"
                        aria-valuemin={0}
                        aria-valuemax={clipEndMs}
                        aria-valuenow={clipStartMs}
                        onMouseDown={(e) => handleClipTrimMouseDown(e, "clip-resize-start")}
                        onKeyDown={(e) => nudgeClipTrimKeyDown(e, "clip-resize-start")}
                        className="absolute left-0 top-0 bottom-0 w-2.5 cursor-ew-resize bg-violet-500/70 hover:bg-violet-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white rounded-l flex items-center justify-center"
                        title="Drag or use Left/Right arrows to trim clip start"
                        data-testid="clip-trim-handle-start"
                      />
                    )}
                    <span className="text-[10px] font-medium text-violet-200 truncate pointer-events-none px-1.5">
                      {clipTitle || "Selected Clip"}
                    </span>
                    {onChangeClipBounds && (
                      <div
                        role="slider"
                        tabIndex={0}
                        aria-label="Clip end trim handle"
                        aria-valuemin={clipStartMs}
                        aria-valuemax={sourceDurationMs}
                        aria-valuenow={clipEndMs}
                        onMouseDown={(e) => handleClipTrimMouseDown(e, "clip-resize-end")}
                        onKeyDown={(e) => nudgeClipTrimKeyDown(e, "clip-resize-end")}
                        className="absolute right-0 top-0 bottom-0 w-2.5 cursor-ew-resize bg-violet-500/70 hover:bg-violet-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white rounded-r flex items-center justify-center"
                        title="Drag or use Left/Right arrows to trim clip end"
                        data-testid="clip-trim-handle-end"
                      />
                    )}
                  </div>
                );
              })()}
            </div>
          </div>
        )}

      {/* Scrollable Timeline Area */}
      <div
        ref={containerRef}
        className="relative w-full overflow-x-auto overflow-y-hidden border border-zinc-800/80 rounded-lg bg-zinc-900/50"
      >
        <div
          ref={trackRef}
          onMouseDown={handleTrackMouseDown}
          className="relative min-h-[110px] cursor-pointer"
          style={{ width: `${zoomPercent}%` }}
          data-testid="timeline-track-surface"
        >
          {/* Time Ruler */}
          <div className="h-6 border-b border-zinc-800 bg-zinc-900/90 relative flex items-center text-[10px] font-mono text-zinc-400 select-none">
            {tickMarks.map((sec) => {
              const tickMs = sec * 1000;
              if (tickMs > clipDurationMs) return null;
              const posPercent = clipDurationMs > 0 ? (tickMs / clipDurationMs) * 100 : 0;
              return (
                <div
                  key={sec}
                  className="absolute top-0 bottom-0 flex flex-col items-center"
                  style={{ left: `${posPercent}%` }}
                >
                  <div className="h-2 w-px bg-zinc-700" />
                  <span className="text-[9px] -translate-x-1/2 leading-none mt-0.5">
                    {sec}s
                  </span>
                </div>
              );
            })}
          </div>

          {/* Subtitle Event Blocks Track */}
          <div className="relative h-[84px] p-1.5 flex items-center overflow-hidden">
            {events.map((ev, idx) => {
              const rawLeftPct = clipDurationMs > 0 ? (ev.start_ms / clipDurationMs) * 100 : 0;
              const leftPct = Math.max(0, Math.min(98, rawLeftPct));
              const rawWidthPct =
                clipDurationMs > 0
                  ? Math.max(0.5, ((ev.end_ms - ev.start_ms) / clipDurationMs) * 100)
                  : 5;
              const widthPct = Math.max(1, Math.min(100 - leftPct, rawWidthPct));

              const isSelected = ev.id === selectedEventId;
              const isOutOfRange = clipDurationMs > 0 && ev.end_ms > clipDurationMs;
              const isActive =
                currentTimeMs >= ev.start_ms && currentTimeMs <= ev.end_ms;

              return (
                <div
                  key={ev.id}
                  role="button"
                  tabIndex={0}
                  aria-label={`Subtitle event ${idx + 1}: ${ev.text}`}
                  data-event-block
                  data-testid={`timeline-event-${ev.id}`}
                  data-start-ms={ev.start_ms}
                  data-end-ms={ev.end_ms}
                  onMouseDown={(e) => handleEventMouseDown(e, ev, "move")}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onSelectEvent(ev.id);
                    } else {
                      nudgeSubtitleKeyDown(e, ev, "move");
                    }
                  }}
                  className={`absolute top-2 bottom-2 rounded-md flex flex-col justify-between p-1.5 cursor-grab active:cursor-grabbing border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                    isOutOfRange
                      ? "bg-amber-950/60 border-amber-500/80 text-amber-200"
                      : isSelected
                      ? "bg-primary/25 border-primary shadow-md shadow-primary/20 z-10"
                      : isActive
                      ? "bg-violet-950/70 border-violet-500/80 text-zinc-200"
                      : "bg-zinc-800/90 border-zinc-700 text-zinc-300 hover:border-zinc-500"
                  }`}
                  style={{
                    left: `${leftPct}%`,
                    width: `${widthPct}%`,
                    minWidth: "24px",
                  }}
                >
                  {/* Left Resize Handle */}
                  <div
                    role="slider"
                    tabIndex={0}
                    aria-label={`Adjust start time for subtitle ${idx + 1}`}
                    aria-valuemin={0}
                    aria-valuemax={ev.end_ms}
                    aria-valuenow={ev.start_ms}
                    onMouseDown={(e) => handleEventMouseDown(e, ev, "resize-left")}
                    onKeyDown={(e) => nudgeSubtitleKeyDown(e, ev, "resize-left")}
                    className="absolute left-0 top-0 bottom-0 w-2 cursor-ew-resize hover:bg-primary/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white rounded-l flex items-center justify-center group"
                    title="Drag or use arrows to adjust start time"
                    data-testid={`resize-left-${ev.id}`}
                  >
                    <div className="w-0.5 h-3 bg-zinc-500 group-hover:bg-primary rounded" />
                  </div>

                  {/* Block Content */}
                  <div className="flex items-center justify-between text-[10px] font-mono leading-none pointer-events-none px-1">
                    <span className="font-semibold text-primary flex items-center gap-0.5">
                      #{idx + 1}
                      {isActive && (
                        <Sparkles className="h-2.5 w-2.5 text-amber-400 animate-pulse" />
                      )}
                    </span>
                    <span className="text-zinc-400 text-[9px]">
                      {((ev.end_ms - ev.start_ms) / 1000).toFixed(1)}s
                    </span>
                  </div>

                  <p className="text-[11px] font-medium leading-tight truncate px-1 pointer-events-none">
                    {ev.text}
                  </p>

                  <div className="text-[9px] font-mono text-zinc-500 leading-none truncate px-1 pointer-events-none">
                    {(ev.start_ms / 1000).toFixed(1)}s - {(ev.end_ms / 1000).toFixed(1)}s
                  </div>

                  {/* Right Resize Handle */}
                  <div
                    role="slider"
                    tabIndex={0}
                    aria-label={`Adjust end time for subtitle ${idx + 1}`}
                    aria-valuemin={ev.start_ms}
                    aria-valuemax={clipDurationMs}
                    aria-valuenow={ev.end_ms}
                    onMouseDown={(e) => handleEventMouseDown(e, ev, "resize-right")}
                    onKeyDown={(e) => nudgeSubtitleKeyDown(e, ev, "resize-right")}
                    className="absolute right-0 top-0 bottom-0 w-2 cursor-ew-resize hover:bg-primary/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white rounded-r flex items-center justify-center group"
                    title="Drag or use arrows to adjust end time"
                    data-testid={`resize-right-${ev.id}`}
                  >
                    <div className="w-0.5 h-3 bg-zinc-500 group-hover:bg-primary rounded" />
                  </div>
                </div>
              );
            })}
          </div>

          {/* Red Playhead Line */}
          <div
            className="absolute top-0 bottom-0 w-0.5 bg-rose-500 pointer-events-none z-30 shadow-[0_0_8px_rgba(244,63,94,0.8)]"
            style={{ left: `${playheadPercent}%` }}
            data-testid="timeline-playhead"
          >
            <div className="absolute -top-1 -left-[5px] w-0 h-0 border-x-[5px] border-x-transparent border-t-[7px] border-t-rose-500" />
          </div>
        </div>
      </div>
    </div>
  );
};
