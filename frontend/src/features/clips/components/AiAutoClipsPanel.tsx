import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  Sparkles,
  Loader2,
  XCircle,
  CheckCircle2,
  AlertTriangle,
  Play,
  RefreshCw,
  Scissors,
  Download,
  FileCode2,
  RotateCcw,
  Captions,
  SlidersHorizontal,
} from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Progress } from "../../../components/ui/progress";
import { EntityStatusBadge } from "../../../components/management";
import { api, ClipslyApiError } from "../../../services/api";
import { useToast } from "../../../hooks/useToast";
import {
  AiAutoClipBatch,
  AiAutoClipItem,
  AutoClipDurationPreset,
  ConversionMode,
  SubtitleLanguageMode,
} from "../../../types/api";

export interface AiAutoClipsPanelProps {
  videoId: string;
  hasAudio: boolean;
  durationSeconds?: number;
  onPreviewTime?: (startSeconds: number) => void;
  onBatchCompleted?: () => void;
  onOpenManualClip?: () => void;
}

const DURATION_OPTIONS: Array<{ value: AutoClipDurationPreset; label: string }> = [
  { value: "15-30", label: "15-30s" },
  { value: "30-60", label: "30-60s (Default)" },
  { value: "60-90", label: "60-90s" },
  { value: "all", label: "All Lengths" },
];

const FRAMING_MODES: Array<{ value: ConversionMode; label: string }> = [
  { value: "BLUR_PAD", label: "Blur Pad" },
  { value: "CROP_CENTER", label: "Center Crop" },
  { value: "FIT_LETTERBOX", label: "Fit Letterbox" },
];

const SUBTITLE_PRESETS: Array<{ value: string; label: string }> = [
  { value: "KARAOKE_AMBER", label: "Karaoke Amber" },
  { value: "BOLD", label: "Bold" },
  { value: "MODERN", label: "Modern" },
  { value: "MINIMAL", label: "Minimal" },
  { value: "PODCAST", label: "Podcast" },
  { value: "CINEMATIC", label: "Cinematic" },
];

const SUBTITLE_LANGUAGES: Array<{ value: SubtitleLanguageMode; label: string }> = [
  { value: "hinglish", label: "Hinglish (Roman Script) — Default" },
  { value: "english", label: "English Translation" },
  { value: "hindi", label: "Hindi (Devanagari)" },
  { value: "auto", label: "Original / Auto Detected" },
];

const ACTIVE_BATCH_STATES = new Set(["QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING"]);

function formatTimecode(ms?: number | null): string {
  if (ms === null || ms === undefined || ms < 0) return "00:00";
  const totalSec = Math.floor(ms / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) {
    return `${h}:${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
  }
  return `${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
}

function getWorkflowStepIndex(status: string): number {
  switch (status) {
    case "QUEUED":
    case "ANALYZING":
      return 1;
    case "TRANSCRIBING":
      return 2;
    case "DETECTING":
      return 3;
    case "CANDIDATES_READY":
      return 4;
    case "GENERATING":
      return 5;
    case "COMPLETED":
    case "PARTIAL_COMPLETED":
      return 6;
    default:
      return 0;
  }
}

export const AiAutoClipsPanel: React.FC<AiAutoClipsPanelProps> = ({
  videoId,
  hasAudio,
  durationSeconds,
  onPreviewTime,
  onBatchCompleted,
  onOpenManualClip,
}) => {
  const toast = useToast();

  // Sensible defaults so users can run with zero configuration
  const [desiredClipCount, setDesiredClipCount] = useState<number>(5);
  const [durationPreset, setDurationPreset] = useState<AutoClipDurationPreset>("30-60");
  const [minScore, setMinScore] = useState<number>(50);
  const [conversionMode, setConversionMode] = useState<ConversionMode>("BLUR_PAD");
  const [subtitlePreset, setSubtitlePreset] = useState<string>("KARAOKE_AMBER");
  const [subtitleLanguage, setSubtitleLanguage] = useState<SubtitleLanguageMode>("hinglish");
  const [subtitleEnabled, setSubtitleEnabled] = useState<boolean>(true);
  const [autoPublish, setAutoPublish] = useState<boolean>(false);
  const [showAdvanced, setShowAdvanced] = useState<boolean>(false);

  const [batch, setBatch] = useState<AiAutoClipBatch | null>(null);
  const [isLoadingInitial, setIsLoadingInitial] = useState<boolean>(true);
  const [isStarting, setIsStarting] = useState<boolean>(false);
  const [isCancelling, setIsCancelling] = useState<boolean>(false);
  const [mutatingItemId, setMutatingItemId] = useState<string | null>(null);

  const lastStatusRef = useRef<string | null>(null);
  const onBatchCompletedRef = useRef(onBatchCompleted);
  onBatchCompletedRef.current = onBatchCompleted;

  const fetchLatestBatch = useCallback(async (signal?: AbortSignal) => {
    try {
      const batches = await api.aiClips.listBatches(videoId, signal);
      if (signal?.aborted) return;
      if (batches && batches.length > 0) {
        setBatch(batches[0]);
        lastStatusRef.current = batches[0].status;
      }
    } catch {
      // Non-fatal on initial mount
    } finally {
      if (!signal?.aborted) {
        setIsLoadingInitial(false);
      }
    }
  }, [videoId]);

  useEffect(() => {
    const controller = new AbortController();
    fetchLatestBatch(controller.signal);
    if (typeof api.subtitles?.getLanguages === "function") {
      api.subtitles
        .getLanguages(controller.signal)
        .then((res) => {
          if (res?.default_language) {
            setSubtitleLanguage(res.default_language as SubtitleLanguageMode);
          }
        })
        .catch(() => {
          // Keep safe Hinglish default if mocked or unreachable
        });
    }
    return () => controller.abort();
  }, [fetchLatestBatch]);

  const isBatchActive = Boolean(batch && ACTIVE_BATCH_STATES.has(batch.status));

  useEffect(() => {
    if (!batch?.id || !ACTIVE_BATCH_STATES.has(batch.status)) {
      return;
    }

    const batchId = batch.id;
    const interval = setInterval(async () => {
      try {
        const updated = await api.aiClips.getBatch(batchId);
        setBatch(updated);

        const prev = lastStatusRef.current;
        if (prev && prev !== updated.status && !ACTIVE_BATCH_STATES.has(updated.status)) {
          lastStatusRef.current = updated.status;
          if (updated.status === "COMPLETED") {
            toast.success("AI Auto Clips Ready", `${updated.completed_clips_count} clip(s) generated.`);
          } else if (updated.status === "PARTIAL_COMPLETED") {
            toast.warning(
              "AI Auto Clips Partially Completed",
              `${updated.completed_clips_count} succeeded, ${updated.failed_clips_count} failed.`
            );
          } else if (updated.status === "CANDIDATES_READY") {
            toast.info("Candidate Clips Ready", `${updated.total_candidates} ranked moments detected.`);
          } else if (updated.status === "FAILED") {
            toast.error("AI Auto Clips Failed", updated.error_message || "Batch failed.");
          }
          onBatchCompletedRef.current?.();
        }
        lastStatusRef.current = updated.status;
      } catch {
        // Keep polling on transient read hiccup
      }
    }, 1000);

    return () => clearInterval(interval);
  }, [batch?.id, batch?.status, toast]);

  const handleRun = async (autoGenerateClips: boolean) => {
    try {
      setIsStarting(true);
      const started = await api.aiClips.run(videoId, {
        desired_clip_count: desiredClipCount,
        clip_duration_preset: durationPreset,
        min_highlight_score: minScore,
        conversion_mode: conversionMode,
        subtitle_enabled: subtitleEnabled,
        subtitle_preset: subtitlePreset,
        subtitle_language: subtitleLanguage,
        auto_generate_clips: autoGenerateClips,
        auto_publish: autoPublish,
        force_redetect: true,
      });
      setBatch(started);
      lastStatusRef.current = started.status;
      toast.info(
        autoGenerateClips ? "AI Auto Clips Started" : "AI Analysis Started",
        "Analyzing audio, transcript, and top moments sequentially."
      );
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to start AI Auto Clips workflow.";
      toast.error("Unable to Start", msg);
    } finally {
      setIsStarting(false);
    }
  };

  const handleCancel = async () => {
    if (!batch) return;
    try {
      setIsCancelling(true);
      const updated = await api.aiClips.cancelBatch(batch.id);
      setBatch(updated);
      toast.info("Batch Cancelled", "Remaining items stopped; completed clips preserved.");
      onBatchCompletedRef.current?.();
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to cancel batch.";
      toast.error("Cancel Failed", msg);
    } finally {
      setIsCancelling(false);
    }
  };

  const handleToggleItemSelect = async (item: AiAutoClipItem) => {
    if (!batch || isBatchActive) return;
    try {
      setMutatingItemId(item.id);
      const updated = await api.aiClips.updateItem(batch.id, item.id, {
        is_selected: !item.is_selected,
      });
      setBatch(updated);
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to update selection.";
      toast.error("Update Failed", msg);
    } finally {
      setMutatingItemId(null);
    }
  };

  const handleChangeItemMode = async (item: AiAutoClipItem, mode: ConversionMode) => {
    if (!batch || isBatchActive) return;
    try {
      setMutatingItemId(item.id);
      const updated = await api.aiClips.updateItem(batch.id, item.id, {
        conversion_mode: mode,
      });
      setBatch(updated);
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to change framing mode.";
      toast.error("Update Failed", msg);
    } finally {
      setMutatingItemId(null);
    }
  };

  const handleGenerateSelected = async () => {
    if (!batch) return;
    try {
      setIsStarting(true);
      const updated = await api.aiClips.generateSelected(batch.id, {
        conversion_mode: undefined,
        subtitle_enabled: subtitleEnabled,
      });
      setBatch(updated);
      lastStatusRef.current = updated.status;
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to start batch generation.";
      toast.error("Generation Error", msg);
    } finally {
      setIsStarting(false);
    }
  };

  const handleRetryIncomplete = async () => {
    if (!batch) return;
    try {
      setIsStarting(true);
      const updated = await api.aiClips.retryBatch(batch.id);
      setBatch(updated);
      lastStatusRef.current = updated.status;
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "No retryable incomplete items found.";
      toast.error("Retry Error", msg);
    } finally {
      setIsStarting(false);
    }
  };

  const handleRegenerateItem = async (item: AiAutoClipItem) => {
    if (!batch) return;
    try {
      setMutatingItemId(item.id);
      const updated = await api.aiClips.regenerateItem(batch.id, item.id, {
        conversion_mode: item.conversion_mode,
        subtitle_enabled: subtitleEnabled,
        subtitle_preset: item.subtitle_preset,
      });
      setBatch(updated);
      lastStatusRef.current = updated.status;
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to regenerate clip.";
      toast.error("Regenerate Failed", msg);
    } finally {
      setMutatingItemId(null);
    }
  };

  const selectedPendingCount =
    batch?.items.filter((i) => i.is_selected && !["COMPLETED", "SKIPPED"].includes(i.status)).length ?? 0;
  const retryableCount =
    batch?.items.filter((i) => i.is_selected && ["FAILED", "CANCELLED", "PENDING", "SELECTED"].includes(i.status)).length ?? 0;
  const stepIndex = batch ? getWorkflowStepIndex(batch.status) : 0;

  return (
    <div className="space-y-5" data-testid="ai-auto-clips-panel">
      {/* Primary Configuration & Trigger Card */}
      <Card className="border-primary/35 bg-gradient-to-br from-primary/5 via-card to-card">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Badge className="bg-primary/20 text-primary border-primary/30 text-[10px] font-semibold uppercase tracking-wider">
                  Primary Workflow
                </Badge>
                {durationSeconds && durationSeconds > 1800 && (
                  <Badge variant="outline" className="text-[10px] font-mono text-amber-300 border-amber-500/30">
                    Long Video Mode (Chunked Analysis)
                  </Badge>
                )}
              </div>
              <CardTitle className="text-base font-bold flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-primary" />
                AI Auto Clips
              </CardTitle>
              <CardDescription className="text-xs">
                Automatically extracts audio, transcribes speech, ranks compelling highlights, slices 9:16 vertical clips, and syncs subtitles with zero manual timestamps.
              </CardDescription>
            </div>

            {onOpenManualClip && (
              <Button
                variant="outline"
                size="sm"
                onClick={onOpenManualClip}
                className="h-8 text-xs gap-1.5"
                data-testid="secondary-manual-clip-btn"
              >
                <Scissors className="h-3.5 w-3.5" />
                Manual Clip
              </Button>
            )}
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          {!hasAudio && (
            <div className="p-3 rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300 text-xs flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>This video has no audio track. Speech analysis and AI Auto Clips cannot run without audio.</span>
            </div>
          )}

          {/* Core One-Click Preferences */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 text-xs">
            <div className="space-y-1.5">
              <label htmlFor="ai-clip-count" className="text-[11px] font-medium text-muted-foreground block">
                Desired Clips
              </label>
              <select
                id="ai-clip-count"
                data-testid="ai-clip-count-select"
                value={desiredClipCount}
                onChange={(e) => setDesiredClipCount(Number(e.target.value))}
                disabled={isBatchActive}
                className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground"
              >
                {[1, 3, 5, 8, 10, 15].map((n) => (
                  <option key={n} value={n}>
                    Top {n} {n === 1 ? "Clip" : "Clips"}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="ai-duration-preset" className="text-[11px] font-medium text-muted-foreground block">
                Clip Duration Preference
              </label>
              <select
                id="ai-duration-preset"
                data-testid="ai-duration-preset-select"
                value={durationPreset}
                onChange={(e) => setDurationPreset(e.target.value as AutoClipDurationPreset)}
                disabled={isBatchActive}
                className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground"
              >
                {DURATION_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="ai-conversion-mode" className="text-[11px] font-medium text-muted-foreground block">
                Vertical Framing
              </label>
              <select
                id="ai-conversion-mode"
                data-testid="ai-conversion-mode-select"
                value={conversionMode}
                onChange={(e) => setConversionMode(e.target.value as ConversionMode)}
                disabled={isBatchActive}
                className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground"
              >
                {FRAMING_MODES.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="ai-subtitle-preset" className="text-[11px] font-medium text-muted-foreground block">
                Subtitle Style
              </label>
              <select
                id="ai-subtitle-preset"
                data-testid="ai-subtitle-preset-select"
                value={subtitlePreset}
                onChange={(e) => setSubtitlePreset(e.target.value)}
                disabled={isBatchActive || !subtitleEnabled}
                className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground disabled:opacity-50"
              >
                {SUBTITLE_PRESETS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="ai-subtitle-language" className="text-[11px] font-medium text-muted-foreground block">
                Subtitle Language
              </label>
              <select
                id="ai-subtitle-language"
                data-testid="ai-subtitle-language-select"
                value={subtitleLanguage}
                onChange={(e) => setSubtitleLanguage(e.target.value as SubtitleLanguageMode)}
                disabled={isBatchActive || !subtitleEnabled}
                className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground disabled:opacity-50"
              >
                {SUBTITLE_LANGUAGES.map((lang) => (
                  <option key={lang.value} value={lang.value}>
                    {lang.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <div className="flex flex-wrap items-center gap-4 text-xs">
              <label className="flex items-center gap-2 cursor-pointer text-foreground">
                <input
                  type="checkbox"
                  checked={subtitleEnabled}
                  onChange={(e) => setSubtitleEnabled(e.target.checked)}
                  disabled={isBatchActive}
                  className="rounded border-border accent-primary"
                />
                <Captions className="h-3.5 w-3.5 text-primary" />
                <span>Auto-generate synced subtitles</span>
              </label>

              <label className="flex items-center gap-2 cursor-pointer text-foreground">
                <input
                  type="checkbox"
                  data-testid="ai-auto-publish-checkbox"
                  checked={autoPublish}
                  onChange={(e) => setAutoPublish(e.target.checked)}
                  disabled={isBatchActive}
                  className="rounded border-border accent-primary"
                />
                <span>Prepare social captions &amp; publishing queue</span>
              </label>

              <button
                type="button"
                onClick={() => setShowAdvanced((v) => !v)}
                className="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-[11px]"
              >
                <SlidersHorizontal className="h-3 w-3" />
                {showAdvanced ? "Hide Threshold" : `Min Score: ${minScore}`}
              </button>
            </div>

            {!isBatchActive ? (
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!hasAudio || isStarting}
                  onClick={() => handleRun(false)}
                  className="h-9 text-xs gap-1.5"
                  data-testid="ai-detect-review-btn"
                >
                  <SlidersHorizontal className="h-3.5 w-3.5" />
                  Analyze & Review Candidates
                </Button>
                <Button
                  size="sm"
                  disabled={!hasAudio || isStarting}
                  onClick={() => handleRun(true)}
                  className="h-9 text-xs gap-1.5 bg-primary text-primary-foreground hover:bg-primary/90 font-semibold px-4"
                  data-testid="ai-generate-clips-btn"
                >
                  {isStarting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                  Generate AI Auto Clips
                </Button>
              </div>
            ) : (
              <Button
                variant="destructive"
                size="sm"
                disabled={isCancelling}
                onClick={handleCancel}
                className="h-9 text-xs gap-1.5"
                data-testid="ai-cancel-batch-btn"
              >
                {isCancelling ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <XCircle className="h-3.5 w-3.5" />}
                {isCancelling ? "Cancelling..." : "Cancel Batch"}
              </Button>
            )}
          </div>

          {showAdvanced && (
            <div className="p-3 rounded-lg border border-border/60 bg-secondary/20 space-y-1.5 text-xs">
              <div className="flex justify-between">
                <span className="text-muted-foreground">Minimum Highlight Score Threshold</span>
                <span className="font-mono font-semibold text-foreground">{minScore} / 100</span>
              </div>
              <input
                type="range"
                min={0}
                max={90}
                step={5}
                value={minScore}
                onChange={(e) => setMinScore(Number(e.target.value))}
                disabled={isBatchActive}
                className="w-full accent-primary"
              />
            </div>
          )}
        </CardContent>
      </Card>

      {/* Active or Recent Batch Telemetry & Ranked Candidate Clips */}
      {!isLoadingInitial && batch && (
        <Card className="border-border bg-card/70" data-testid="ai-batch-status-card">
          <CardHeader className="pb-3 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <CardTitle className="text-sm font-semibold">AI Auto Clips Batch</CardTitle>
                  <EntityStatusBadge status={batch.status} />
                </div>
                <p className="text-xs text-muted-foreground font-mono" data-testid="ai-batch-stage-text">
                  {batch.current_stage}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {!isBatchActive && selectedPendingCount > 0 && batch.status === "CANDIDATES_READY" && (
                  <Button
                    size="sm"
                    onClick={handleGenerateSelected}
                    disabled={isStarting}
                    className="h-8 text-xs gap-1.5 bg-emerald-600 hover:bg-emerald-500 text-white"
                    data-testid="ai-generate-selected-btn"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    Generate {selectedPendingCount} Selected Clips
                  </Button>
                )}

                {!isBatchActive &&
                  retryableCount > 0 &&
                  ["PARTIAL_COMPLETED", "FAILED", "INTERRUPTED", "CANCELLED"].includes(batch.status) && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={handleRetryIncomplete}
                      disabled={isStarting}
                      className="h-8 text-xs gap-1.5"
                      data-testid="ai-retry-incomplete-btn"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      Retry {retryableCount} Incomplete Clips
                    </Button>
                  )}
              </div>
            </div>

            {/* Real 6-Stage Pipeline Indicator */}
            <div className="grid grid-cols-3 sm:grid-cols-6 gap-1.5 text-[10px] font-mono">
              {[
                { step: 1, label: "1. Analysis" },
                { step: 2, label: "2. Transcribe" },
                { step: 3, label: "3. Highlights" },
                { step: 4, label: "4. Candidates" },
                { step: 5, label: "5. Generating" },
                { step: 6, label: "6. Clips Ready" },
              ].map((s) => {
                const done = stepIndex > s.step || (stepIndex === 6 && s.step === 6);
                const active = stepIndex === s.step && stepIndex < 6;
                return (
                  <div
                    key={s.step}
                    className={`px-2 py-1 rounded border text-center truncate ${
                      done
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : active
                        ? "border-primary/40 bg-primary/15 text-primary font-semibold"
                        : "border-border/50 bg-secondary/20 text-muted-foreground"
                    }`}
                  >
                    {s.label}
                  </div>
                );
              })}
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs font-mono">
                <span className="text-muted-foreground">
                  Completed: <strong className="text-foreground">{batch.completed_clips_count}</strong> /{" "}
                  {batch.selected_count} selected
                  {batch.failed_clips_count > 0 && (
                    <span className="text-rose-400 ml-2">({batch.failed_clips_count} failed)</span>
                  )}
                </span>
                <span className="text-primary font-bold">{batch.progress_percent.toFixed(0)}%</span>
              </div>
              <Progress value={batch.progress_percent} className="h-2" />
            </div>

            {batch.error_message && (
              <div className="p-2.5 rounded-lg border border-amber-500/30 bg-amber-500/10 text-xs text-amber-200 flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
                <span>{batch.error_message}</span>
              </div>
            )}
          </CardHeader>

          {batch.items.length > 0 && (
            <CardContent className="space-y-3 pt-0">
              {batch.items.map((item) => {
                const durSec = item.duration_ms ? (item.duration_ms / 1000).toFixed(1) : "--";
                const canOpenStudio = Boolean(item.clip_id && item.clip?.status === "COMPLETED");
                return (
                  <div
                    key={item.id}
                    data-testid={`ai-batch-item-${item.id}`}
                    className={`rounded-xl border p-4 space-y-3 transition-colors ${
                      item.is_selected
                        ? "border-primary/35 bg-background/70"
                        : "border-border/60 bg-secondary/10 opacity-75"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="checkbox"
                          aria-label={`Select candidate #${item.rank}`}
                          checked={item.is_selected}
                          disabled={isBatchActive || mutatingItemId === item.id}
                          onChange={() => handleToggleItemSelect(item)}
                          className="rounded border-border accent-primary h-4 w-4 cursor-pointer"
                        />
                        <Badge variant="outline" className="font-mono text-[11px] font-bold">
                          #{item.rank}
                        </Badge>
                        {item.category && (
                          <Badge variant="secondary" className="text-[10px] uppercase">
                            {item.category}
                          </Badge>
                        )}
                        <span className="text-xs font-mono text-muted-foreground">
                          {formatTimecode(item.start_ms)} – {formatTimecode(item.end_ms)} ({durSec}s)
                        </span>
                        {item.composite_score !== null && item.composite_score !== undefined && (
                          <Badge className="bg-emerald-500/15 text-emerald-300 border-emerald-500/30 font-mono text-[11px]">
                            Score {item.composite_score.toFixed(1)}
                          </Badge>
                        )}
                      </div>

                      <div className="flex items-center gap-2">
                        <EntityStatusBadge status={item.status} />
                        {item.subtitle_status === "GENERATED" && (
                          <Badge variant="outline" className="text-[10px] text-emerald-400 border-emerald-500/30 gap-1">
                            <CheckCircle2 className="h-3 w-3" /> Subtitles Ready
                          </Badge>
                        )}
                      </div>
                    </div>

                    {item.hook_sentence && (
                      <p className="text-xs font-medium text-foreground italic">"{item.hook_sentence}"</p>
                    )}

                    {item.transcript_excerpt && (
                      <p className="text-xs text-muted-foreground line-clamp-2 leading-relaxed">
                        {item.transcript_excerpt}
                      </p>
                    )}

                    {item.explanation && (
                      <p className="text-[11px] text-zinc-400 bg-secondary/30 px-2.5 py-1.5 rounded-md border border-border/40">
                        {item.explanation}
                      </p>
                    )}

                    {item.error_message && (
                      <div className="text-[11px] text-rose-300 bg-rose-500/10 border border-rose-500/25 px-2.5 py-1.5 rounded-md">
                        {item.error_message}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border/40">
                      <div className="flex flex-wrap items-center gap-2">
                        {onPreviewTime && item.start_ms !== null && item.start_ms !== undefined && (
                          <Button
                            variant="secondary"
                            size="sm"
                            className="h-7 text-xs gap-1"
                            onClick={() => onPreviewTime((item.start_ms || 0) / 1000)}
                          >
                            <Play className="h-3 w-3 text-primary" />
                            Preview
                          </Button>
                        )}

                        <select
                          aria-label={`Framing mode for candidate #${item.rank}`}
                          value={item.conversion_mode}
                          disabled={isBatchActive || mutatingItemId === item.id}
                          onChange={(e) => handleChangeItemMode(item, e.target.value as ConversionMode)}
                          className="h-7 rounded border border-border bg-background px-2 text-[11px] text-foreground"
                        >
                          {FRAMING_MODES.map((m) => (
                            <option key={m.value} value={m.value}>
                              {m.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        {!isBatchActive && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={mutatingItemId === item.id}
                            onClick={() => handleRegenerateItem(item)}
                            className="h-7 text-xs gap-1"
                            data-testid={`ai-regenerate-item-${item.id}`}
                          >
                            <RefreshCw className={`h-3 w-3 ${mutatingItemId === item.id ? "animate-spin" : ""}`} />
                            {canOpenStudio ? "Regenerate" : "Generate Clip"}
                          </Button>
                        )}

                        {canOpenStudio && item.clip_id && (
                          <>
                            <Button asChild size="sm" className="h-7 text-xs gap-1">
                              <Link to={`/studio/${item.clip_id}`}>
                                <Scissors className="h-3 w-3" />
                                Studio
                              </Link>
                            </Button>
                            <Button asChild variant="ghost" size="iconSm" className="h-7 w-7" title="Download 9:16 MP4">
                              <a href={api.clips.getDownloadUrl(item.clip_id)} download>
                                <Download className="h-3.5 w-3.5" />
                              </a>
                            </Button>
                            {item.subtitle_status === "GENERATED" && (
                              <Button asChild variant="ghost" size="iconSm" className="h-7 w-7" title="Export ASS Subtitles">
                                <a href={api.subtitles.getAssUrl(item.clip_id)} download>
                                  <FileCode2 className="h-3.5 w-3.5" />
                                </a>
                              </Button>
                            )}
                          </>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </CardContent>
          )}
        </Card>
      )}
    </div>
  );
};
