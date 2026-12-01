import React, { useEffect, useRef, useState } from "react";
import {
  SlidersHorizontal,
  Save,
  RefreshCw,
  Undo2,
  Redo2,
  RotateCcw,
  AlertCircle,
  Loader2,
  Check,
  Film,
  Layers,
  AlertTriangle,
} from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Input } from "../../../components/ui/input";
import { Label } from "../../../components/ui/label";
import { Clip } from "../../../types/api";
import { ClipConfigDraft } from "../hooks/useClipEditorConfig";

const FRAMING_OPTIONS: Array<{
  value: "BLUR_PAD" | "CROP_CENTER" | "FIT_LETTERBOX";
  label: string;
  hint: string;
}> = [
  {
    value: "BLUR_PAD",
    label: "Blur Pad",
    hint: "Full frame over 9:16 blurred fill",
  },
  {
    value: "CROP_CENTER",
    label: "Center Crop",
    hint: "Fills 9:16 canvas via center crop",
  },
  {
    value: "FIT_LETTERBOX",
    label: "Letterbox",
    hint: "Fits full frame with black bars",
  },
];

function formatSecondsInput(ms: number): string {
  return (Math.max(0, ms) / 1000).toFixed(2);
}

export interface ClipConfigPanelProps {
  clip: Clip;
  draft: ClipConfigDraft;
  draftDurationMs: number;
  sourceDurationMs?: number | null;
  validationError: string | null;
  apiError: string | null;
  hasUnsavedChanges: boolean;
  mediaNeedsRerender: boolean;
  canUndo: boolean;
  canRedo: boolean;
  isSaving: boolean;
  isRendering: boolean;
  isClipBusy: boolean;
  hasActiveExport: boolean;
  onUpdateTitle: (title: string) => void;
  onUpdateBounds: (startMs: number, endMs: number, commitHistory?: boolean) => void;
  onUpdateFramingMode: (mode: "BLUR_PAD" | "CROP_CENTER" | "FIT_LETTERBOX") => void;
  onUndo: () => void;
  onRedo: () => void;
  onDiscard: () => void;
  onSave: () => Promise<unknown>;
  onRender: (forceCpu?: boolean) => Promise<unknown>;
}

export const ClipConfigPanel: React.FC<ClipConfigPanelProps> = React.memo(({
  clip,
  draft,
  draftDurationMs,
  sourceDurationMs,
  validationError,
  apiError,
  hasUnsavedChanges,
  mediaNeedsRerender,
  canUndo,
  canRedo,
  isSaving,
  isRendering,
  isClipBusy,
  hasActiveExport,
  onUpdateTitle,
  onUpdateBounds,
  onUpdateFramingMode,
  onUndo,
  onRedo,
  onDiscard,
  onSave,
  onRender,
}) => {
  const [startSecStr, setStartSecStr] = useState<string>(() => formatSecondsInput(draft.startMs));
  const [endSecStr, setEndSecStr] = useState<string>(() => formatSecondsInput(draft.endMs));
  const [parseWarning, setParseWarning] = useState<string | null>(null);
  const [forceCpu, setForceCpu] = useState<boolean>(false);
  const focusedFieldRef = useRef<"start" | "end" | null>(null);

  useEffect(() => {
    if (focusedFieldRef.current !== "start") {
      setStartSecStr(formatSecondsInput(draft.startMs));
    }
    if (focusedFieldRef.current !== "end") {
      setEndSecStr(formatSecondsInput(draft.endMs));
    }
    setParseWarning(null);
  }, [draft.startMs, draft.endMs]);

  const applyBoundarySec = (which: "start" | "end", rawValue: string) => {
    const parsed = Number(rawValue);
    if (!rawValue.trim() || !Number.isFinite(parsed)) {
      setParseWarning("Enter valid numeric timestamps in seconds.");
      return;
    }
    setParseWarning(null);
    const ms = Math.round(parsed * 1000);
    onUpdateBounds(
      which === "start" ? ms : draft.startMs,
      which === "end" ? ms : draft.endMs,
      true
    );
  };
  const applyStartInput = (rawStart: string) => applyBoundarySec("start", rawStart);
  const applyEndInput = (rawEnd: string) => applyBoundarySec("end", rawEnd);

  const activeError = parseWarning || validationError || apiError;
  const renderRequired =
    mediaNeedsRerender ||
    clip.status === "DRAFT" ||
    clip.status === "FAILED" ||
    clip.status === "CANCELLED";

  return (
    <Card data-testid="clip-config-panel">
      <CardHeader className="pb-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <SlidersHorizontal className="h-4 w-4 text-primary shrink-0" />
            <CardTitle className="text-sm truncate">Clip Configuration &amp; Framing</CardTitle>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            {hasUnsavedChanges && (
              <Badge
                variant="outline"
                className="text-[10px] border-amber-500/50 text-amber-400 bg-amber-500/10"
                data-testid="clip-config-dirty-badge"
              >
                Unsaved Edits
              </Badge>
            )}
            <Button
              type="button"
              variant="ghost"
              size="icon"
              onClick={onUndo}
              disabled={!canUndo || isClipBusy}
              className="h-6 w-6 text-zinc-400 hover:text-white"
              title="Undo clip configuration change"
              data-testid="clip-config-undo-btn"
            >
              <Undo2 className="h-3.5 w-3.5" />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              onClick={onRedo}
              disabled={!canRedo || isClipBusy}
              className="h-6 w-6 text-zinc-400 hover:text-white"
              title="Redo clip configuration change"
              data-testid="clip-config-redo-btn"
            >
              <Redo2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
        <CardDescription>
          Adjust clip title, source trim boundaries, and 9:16 vertical framing mode.
        </CardDescription>
      </CardHeader>

      <CardContent className="space-y-4 text-xs">
        {/* Title Input */}
        <div className="space-y-1.5">
          <Label htmlFor="clip-config-title" className="text-[11px] text-zinc-300">
            Clip Title
          </Label>
          <Input
            id="clip-config-title"
            value={draft.title}
            disabled={isClipBusy}
            onChange={(e) => onUpdateTitle(e.target.value)}
            placeholder="Untitled Clip"
            className="h-8 text-xs"
            data-testid="clip-title-input"
          />
        </div>

        {/* Start / End / Duration Bounds */}
        <div className="space-y-2">
          <div className="flex items-center justify-between text-[11px]">
            <span className="text-zinc-300 font-medium">Source Trim Boundaries (seconds)</span>
            <span className="font-mono text-zinc-400" data-testid="clip-source-bound-label">
              {sourceDurationMs && sourceDurationMs > 0
                ? `Source: 0.00s – ${(sourceDurationMs / 1000).toFixed(2)}s`
                : "Minimum 5.00s"}
            </span>
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div className="space-y-1">
              <Label htmlFor="clip-start-sec" className="text-[10px] text-zinc-400 font-mono">
                Start (s)
              </Label>
              <Input
                id="clip-start-sec"
                type="number"
                step="0.1"
                min="0"
                disabled={isClipBusy}
                value={startSecStr}
                onFocus={() => {
                  focusedFieldRef.current = "start";
                }}
                onBlur={() => {
                  focusedFieldRef.current = null;
                  setStartSecStr(formatSecondsInput(draft.startMs));
                  setParseWarning(null);
                }}
                onChange={(e) => {
                  const val = e.target.value;
                  setStartSecStr(val);
                  applyStartInput(val);
                }}
                className="h-8 text-xs font-mono"
                data-testid="clip-start-input"
              />
            </div>

            <div className="space-y-1">
              <Label htmlFor="clip-end-sec" className="text-[10px] text-zinc-400 font-mono">
                End (s)
              </Label>
              <Input
                id="clip-end-sec"
                type="number"
                step="0.1"
                min="0"
                disabled={isClipBusy}
                value={endSecStr}
                onFocus={() => {
                  focusedFieldRef.current = "end";
                }}
                onBlur={() => {
                  focusedFieldRef.current = null;
                  setEndSecStr(formatSecondsInput(draft.endMs));
                  setParseWarning(null);
                }}
                onChange={(e) => {
                  const val = e.target.value;
                  setEndSecStr(val);
                  applyEndInput(val);
                }}
                className="h-8 text-xs font-mono"
                data-testid="clip-end-input"
              />
            </div>

            <div className="space-y-1">
              <span className="text-[10px] text-zinc-400 font-mono block">Duration</span>
              <div
                className="h-8 px-2.5 rounded-md border border-border bg-secondary/40 flex items-center justify-between font-mono text-xs text-foreground"
                data-testid="clip-duration-readout"
              >
                <span>{(draftDurationMs / 1000).toFixed(2)}s</span>
              </div>
            </div>
          </div>
        </div>

        {/* Framing Mode Selector */}
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="text-[11px] text-zinc-300 font-medium flex items-center gap-1.5">
              <Layers className="h-3.5 w-3.5 text-primary" />
              <span>Vertical 9:16 Framing Mode</span>
            </span>
            <Badge variant="outline" className="text-[10px] font-mono">
              {draft.conversionMode}
            </Badge>
          </div>
          <div className="grid grid-cols-3 gap-2" role="radiogroup" aria-label="Framing mode">
            {FRAMING_OPTIONS.map((opt) => {
              const selected = draft.conversionMode === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  disabled={isClipBusy}
                  onClick={() => onUpdateFramingMode(opt.value)}
                  data-testid={`framing-mode-${opt.value}`}
                  className={`p-2 rounded-lg border text-left transition-all ${
                    selected
                      ? "border-primary bg-primary/15 text-foreground shadow-sm shadow-primary/15"
                      : "border-border bg-secondary/20 text-muted-foreground hover:border-zinc-600 hover:text-foreground"
                  }`}
                >
                  <div className="font-semibold text-[11px]">{opt.label}</div>
                  <div className="text-[10px] text-zinc-400 leading-tight mt-0.5">{opt.hint}</div>
                </button>
              );
            })}
          </div>
        </div>

        {/* Fixed Supported Pipeline Parameters (Honest Read-Only Specs) */}
        <div
          className="p-2.5 rounded-lg bg-secondary/30 border border-border/60 space-y-1.5 font-mono text-[11px]"
          data-testid="clip-pipeline-output-specs"
        >
          <div className="flex items-center justify-between text-zinc-400">
            <span className="flex items-center gap-1 font-sans text-[11px] font-medium text-zinc-300">
              <Film className="h-3 w-3 text-primary" />
              Pipeline Output Format
            </span>
            <span className="text-foreground">9:16 ({clip.width || 1080}×{clip.height || 1920})</span>
          </div>
          <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[10px] text-zinc-400">
            <span>{`Container: MP4`}</span>
            <span>{`Rate: ${(clip.fps || 30).toFixed(0)} fps`}</span>
            <span>{`Video Codec: ${(clip.video_codec || "h264").toUpperCase()} (yuv420p)`}</span>
            <span>
              {clip.source_has_audio === false
                ? "Audio Track: None (-an)"
                : `Audio Track: ${(clip.audio_codec || "aac").toUpperCase()} 48kHz`}
            </span>
          </div>
        </div>

        {/* Validation / API Error Banner */}
        {activeError && (
          <div
            className="p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-rose-300 flex items-start gap-2"
            data-testid="clip-config-error"
          >
            <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
            <span className="break-words">{activeError}</span>
          </div>
        )}

        {/* Re-render Needed Notice */}
        {renderRequired && !activeError && (
          <div
            className="p-2.5 rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300 flex items-start gap-2"
            data-testid="clip-rerender-notice"
          >
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
            <span>
              {clip.media_needs_rerender || (clip.status === "COMPLETED" && hasUnsavedChanges)
                ? "Trim boundaries or framing mode differ from the current 9:16 MP4. Re-render the clip MP4 before exporting burned subtitles."
                : "This clip does not have a completed 9:16 MP4 on disk yet. Render the clip to preview and add burned subtitles."}
            </span>
          </div>
        )}

        {/* Optional CPU Fallback Option for Re-Render */}
        <label className="flex items-center gap-2 text-[11px] text-zinc-400 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={forceCpu}
            disabled={isClipBusy}
            onChange={(e) => setForceCpu(e.target.checked)}
            className="rounded border-zinc-700 bg-zinc-900 accent-violet-500"
          />
          <span>Force CPU encoding (libx264) when re-rendering clip</span>
        </label>

        {/* Action Buttons */}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onSave()}
            disabled={!hasUnsavedChanges || Boolean(activeError) || isSaving || isClipBusy || hasActiveExport}
            className="gap-1.5 text-xs flex-1"
            data-testid="clip-config-save-btn"
          >
            {isSaving ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : hasUnsavedChanges ? (
              <Save className="h-3.5 w-3.5" />
            ) : (
              <Check className="h-3.5 w-3.5 text-emerald-400" />
            )}
            <span>{isSaving ? "Saving..." : hasUnsavedChanges ? "Save Changes" : "Saved"}</span>
          </Button>

          {hasUnsavedChanges && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={onDiscard}
              disabled={isSaving || isClipBusy}
              className="gap-1 text-xs text-zinc-400 hover:text-foreground"
              data-testid="clip-config-discard-btn"
            >
              <RotateCcw className="h-3 w-3" />
              <span>Discard</span>
            </Button>
          )}

          <Button
            type="button"
            variant={renderRequired ? "default" : "secondary"}
            size="sm"
            onClick={() => onRender(forceCpu)}
            disabled={Boolean(activeError) || isRendering || isClipBusy || hasActiveExport}
            className="gap-1.5 text-xs flex-1"
            data-testid="clip-config-rerender-btn"
          >
            {isRendering || isClipBusy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            <span>
              {isClipBusy
                ? "Rendering 9:16..."
                : clip.status === "COMPLETED"
                ? "Apply & Re-Render 9:16"
                : "Render 9:16 Video"}
            </span>
          </Button>
        </div>
      </CardContent>
    </Card>
  );
});
