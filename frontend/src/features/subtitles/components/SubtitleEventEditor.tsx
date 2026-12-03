import React, { useState, useEffect } from "react";
import {
  Undo2,
  Redo2,
  Trash2,
  Scissors,
  GitMerge,
  Plus,
  Save,
  Clock,
  Type,
  Layers,
  AlertCircle,
  Loader2,
  Check,
} from "lucide-react";
import { SubtitleEvent } from "../../../types/api";
import { Button } from "../../../components/ui/button";
import { Textarea } from "../../../components/ui/textarea";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";

export interface SubtitleEventEditorProps {
  selectedEvent: SubtitleEvent | null;
  clipDurationMs: number;
  currentTimeMs: number;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  onUpdateText: (eventId: string, text: string) => void;
  onUpdateTiming: (eventId: string, startMs: number, endMs: number) => void;
  onSplitEvent: (eventId: string, splitMs: number) => void;
  onMergeWithNext: (eventId: string) => void;
  onDeleteEvent: (eventId: string) => void;
  onCreateEvent: (startMs: number, endMs: number, text: string) => void;
  onSave: () => void;
  hasUnsavedChanges: boolean;
  isSaving: boolean;
  nextEventExists: boolean;
  prevEventEndMs?: number;
  nextEventStartMs?: number;
}

function msToSeconds(ms: number): string {
  return (Math.max(0, ms) / 1000).toFixed(2);
}

export const SubtitleEventEditor: React.FC<SubtitleEventEditorProps> = ({
  selectedEvent,
  clipDurationMs,
  currentTimeMs,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  onUpdateText,
  onUpdateTiming,
  onSplitEvent,
  onMergeWithNext,
  onDeleteEvent,
  onCreateEvent,
  onSave,
  hasUnsavedChanges,
  isSaving,
  nextEventExists,
  prevEventEndMs = 0,
  nextEventStartMs,
}) => {
  const [localText, setLocalText] = useState<string>("");
  const [localStartMs, setLocalStartMs] = useState<number>(0);
  const [localEndMs, setLocalEndMs] = useState<number>(0);
  const [startInputStr, setStartInputStr] = useState<string>("0");
  const [endInputStr, setEndInputStr] = useState<string>("0");
  const [timingError, setTimingError] = useState<string | null>(null);

  const upperBoundMs =
    nextEventStartMs !== undefined ? Math.min(clipDurationMs, nextEventStartMs) : clipDurationMs;

  // Sync state when selectedEvent changes
  useEffect(() => {
    if (selectedEvent) {
      setLocalText(selectedEvent.text);
      setLocalStartMs(selectedEvent.start_ms);
      setLocalEndMs(selectedEvent.end_ms);
      setStartInputStr(String(selectedEvent.start_ms));
      setEndInputStr(String(selectedEvent.end_ms));
      setTimingError(null);
    }
  }, [selectedEvent]);

  const handleTextChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value;
    setLocalText(val);
    if (selectedEvent) {
      onUpdateText(selectedEvent.id, val);
    }
  };

  const validateAndApplyTiming = (start: number, end: number) => {
    if (start < 0) {
      setTimingError("Start time cannot be negative.");
      return;
    }
    if (start < prevEventEndMs) {
      setTimingError(`Start time cannot overlap previous event (min ${prevEventEndMs}ms).`);
      return;
    }
    if (end <= start) {
      setTimingError("End time must be greater than start time.");
      return;
    }
    if (end - start < 50) {
      setTimingError("Duration must be at least 50 milliseconds.");
      return;
    }
    if (clipDurationMs && end > clipDurationMs) {
      setTimingError("End time exceeds clip duration.");
      return;
    }
    if (nextEventStartMs !== undefined && end > nextEventStartMs) {
      setTimingError(`End time cannot overlap next event (max ${nextEventStartMs}ms).`);
      return;
    }

    setTimingError(null);
    if (selectedEvent) {
      onUpdateTiming(selectedEvent.id, start, end);
    }
  };

  const handleStartInputChange = (valStr: string) => {
    setStartInputStr(valStr);
    if (valStr.trim() === "") return;
    const val = parseInt(valStr, 10);
    if (isNaN(val)) return;
    setLocalStartMs(val);
    validateAndApplyTiming(val, localEndMs);
  };

  const handleEndInputChange = (valStr: string) => {
    setEndInputStr(valStr);
    if (valStr.trim() === "") return;
    const val = parseInt(valStr, 10);
    if (isNaN(val)) return;
    setLocalEndMs(val);
    validateAndApplyTiming(localStartMs, val);
  };

  const handleSetStartToPlayhead = () => {
    const clamped = Math.max(prevEventEndMs, Math.min(localEndMs - 50, currentTimeMs));
    setLocalStartMs(clamped);
    setStartInputStr(String(clamped));
    validateAndApplyTiming(clamped, localEndMs);
  };

  const handleSetEndToPlayhead = () => {
    const clamped = Math.min(upperBoundMs || currentTimeMs, Math.max(localStartMs + 50, currentTimeMs));
    setLocalEndMs(clamped);
    setEndInputStr(String(clamped));
    validateAndApplyTiming(localStartMs, clamped);
  };

  const handleSplit = () => {
    if (!selectedEvent) return;
    const isInside =
      currentTimeMs >= selectedEvent.start_ms + 50 &&
      currentTimeMs <= selectedEvent.end_ms - 50;
    const splitPoint = isInside
      ? currentTimeMs
      : Math.round((selectedEvent.start_ms + selectedEvent.end_ms) / 2);
    onSplitEvent(selectedEvent.id, splitPoint);
  };

  const handleCreateAtPlayhead = () => {
    const start = currentTimeMs;
    const end = Math.min(clipDurationMs || start + 3000, start + 3000);
    onCreateEvent(start, end, "New subtitle caption");
  };

  const renderToolbarActions = () => (
    <div className="flex items-center gap-1">
      <Button
        variant="ghost"
        size="icon"
        onClick={onUndo}
        disabled={!canUndo}
        className="h-7 w-7 text-muted-foreground hover:text-foreground"
        title="Undo (Ctrl+Z)"
        data-testid="editor-undo-btn"
      >
        <Undo2 className="h-3.5 w-3.5" />
      </Button>

      <Button
        variant="ghost"
        size="icon"
        onClick={onRedo}
        disabled={!canRedo}
        className="h-7 w-7 text-muted-foreground hover:text-foreground"
        title="Redo (Ctrl+Y)"
        data-testid="editor-redo-btn"
      >
        <Redo2 className="h-3.5 w-3.5" />
      </Button>

      <Button
        size="sm"
        onClick={onSave}
        disabled={isSaving || !hasUnsavedChanges}
        className="h-7 px-2.5 text-xs gap-1 ml-1"
        data-testid="editor-save-btn"
      >
        {isSaving ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : hasUnsavedChanges ? (
          <Save className="h-3.5 w-3.5" />
        ) : (
          <Check className="h-3.5 w-3.5 text-emerald-400" />
        )}
        <span>{isSaving ? "Saving..." : "Save"}</span>
      </Button>
    </div>
  );

  if (!selectedEvent) {
    return (
      <div
        className="w-full rounded-xl border border-border bg-card/60 p-4 flex flex-col justify-between min-h-[260px]"
        data-testid="subtitle-event-editor-empty"
      >
        <div className="flex items-center justify-between pb-3 border-b border-border/60">
          <div className="flex items-center gap-2">
            <span className="text-xs font-medium text-muted-foreground">
              Subtitle Editor
            </span>
            {hasUnsavedChanges && (
              <Badge
                variant="outline"
                className="text-[10px] text-amber-400 border-amber-500/40"
              >
                Unsaved
              </Badge>
            )}
          </div>
          {renderToolbarActions()}
        </div>

        <div className="py-6 flex flex-col items-center justify-center text-center space-y-4">
          <div className="p-3 rounded-full bg-secondary text-muted-foreground">
            <Layers className="h-6 w-6" />
          </div>
          <div className="space-y-1">
            <h4 className="text-sm font-semibold text-foreground">
              No Subtitle Event Selected
            </h4>
            <p className="text-xs text-muted-foreground max-w-xs">
              Click on any subtitle block on the timeline below to edit its text,
              timing, split, or merge.
            </p>
          </div>

          <Button
            onClick={handleCreateAtPlayhead}
            size="sm"
            className="gap-1.5 text-xs bg-primary text-primary-foreground"
            data-testid="add-subtitle-at-playhead"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>Add Subtitle at Playhead ({msToSeconds(currentTimeMs)}s)</span>
          </Button>
        </div>
      </div>
    );
  }

  const durationMs = localEndMs - localStartMs;
  const canSplit = durationMs >= 100;

  return (
    <div
      className="w-full rounded-xl border border-border bg-card/80 p-4 space-y-4 shadow-sm"
      data-testid="subtitle-event-editor"
    >
      {/* Header & Undo/Redo/Save Toolbar */}
      <div className="flex items-center justify-between pb-3 border-b border-border/60">
        <div className="flex items-center gap-2">
          <Badge variant="default" className="text-xs font-mono">
            #{selectedEvent.sequence_index + 1}
          </Badge>
          <span className="text-xs text-muted-foreground font-mono">
            {(durationMs / 1000).toFixed(2)}s ({durationMs}ms)
          </span>
          {selectedEvent.needs_review && (
            <Badge
              variant="outline"
              className="text-[10px] text-amber-300 bg-amber-500/15 border-amber-500/40"
              data-testid="subtitle-event-needs-review-badge"
            >
              Needs Review
            </Badge>
          )}
          {hasUnsavedChanges && (
            <Badge
              variant="outline"
              className="text-[10px] text-amber-400 border-amber-500/40"
            >
              Unsaved
            </Badge>
          )}
        </div>

        {renderToolbarActions()}
      </div>

      {/* Review Alert & Preserved Original Transcript Reference */}
      {(selectedEvent.needs_review ||
        (selectedEvent.original_text && selectedEvent.original_text !== localText)) && (
        <div
          className="rounded-lg border border-border/60 bg-secondary/30 px-3 py-2 space-y-1 text-[11px]"
          data-testid="subtitle-original-transcript-ref"
        >
          {selectedEvent.review_reason && (
            <div className="flex items-start gap-1.5 text-amber-300">
              <AlertCircle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
              <span>{selectedEvent.review_reason}</span>
            </div>
          )}
          {selectedEvent.original_text && (
            <p className="text-muted-foreground">
              <span className="font-mono text-[10px] uppercase tracking-wide text-zinc-400 mr-1.5">
                Original Transcript:
              </span>
              <span className="text-zinc-200">{selectedEvent.original_text}</span>
            </p>
          )}
        </div>
      )}

      {/* Subtitle Text Area */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <label className="font-semibold flex items-center gap-1.5 text-foreground">
            <Type className="h-3.5 w-3.5 text-primary" />
            <span>Subtitle Text</span>
          </label>
          <span className="text-[11px] font-mono">{localText.length} chars</span>
        </div>
        <Textarea
          value={localText}
          onChange={handleTextChange}
          placeholder="Enter subtitle caption text..."
          className="min-h-[72px] text-sm resize-none"
          data-testid="subtitle-text-input"
        />
      </div>

      {/* Timestamp Inputs */}
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <div className="flex items-center justify-between text-[11px] text-muted-foreground">
            <span className="font-mono">Start ({msToSeconds(localStartMs)}s)</span>
            <button
              type="button"
              onClick={handleSetStartToPlayhead}
              className="text-primary hover:underline text-[10px]"
              title="Set to playhead position"
            >
              Set @ Playhead
            </button>
          </div>
          <div className="relative">
            <Input
              type="number"
              value={startInputStr}
              onChange={(e) => handleStartInputChange(e.target.value)}
              onBlur={() => setStartInputStr(String(localStartMs))}
              step="50"
              className="h-8 text-xs font-mono pr-8"
              data-testid="subtitle-start-input"
            />
            <span className="absolute right-2 top-2 text-[10px] text-muted-foreground font-mono">
              ms
            </span>
          </div>
        </div>

        <div className="space-y-1">
          <div className="flex items-center justify-between text-[11px] text-muted-foreground">
            <span className="font-mono">End ({msToSeconds(localEndMs)}s)</span>
            <button
              type="button"
              onClick={handleSetEndToPlayhead}
              className="text-primary hover:underline text-[10px]"
              title="Set to playhead position"
            >
              Set @ Playhead
            </button>
          </div>
          <div className="relative">
            <Input
              type="number"
              value={endInputStr}
              onChange={(e) => handleEndInputChange(e.target.value)}
              onBlur={() => setEndInputStr(String(localEndMs))}
              step="50"
              className="h-8 text-xs font-mono pr-8"
              data-testid="subtitle-end-input"
            />
            <span className="absolute right-2 top-2 text-[10px] text-muted-foreground font-mono">
              ms
            </span>
          </div>
        </div>
      </div>

      {timingError && (
        <div
          className="flex items-center gap-1.5 text-xs text-rose-400 bg-rose-500/10 p-2 rounded-md border border-rose-500/20"
          data-testid="editor-timing-error"
        >
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span>{timingError}</span>
        </div>
      )}

      {/* Word Timings Preview Chips */}
      {selectedEvent.words && selectedEvent.words.length > 0 && (
        <div className="space-y-1.5 pt-1">
          <span className="text-[11px] text-muted-foreground font-medium flex items-center gap-1">
            <Clock className="h-3 w-3" />
            <span>Word Karaoke Breakdown ({selectedEvent.words.length} words)</span>
          </span>
          <div className="flex flex-wrap gap-1 max-h-24 overflow-y-auto p-1.5 rounded-md bg-secondary/30 border border-border/40">
            {selectedEvent.words.map((w, idx) => (
              <Badge
                key={`${w.text}-${idx}`}
                variant="outline"
                className="text-[10px] px-1.5 py-0.5 font-normal bg-background/50 flex gap-1"
              >
                <span className="font-semibold text-foreground">{w.text}</span>
                <span className="text-[9px] font-mono text-zinc-400">
                  {((w.end_ms - w.start_ms) / 1000).toFixed(2)}s
                </span>
              </Badge>
            ))}
          </div>
        </div>
      )}

      {/* Action Buttons Toolbar */}
      <div className="pt-2 border-t border-border/60 flex flex-wrap items-center gap-2 justify-between">
        <div className="flex items-center gap-1.5">
          <Button
            variant="outline"
            size="sm"
            onClick={handleSplit}
            disabled={!canSplit}
            className="h-7 text-xs gap-1"
            title={
              canSplit
                ? "Split event at current playhead or midpoint"
                : "Event too short to split (< 100ms)"
            }
            data-testid="editor-split-btn"
          >
            <Scissors className="h-3 w-3 text-primary" />
            <span>Split</span>
          </Button>

          <Button
            variant="outline"
            size="sm"
            onClick={() => onMergeWithNext(selectedEvent.id)}
            disabled={!nextEventExists}
            className="h-7 text-xs gap-1"
            title="Merge with next adjacent subtitle event"
            data-testid="editor-merge-btn"
          >
            <GitMerge className="h-3 w-3 text-violet-400" />
            <span>Merge Next</span>
          </Button>

          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              const start = selectedEvent.end_ms + 50;
              const upper = nextEventStartMs !== undefined ? nextEventStartMs : clipDurationMs;
              const end = Math.min(upper, start + 2500);
              onCreateEvent(start, end, "New subtitle");
            }}
            className="h-7 text-xs gap-1"
            title="Insert a new subtitle event immediately following this one"
            data-testid="editor-insert-next-btn"
          >
            <Plus className="h-3 w-3" />
            <span>Insert Next</span>
          </Button>
        </div>

        <Button
          variant="ghost"
          size="sm"
          onClick={() => onDeleteEvent(selectedEvent.id)}
          className="h-7 text-xs gap-1 text-destructive hover:bg-destructive/10 hover:text-destructive"
          title="Delete this subtitle event"
          data-testid="editor-delete-btn"
        >
          <Trash2 className="h-3 w-3" />
          <span>Delete</span>
        </Button>
      </div>
    </div>
  );
};
