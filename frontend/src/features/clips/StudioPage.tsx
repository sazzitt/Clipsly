import React, { useCallback, useEffect, useRef, useState } from "react";
import { useParams, Link } from "react-router-dom";
import {
  Scissors,
  ArrowLeft,
  Download,
  RotateCcw,
  AlertCircle,
  Loader2,
  StopCircle,
  FileVideo,
  Play,
  Pause,
  Volume2,
  VolumeX,
  Film,
  Sparkles,
  CheckCircle2,
  Eye,
  AlertTriangle,
  Wand2,
  RefreshCw,
} from "lucide-react";
import { PageContainer } from "../../components/layout/PageContainer";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Badge } from "../../components/ui/badge";
import { Skeleton } from "../../components/ui/skeleton";
import { Progress } from "../../components/ui/progress";
import { EntityStatusBadge } from "../../components/management";
import { api, ClipslyApiError } from "../../services/api";
import { useToast } from "../../hooks/useToast";
import { Clip, ExportJob, ProcessingJob } from "../../types/api";
import { ClipConfigPanel } from "./components/ClipConfigPanel";
import { useClipEditorConfig } from "./hooks/useClipEditorConfig";
import {
  SubtitleLiveOverlay,
  SubtitleTimeline,
  SubtitleEventEditor,
  SubtitleStylingPanel,
  useSubtitleWorkstation,
} from "../subtitles";

function formatBytes(bytes?: number | null): string {
  if (!bytes || bytes <= 0) return "N/A";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.floor(Math.log(bytes) / Math.log(1024));
  return `${(bytes / Math.pow(1024, i)).toFixed(1)} ${units[i]}`;
}

export const StudioPage: React.FC = () => {
  const { clipId } = useParams<{ clipId: string }>();
  const { toast } = useToast();

  const [clip, setClip] = useState<Clip | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [isPlaybackError, setIsPlaybackError] = useState<boolean>(false);
  const [playbackErrorMessage, setPlaybackErrorMessage] = useState<string | null>(null);
  const [isVideoBuffering, setIsVideoBuffering] = useState<boolean>(false);

  // Active generation tracking
  const [activeJob, setActiveJob] = useState<ProcessingJob | null>(null);
  const [isCancelling, setIsCancelling] = useState<boolean>(false);
  const [isGeneratingSubtitles, setIsGeneratingSubtitles] = useState<boolean>(false);
  const [selectedSubtitleLanguage, setSelectedSubtitleLanguage] = useState<string>("hinglish");

  // Subtitle burn-in & MP4 export tracking
  const [activeExport, setActiveExport] = useState<ExportJob | null>(null);
  const [isTriggeringExport, setIsTriggeringExport] = useState<boolean>(false);
  const [isCancellingExport, setIsCancellingExport] = useState<boolean>(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [previewBurnedExport, setPreviewBurnedExport] = useState<boolean>(false);
  const [exportForceCpu, setExportForceCpu] = useState<boolean>(false);

  // Video element & container refs
  const videoRef = useRef<HTMLVideoElement>(null);
  const videoContainerRef = useRef<HTMLDivElement>(null);
  const pendingSeekSecRef = useRef<number | null>(null);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [isMuted, setIsMuted] = useState<boolean>(false);
  const [containerDimensions, setContainerDimensions] = useState<{ width: number; height: number }>({
    width: 340,
    height: 604,
  });

  const handleClipUpdated = useCallback((updated: Clip) => {
    setClip(updated);
  }, []);

  const handleRenderQueued = useCallback(
    (res: { job_id: string; video_id: string }) => {
      setPreviewBurnedExport(false);
      setIsPlaying(false);
      setActiveJob({
        id: res.job_id,
        video_id: res.video_id,
        job_type: "CLIP_GENERATION",
        status: "QUEUED",
        progress_percent: 0,
        current_step: "Queued for 9:16 re-render",
        created_at: new Date().toISOString(),
      });
      toast({
        title: "Clip Render Queued",
        description: "Re-rendering 9:16 clip with updated boundaries and framing.",
      });
    },
    [toast]
  );

  // Clip configuration & boundaries editor hook (bounded 30-snapshot undo/redo)
  const clipConfig = useClipEditorConfig({
    clip,
    onClipUpdated: handleClipUpdated,
    onRenderQueued: handleRenderQueued,
  });

  // Interactive Subtitle Workstation hook
  const subtitles = useSubtitleWorkstation({
    clipId: clipId || "",
    clipDurationMs: clip?.duration_ms || 10000,
  });
  const { reloadTrack, setCurrentTimeMs } = subtitles;

  useEffect(() => {
    if (subtitles.track?.language) {
      setSelectedSubtitleLanguage(subtitles.track.language);
    }
  }, [subtitles.track?.language]);

  useEffect(() => {
    const controller = new AbortController();
    if (!subtitles.track && typeof api.subtitles?.getLanguages === "function") {
      api.subtitles
        .getLanguages(controller.signal)
        .then((res) => {
          if (res?.default_language) {
            setSelectedSubtitleLanguage(res.default_language);
          }
        })
        .catch(() => {
          // Keep safe Hinglish default
        });
    }
    return () => controller.abort();
  }, [subtitles.track]);

  const fetchClip = useCallback(async () => {
    if (!clipId) return;
    setIsLoading(true);
    setError(null);
    setActiveJob(null);
    setActiveExport(null);
    setExportError(null);
    setPreviewBurnedExport(false);
    setIsPlaying(false);
    setIsPlaybackError(false);
    setPlaybackErrorMessage(null);
    setMediaRevision(0);
    lastCompletedAtRef.current = undefined;
    lastStatusRef.current = undefined;
    pendingSeekSecRef.current = null;

    try {
      const data = await api.clips.get(clipId);
      setClip(data);

      // If clip is in progress, find active job
      if (data.status === "QUEUED" || data.status === "PROCESSING") {
        const jobs = await api.jobs.list({ video_id: data.video_id, limit: 10 });
        const matchingJob = jobs.items.find(
          (j) =>
            j.job_type === "CLIP_GENERATION" &&
            (j.status === "QUEUED" || j.status === "PROCESSING")
        );
        if (matchingJob) {
          setActiveJob(matchingJob);
        }
      }

      // Load latest subtitle burn-in export for this clip (non-blocking)
      try {
        if (typeof api.exports?.list === "function") {
          const expRes = await api.exports.list({
            clip_id: clipId,
            limit: 1,
            sort_by: "created_at",
            order: "desc",
          });
          if (expRes?.items?.length > 0) {
            setActiveExport(expRes.items[0]);
          } else {
            setActiveExport(null);
          }
        }
      } catch {
        // Export history lookup should not block clip inspection in Studio
      }
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to load clip details.";
      setError(msg);
    } finally {
      setIsLoading(false);
    }
  }, [clipId]);

  useEffect(() => {
    fetchClip();
  }, [fetchClip]);

  // Warn user before leaving page with unsaved clip or subtitle edits
  useEffect(() => {
    if (!clipConfig.hasUnsavedChanges && !subtitles.hasUnsavedChanges) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [clipConfig.hasUnsavedChanges, subtitles.hasUnsavedChanges]);

  // Polling if clip is in active generation
  useEffect(() => {
    if (!clip || (clip.status !== "QUEUED" && clip.status !== "PROCESSING")) {
      return;
    }

    const interval = setInterval(async () => {
      try {
        const updated = await api.clips.get(clip.id);
        setClip(updated);

        if (updated.status === "COMPLETED") {
          setIsPlaybackError(false);
          setPlaybackErrorMessage(null);
          toast({
            title: "Clip Generated",
            description: "Vertical 9:16 clip is ready for interactive preview.",
          });
          reloadTrack();
        } else if (updated.status === "FAILED") {
          toast({
            title: "Generation Failed",
            description: updated.error_message || "Video rendering failed.",
            variant: "destructive",
          });
        }

        // Poll associated job for progress %
        const jobs = await api.jobs.list({ video_id: updated.video_id, limit: 5 });
        const runningJob = jobs.items.find((j) => j.job_type === "CLIP_GENERATION");
        if (runningJob) {
          setActiveJob(runningJob);
        }
      } catch (err) {
        console.warn("Polling error in Studio:", err);
      }
    }, 1500);

    return () => clearInterval(interval);
  }, [clip, toast, reloadTrack]);

  // Reload HTML5 video stream cleanly after an in-place re-render completes
  const [mediaRevision, setMediaRevision] = useState<number>(0);
  const lastCompletedAtRef = useRef<string | null | undefined>(undefined);
  const lastStatusRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!clip) return;
    const prevStatus = lastStatusRef.current;
    const prevCompletedAt = lastCompletedAtRef.current;
    if (clip.status === "COMPLETED") {
      const transitionedFromActiveRender = prevStatus === "QUEUED" || prevStatus === "PROCESSING";
      const completedAtChanged = Boolean(prevCompletedAt && clip.completed_at && prevCompletedAt !== clip.completed_at);
      if (transitionedFromActiveRender || completedAtChanged) {
        setMediaRevision((r) => r + 1);
        setIsPlaybackError(false);
        setPlaybackErrorMessage(null);
      }
      if (clip.completed_at) {
        lastCompletedAtRef.current = clip.completed_at;
      }
    }
    lastStatusRef.current = clip.status;
  }, [clip]);

  // Poll active subtitle burn-in export job progress
  useEffect(() => {
    if (!activeExport || (activeExport.status !== "QUEUED" && activeExport.status !== "RENDERING")) {
      return;
    }

    const interval = setInterval(async () => {
      try {
        const updatedExport = await api.exports.get(activeExport.id);
        setActiveExport(updatedExport);

        if (updatedExport.status === "COMPLETED") {
          setExportError(null);
          toast({
            title: "Subtitled MP4 Ready",
            description: `Burn-in render completed via ${updatedExport.encoder}.`,
          });
        } else if (updatedExport.status === "FAILED") {
          setExportError(updatedExport.error_message || "Subtitle burn-in render failed.");
          toast({
            title: "Burn-In Render Failed",
            description: updatedExport.error_message || "FFmpeg subtitle burn-in failed.",
            variant: "destructive",
          });
        }
      } catch (err) {
        console.warn("Export polling error in Studio:", err);
      }
    }, 1000);

    return () => clearInterval(interval);
  }, [activeExport, toast]);

  // High-resolution requestAnimationFrame playback clock active ONLY while video plays
  useEffect(() => {
    if (!isPlaying) return;

    let rafId: number | null = null;
    let cancelled = false;

    const tick = () => {
      if (cancelled) return;
      const vid = videoRef.current;
      if (vid && !vid.paused && !vid.ended) {
        const ms = Math.round(vid.currentTime * 1000);
        setCurrentTimeMs(ms);
        rafId = requestAnimationFrame(tick);
      } else {
        setIsPlaying(false);
      }
    };

    rafId = requestAnimationFrame(tick);

    return () => {
      cancelled = true;
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
      }
    };
  }, [isPlaying, setCurrentTimeMs]);

  // Measure video player container for exact 9:16 subtitle scaling
  useEffect(() => {
    const updateSize = () => {
      if (videoContainerRef.current) {
        const rect = videoContainerRef.current.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          setContainerDimensions({
            width: Math.round(rect.width),
            height: Math.round(rect.height),
          });
        }
      }
    };

    updateSize();
    window.addEventListener("resize", updateSize);
    return () => window.removeEventListener("resize", updateSize);
  }, [clip?.status]);

  // Cancel generation
  const handleCancelGeneration = async () => {
    if (!clipId) return;
    setIsCancelling(true);
    try {
      await api.clips.cancel(clipId);
      toast({
        title: "Cancelled",
        description: "Clip generation was cancelled.",
      });
      fetchClip();
    } catch (err: unknown) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to cancel clip.";
      toast({
        title: "Cancellation Error",
        description: msg,
        variant: "destructive",
      });
    } finally {
      setIsCancelling(false);
    }
  };

  // Generate or re-sync subtitle track from source transcript
  const handleGenerateOrResyncSubtitles = async (isResync = false) => {
    if (!clipId || !clip) return;
    if (clipConfig.hasUnsavedChanges) {
      toast({
        title: "Save Clip Changes First",
        description: "Save or apply your updated clip boundaries before re-syncing subtitles from the transcript.",
        variant: "destructive",
      });
      return;
    }
    if (
      isResync &&
      (subtitles.hasUnsavedChanges || subtitles.events.some((ev) => ev.is_modified)) &&
      !window.confirm(
        "Re-syncing from the transcript will replace customized subtitle captions and timings while keeping your preset styling. Continue?"
      )
    ) {
      return;
    }
    setIsGeneratingSubtitles(true);
    try {
      await api.subtitles.generateTrack(clipId, {
        preset_name:
          subtitles.styleConfig?.preset_name ||
          subtitles.track?.preset_name ||
          clip.subtitle_style_preset ||
          "KARAOKE_AMBER",
        language: selectedSubtitleLanguage,
      });
      await reloadTrack();
      toast({
        title: isResync ? "Subtitles Re-Synced" : "Subtitles Generated",
        description: "Synchronized clip-relative caption track compiled and saved.",
      });
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to generate subtitles from transcript.";
      toast({
        title: "Subtitle Generation Failed",
        description: msg,
        variant: "destructive",
      });
    } finally {
      setIsGeneratingSubtitles(false);
    }
  };

  // Switch between Live Editor Preview and Final Rendered Preview while keeping playhead synced
  const setPreviewMode = (useBurned: boolean) => {
    if (useBurned === previewBurnedExport) return;
    if (videoRef.current) {
      pendingSeekSecRef.current = videoRef.current.currentTime;
      if (!videoRef.current.paused) {
        videoRef.current.pause();
      }
    }
    setIsPlaying(false);
    setIsPlaybackError(false);
    setPlaybackErrorMessage(null);
    setPreviewBurnedExport(useBurned);
  };

  // Video playback time update handler
  const handleTimeUpdate = () => {
    if (videoRef.current) {
      const ms = Math.round(videoRef.current.currentTime * 1000);
      subtitles.setCurrentTimeMs(ms);
    }
  };

  const handleLoadedMetadata = () => {
    setIsVideoBuffering(false);
    if (pendingSeekSecRef.current !== null && videoRef.current) {
      const rawTarget = Math.max(0, pendingSeekSecRef.current);
      const dur = videoRef.current.duration;
      const target =
        Number.isFinite(dur) && dur > 0 ? Math.min(dur, rawTarget) : rawTarget;
      pendingSeekSecRef.current = null;
      videoRef.current.currentTime = target;
      subtitles.setCurrentTimeMs(Math.round(target * 1000));
    }
  };

  // Seek handler from timeline or event editor
  const handleSeek = (timeMs: number) => {
    const clampedMs = Math.max(0, Math.min(clip?.duration_ms || timeMs, timeMs));
    if (videoRef.current) {
      videoRef.current.currentTime = clampedMs / 1000;
    }
    subtitles.setCurrentTimeMs(clampedMs);
  };

  // Play / Pause toggle
  const togglePlay = useCallback(() => {
    if (!videoRef.current) return;
    if (videoRef.current.paused) {
      const playPromise = videoRef.current.play();
      if (playPromise && typeof playPromise.catch === "function") {
        playPromise.catch(() => setIsPlaying(false));
      }
      setIsPlaying(true);
    } else {
      videoRef.current.pause();
      setIsPlaying(false);
    }
  }, []);

  // Toggle mute
  const toggleMute = () => {
    if (!videoRef.current) return;
    videoRef.current.muted = !videoRef.current.muted;
    setIsMuted(videoRef.current.muted);
  };

  // Timeline event selection handler
  const handleSelectEvent = (eventId: string | null) => {
    subtitles.setSelectedEventId(eventId);
    if (eventId) {
      const ev = subtitles.events.find((e) => e.id === eventId);
      if (ev && videoRef.current) {
        videoRef.current.currentTime = ev.start_ms / 1000;
        subtitles.setCurrentTimeMs(ev.start_ms);
      }
    }
  };

  // Split at playhead helper
  const handleSplitAtPlayhead = (eventId: string, splitMs: number) => {
    subtitles.splitEvent(eventId, splitMs);
    toast({
      title: "Subtitle Split",
      description: `Split subtitle event at ${(splitMs / 1000).toFixed(2)}s.`,
    });
  };

  // Merge with next helper
  const handleMergeWithNext = (eventId: string) => {
    const evIndex = subtitles.events.findIndex((e) => e.id === eventId);
    if (evIndex >= 0 && evIndex < subtitles.events.length - 1) {
      const nextEv = subtitles.events[evIndex + 1];
      subtitles.mergeEvents([eventId, nextEv.id]);
      toast({
        title: "Subtitles Merged",
        description: `Merged events #${evIndex + 1} and #${evIndex + 2}.`,
      });
    }
  };

  // Save all subtitle modifications
  const handleSaveSubtitles = async () => {
    const ok = await subtitles.saveAll();
    if (ok) {
      toast({
        title: "Subtitles Saved",
        description: "All changes committed and ASS document recompiled.",
      });
    } else {
      toast({
        title: "Save Failed",
        description: subtitles.error || "Could not save subtitle changes.",
        variant: "destructive",
      });
    }
  };

  // Save clip config with toast feedback
  const handleSaveClipConfig = useCallback(async () => {
    const saved = await clipConfig.saveConfig();
    if (saved) {
      toast({
        title: "Clip Configuration Saved",
        description: saved.media_needs_rerender
          ? "Changes saved. Re-render the 9:16 video to apply boundary or framing edits."
          : "Clip configuration saved to database.",
      });
    } else if (clipConfig.apiError || clipConfig.validationError) {
      toast({
        title: "Could Not Save Clip",
        description: clipConfig.apiError || clipConfig.validationError || "Validation failed.",
        variant: "destructive",
      });
    }
  }, [clipConfig, toast]);

  const handleRenderClip = useCallback(
    (forceCpu?: boolean) => clipConfig.renderClip(Boolean(forceCpu)),
    [clipConfig]
  );

  // Trigger FFmpeg subtitle burn-in render for this clip
  const handleTriggerBurnInExport = async () => {
    if (!clipId) return;
    setIsTriggeringExport(true);
    setExportError(null);
    setPreviewBurnedExport(false);
    try {
      const reqPayload = exportForceCpu ? { force_cpu: true } : {};
      const res = await api.exports.renderClip(clipId, reqPayload);
      setActiveExport(res.export);
      toast({
        title: "Burn-In Render Queued",
        description: `Queued subtitle burn-in (${res.encoder}).`,
      });
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to queue subtitle burn-in render.";
      setExportError(msg);
      toast({
        title: "Render Rejected",
        description: msg,
        variant: "destructive",
      });
    } finally {
      setIsTriggeringExport(false);
    }
  };

  // Cancel active or queued burn-in render
  const handleCancelBurnInExport = async () => {
    if (!activeExport) return;
    setIsCancellingExport(true);
    try {
      const res = await api.exports.cancel(activeExport.id);
      if (res.export) {
        setActiveExport(res.export);
      } else {
        setActiveExport((prev) => (prev ? { ...prev, status: "CANCELLED" } : null));
      }
      toast({
        title: "Render Cancelled",
        description: "Subtitle burn-in export job was cancelled.",
      });
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to cancel burn-in export.";
      setExportError(msg);
      toast({
        title: "Cancel Failed",
        description: msg,
        variant: "destructive",
      });
    } finally {
      setIsCancellingExport(false);
    }
  };

  // Global Keyboard shortcuts: Space for play/pause, Ctrl+Z for undo, Ctrl+Y for redo
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      const tag = el?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;

      const inClipConfigContext = Boolean(
        el?.closest('[data-testid="clip-config-panel"], [data-testid="clip-source-trim-section"]')
      );

      if (e.code === "Space") {
        if (
          el?.closest(
            "button, a, [role='button'], [role='radio'], [role='slider'], [contenteditable='true']"
          )
        ) {
          return;
        }
        e.preventDefault();
        togglePlay();
      } else if ((e.ctrlKey || e.metaKey) && (e.key === "z" || e.key === "Z")) {
        e.preventDefault();
        if (inClipConfigContext) {
          if (e.shiftKey) {
            if (clipConfig.canRedo) clipConfig.redo();
          } else {
            if (clipConfig.canUndo) clipConfig.undo();
          }
        } else if (e.shiftKey) {
          if (subtitles.canRedo) subtitles.redo();
        } else {
          if (subtitles.canUndo) subtitles.undo();
        }
      } else if ((e.ctrlKey || e.metaKey) && (e.key === "y" || e.key === "Y")) {
        e.preventDefault();
        if (inClipConfigContext) {
          if (clipConfig.canRedo) clipConfig.redo();
        } else if (subtitles.canRedo) {
          subtitles.redo();
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [clipConfig, subtitles, togglePlay]);

  const baseStreamUrl = clipId ? api.clips.getStreamUrl(clipId) : "";
  const streamUrl =
    baseStreamUrl && mediaRevision > 0 ? `${baseStreamUrl}?v=${mediaRevision}` : baseStreamUrl;
  const downloadUrl = clipId ? api.clips.getDownloadUrl(clipId) : "";
  const assUrl = clipId ? api.subtitles.getAssUrl(clipId) : "";
  const burnedReady = Boolean(
    activeExport && activeExport.status === "COMPLETED" && activeExport.file_exists !== false
  );
  const burnedStreamUrl = burnedReady && activeExport ? api.exports.getStreamUrl(activeExport.id) : "";
  const burnedDownloadUrl =
    burnedReady && activeExport ? api.exports.getDownloadUrl(activeExport.id) : "";
  const isShowingBurnedPreview = Boolean(previewBurnedExport && burnedStreamUrl);
  const activeVideoSrc = isShowingBurnedPreview ? burnedStreamUrl : streamUrl;

  const isClipBusy = Boolean(clip && (clip.status === "QUEUED" || clip.status === "PROCESSING"));
  const isExportActive = Boolean(
    activeExport && (activeExport.status === "QUEUED" || activeExport.status === "RENDERING")
  );
  const anyUnsavedEdits = clipConfig.hasUnsavedChanges || subtitles.hasUnsavedChanges;
  const hasOutOfRangeSubtitles = Boolean(
    clip &&
      clip.duration_ms > 0 &&
      subtitles.events.some((ev) => ev.end_ms > clip.duration_ms)
  );
  const confirmLeaveIfUnsaved = (e: React.MouseEvent) => {
    if (
      anyUnsavedEdits &&
      !window.confirm("You have unsaved clip or subtitle edits. Discard them and leave Studio?")
    ) {
      e.preventDefault();
    }
  };

  const exportCreatedMs = activeExport?.created_at ? Date.parse(activeExport.created_at) : NaN;
  const clipCompletedMs = clip?.completed_at ? Date.parse(clip.completed_at) : NaN;
  const trackUpdatedMs = subtitles.track?.updated_at ? Date.parse(subtitles.track.updated_at) : NaN;
  const exportIsStale = Boolean(
    burnedReady &&
      (clipConfig.mediaNeedsRerender ||
        anyUnsavedEdits ||
        (!Number.isNaN(exportCreatedMs) &&
          ((!Number.isNaN(clipCompletedMs) && clipCompletedMs > exportCreatedMs + 1000) ||
            (!Number.isNaN(trackUpdatedMs) && trackUpdatedMs > exportCreatedMs + 1000))))
  );

  const canRenderBurnedMp4 = Boolean(
    clip?.status === "COMPLETED" &&
      !clipConfig.mediaNeedsRerender &&
      !clipConfig.hasUnsavedChanges &&
      !hasOutOfRangeSubtitles &&
      subtitles.track &&
      subtitles.track.is_enabled &&
      subtitles.track.compile_status === "COMPILED" &&
      !subtitles.hasUnsavedChanges &&
      !isExportActive &&
      !isTriggeringExport
  );

  // Neighbor bounds and adjacency for selected event
  const selectedEventIdx = subtitles.events.findIndex((e) => e.id === subtitles.selectedEventId);
  const nextEventExists = selectedEventIdx >= 0 && selectedEventIdx < subtitles.events.length - 1;
  const prevEventEndMs = selectedEventIdx > 0 ? subtitles.events[selectedEventIdx - 1].end_ms : 0;
  const nextEventStartMs = nextEventExists
    ? subtitles.events[selectedEventIdx + 1].start_ms
    : undefined;

  return (
    <PageContainer
      title={clip ? `Studio: ${clip.title}` : `Studio: ${clipId || "Draft"}`}
      description="Unified clip framing editor, synchronized 9:16 preview, subtitle timeline, and verified MP4 export."
      action={
        <div className="flex flex-wrap items-center gap-2">
          {anyUnsavedEdits && (
            <Badge
              variant="outline"
              className="text-[11px] border-amber-500/60 text-amber-300 bg-amber-500/10"
              data-testid="studio-unsaved-indicator"
            >
              Unsaved Edits
            </Badge>
          )}

          {clip && clip.status === "COMPLETED" && (
            <>
              <Button asChild variant="outline" size="sm" className="gap-1.5 h-8 text-xs">
                <Link to={`/publishing?clipId=${encodeURIComponent(clip.id)}`} onClick={confirmLeaveIfUnsaved}>
                  <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
                  <span>Publish &amp; Rights</span>
                </Link>
              </Button>
              <Button asChild variant="outline" size="sm" className="gap-1.5 h-8 text-xs">
                <a href={assUrl} download={`subtitles_${clip.id.slice(0, 8)}.ass`}>
                  <Download className="h-3.5 w-3.5 text-primary" />
                  <span>Export ASS</span>
                </a>
              </Button>
              <Button asChild variant="outline" size="sm" className="gap-1.5 h-8 text-xs">
                <a href={downloadUrl} download={clip.output_filename || `${clip.title}.mp4`}>
                  <Download className="h-3.5 w-3.5" />
                  <span>Download MP4</span>
                </a>
              </Button>
            </>
          )}

          {burnedDownloadUrl && activeExport && (
            <Button asChild variant="default" size="sm" className="gap-1.5 h-8 text-xs">
              <a href={burnedDownloadUrl} download={activeExport.output_filename}>
                <Download className="h-3.5 w-3.5" />
                <span>Subtitled MP4</span>
              </a>
            </Button>
          )}

          {clip && (
            <Button asChild variant="ghost" size="sm" className="gap-1.5 h-8 text-xs">
              <Link to={`/video/${clip.video_id}`} onClick={confirmLeaveIfUnsaved}>
                <Film className="h-3.5 w-3.5" />
                <span>Source Video</span>
              </Link>
            </Button>
          )}

          <Button asChild variant="outline" size="sm" className="gap-2 h-8 text-xs">
            <Link to="/clips" onClick={confirmLeaveIfUnsaved}>
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Back to Clips</span>
            </Link>
          </Button>
        </div>
      }
    >
      {isLoading ? (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="lg:col-span-7">
            <Skeleton className="h-[520px] w-full rounded-xl" />
          </div>
          <div className="lg:col-span-5">
            <Skeleton className="h-[520px] w-full rounded-xl" />
          </div>
        </div>
      ) : error ? (
        <Card className="p-8 text-center border-destructive/30 bg-destructive/10 space-y-3">
          <AlertCircle className="h-8 w-8 text-destructive mx-auto" />
          <h3 className="text-sm font-semibold text-destructive">Failed to Load Clip</h3>
          <p className="text-xs text-muted-foreground">{error}</p>
          <Button onClick={fetchClip} variant="outline" size="sm" className="text-xs mt-2">
            <RotateCcw className="h-3 w-3 mr-1.5" />
            Retry
          </Button>
        </Card>
      ) : !clip ? (
        <Card className="p-8 text-center space-y-2">
          <AlertCircle className="h-6 w-6 text-muted-foreground mx-auto" />
          <h3 className="text-sm font-semibold text-foreground">Clip Not Found</h3>
          <p className="text-xs text-muted-foreground">The requested clip ID does not exist.</p>
        </Card>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          {/* Left Column: 9:16 Vertical Preview Player + Unified Clip/Subtitle Timeline */}
          <div className="lg:col-span-7 space-y-4 flex flex-col items-center">
            {/* Player Card */}
            <Card className="w-full p-4 md:p-6 bg-black/60 border-border/80 flex flex-col items-center justify-center min-h-[500px] space-y-3">
              {/* Preview Source Switcher & Honest Live vs Rendered Mode Indicator */}
              {clip.status === "COMPLETED" && (
                <div
                  className="w-full flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-zinc-800/80"
                  data-testid="preview-mode-bar"
                >
                  <div className="flex items-center gap-2">
                    <Badge
                      variant="outline"
                      className={`text-[10px] font-mono ${
                        isShowingBurnedPreview
                          ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                          : "border-violet-500/60 bg-violet-500/15 text-violet-300"
                      }`}
                      data-testid="preview-mode-badge"
                    >
                      {isShowingBurnedPreview
                        ? `FINAL RENDERED MP4 (${activeExport?.encoder || "MP4"})`
                        : "LIVE EDITOR PREVIEW • DOM Overlay"}
                    </Badge>
                  </div>

                  <div className="flex items-center rounded-lg border border-zinc-800 bg-zinc-950/90 p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setPreviewMode(false)}
                      data-testid="preview-live-btn"
                      className={`px-2.5 py-1 rounded-md transition-colors ${
                        !isShowingBurnedPreview
                          ? "bg-primary text-primary-foreground font-medium"
                          : "text-zinc-400 hover:text-zinc-200"
                      }`}
                    >
                      Live Preview
                    </button>
                    <button
                      type="button"
                      disabled={!burnedStreamUrl}
                      onClick={() => setPreviewMode(true)}
                      data-testid="preview-burned-btn"
                      title={
                        burnedStreamUrl
                          ? "Inspect final burned-in MP4 output (live DOM overlay disabled)"
                          : "Render a burned-in MP4 export first to inspect final output"
                      }
                      className={`px-2.5 py-1 rounded-md transition-colors ${
                        isShowingBurnedPreview
                          ? "bg-emerald-600 text-white font-medium"
                          : !burnedStreamUrl
                          ? "text-zinc-600 cursor-not-allowed"
                          : "text-zinc-400 hover:text-zinc-200"
                      }`}
                    >
                      Final Rendered Preview
                    </button>
                  </div>
                </div>
              )}

              {/* Staleness Alerts on Preview Canvas */}
              {clip.status === "COMPLETED" && clipConfig.mediaNeedsRerender && (
                <div
                  className="w-full px-3 py-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300 text-[11px] flex items-center gap-2"
                  data-testid="preview-rerender-warning"
                >
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    Saved or draft trim/framing differs from the streamed 9:16 MP4. Re-render clip to update video.
                  </span>
                </div>
              )}

              {isShowingBurnedPreview && exportIsStale && (
                <div
                  className="w-full px-3 py-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300 text-[11px] flex items-center gap-2"
                  data-testid="burned-preview-stale-warning"
                >
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    This burned MP4 predates newer clip or subtitle edits. Re-render the subtitled export to include latest changes.
                  </span>
                </div>
              )}

              {clip.status === "COMPLETED" ? (
                <div className="w-full flex flex-col items-center justify-center space-y-3">
                  {/* 9:16 Vertical Aspect Canvas Container with DOM Subtitle Overlay */}
                  <div
                    ref={videoContainerRef}
                    className="relative w-full max-w-[340px] aspect-[9/16] bg-black rounded-xl overflow-hidden shadow-2xl border border-zinc-800 flex items-center justify-center"
                    data-testid="video-player-container"
                  >
                    <video
                      ref={videoRef}
                      key={activeVideoSrc}
                      playsInline
                      preload="metadata"
                      onLoadStart={() => setIsVideoBuffering(true)}
                      onWaiting={() => setIsVideoBuffering(true)}
                      onLoadedMetadata={handleLoadedMetadata}
                      onLoadedData={() => setIsVideoBuffering(false)}
                      onCanPlay={() => setIsVideoBuffering(false)}
                      onTimeUpdate={handleTimeUpdate}
                      onSeeking={handleTimeUpdate}
                      onSeeked={handleTimeUpdate}
                      onPlay={() => setIsPlaying(true)}
                      onPause={() => setIsPlaying(false)}
                      onEnded={() => setIsPlaying(false)}
                      className="w-full h-full object-contain"
                      data-testid="clip-video-player"
                      onError={(e) => {
                        console.error("Clip video playback error:", e);
                        setIsVideoBuffering(false);
                        setIsPlaybackError(true);
                        setPlaybackErrorMessage(
                          isShowingBurnedPreview
                            ? "Failed to decode burned-in export MP4 stream."
                            : "Failed to decode vertical video stream."
                        );
                      }}
                    >
                      <source src={activeVideoSrc} type="video/mp4" />
                      Your browser does not support HTML5 MP4 video playback.
                    </video>

                    {/* Live Synchronized Subtitle Overlay (hidden when inspecting burned-in MP4) */}
                    {!isShowingBurnedPreview && (
                      <SubtitleLiveOverlay
                        events={subtitles.events}
                        currentTimeMs={subtitles.currentTimeMs}
                        styleConfig={subtitles.styleConfig}
                        containerWidth={containerDimensions.width}
                        containerHeight={containerDimensions.height}
                      />
                    )}

                    {isVideoBuffering && !isPlaybackError && (
                      <div className="absolute top-3 right-3 px-2 py-1 rounded bg-black/75 border border-zinc-700 text-[10px] font-mono text-zinc-300 flex items-center gap-1.5 z-20">
                        <Loader2 className="h-3 w-3 animate-spin text-primary" />
                        <span>Buffering...</span>
                      </div>
                    )}

                    {isPlaybackError && (
                      <div className="absolute inset-0 bg-black/85 flex flex-col items-center justify-center p-4 text-center space-y-2 z-30">
                        <AlertCircle className="h-6 w-6 text-rose-400" />
                        <p className="text-xs font-semibold text-rose-300">Playback Error</p>
                        <p className="text-[11px] text-zinc-400 leading-normal">
                          {playbackErrorMessage || "Unable to stream vertical MP4 from local server."}
                        </p>
                      </div>
                    )}
                  </div>

                  {/* Playback Controls & Video Details */}
                  <div className="flex flex-wrap items-center justify-between w-full max-w-[420px] gap-3 px-1 text-xs text-muted-foreground">
                    <div className="flex items-center gap-2">
                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={togglePlay}
                        className="h-7 w-7 text-zinc-300 hover:text-white"
                        title={isPlaying ? "Pause (Space)" : "Play (Space)"}
                        data-testid="player-play-btn"
                      >
                        {isPlaying ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={toggleMute}
                        className="h-7 w-7 text-zinc-300 hover:text-white"
                        title={isMuted ? "Unmute" : "Mute"}
                        data-testid="player-mute-btn"
                      >
                        {isMuted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
                      </Button>
                      <span className="font-mono text-[11px] text-zinc-300" data-testid="player-time-readout">
                        {(subtitles.currentTimeMs / 1000).toFixed(1)}s /{" "}
                        {((clip.duration_ms || 0) / 1000).toFixed(1)}s
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[11px]">
                        9:16 • {clip.width || 1080}x{clip.height || 1920}
                      </span>
                      <Badge variant="outline" className="text-[10px] uppercase font-mono">
                        {clip.conversion_mode || clip.aspect_ratio_mode}
                      </Badge>
                    </div>
                  </div>
                </div>
              ) : clip.status === "QUEUED" || clip.status === "PROCESSING" ? (
                /* In-Progress State */
                <div className="w-full max-w-md p-6 rounded-xl border border-border bg-card/70 text-center space-y-4">
                  <div className="flex justify-center">
                    <div className="p-3 rounded-full bg-primary/10 text-primary">
                      <Loader2 className="h-8 w-8 animate-spin" />
                    </div>
                  </div>
                  <div>
                    <h3 className="text-sm font-semibold text-foreground">
                      Rendering 9:16 Vertical Video...
                    </h3>
                    <p className="text-xs text-muted-foreground mt-1">
                      {activeJob?.current_step || "FFmpeg slicing and aspect ratio conversion in progress."}
                    </p>
                  </div>

                  <div className="space-y-1.5 text-left">
                    <div className="flex justify-between text-xs font-mono text-muted-foreground">
                      <span>Encoding Progress</span>
                      <span>{Math.round(activeJob?.progress_percent || 0)}%</span>
                    </div>
                    <Progress value={activeJob?.progress_percent || 0} className="h-2" />
                  </div>

                  <Button
                    variant="destructive"
                    size="sm"
                    onClick={handleCancelGeneration}
                    disabled={isCancelling}
                    className="gap-1.5 text-xs"
                  >
                    {isCancelling ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <StopCircle className="h-3.5 w-3.5" />
                    )}
                    <span>Cancel Encoding</span>
                  </Button>
                </div>
              ) : clip.status === "FAILED" ? (
                /* Failed State */
                <div className="w-full max-w-md p-6 rounded-xl border border-rose-500/30 bg-rose-500/10 text-center space-y-3">
                  <AlertCircle className="h-8 w-8 text-rose-400 mx-auto" />
                  <h3 className="text-sm font-semibold text-rose-300">Conversion Failed</h3>
                  <p className="text-xs text-zinc-400">
                    {clip.error_message || "The FFmpeg subprocess encountered an error while encoding."}
                  </p>
                  <Button
                    onClick={() => clipConfig.renderClip()}
                    disabled={clipConfig.isRendering || Boolean(clipConfig.validationError)}
                    variant="outline"
                    size="sm"
                    className="gap-1.5 text-xs mt-2"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    <span>Retry 9:16 Render</span>
                  </Button>
                </div>
              ) : clip.status === "CANCELLED" ? (
                /* Cancelled State */
                <div className="w-full max-w-md p-6 rounded-xl border border-border bg-card/70 text-center space-y-3">
                  <StopCircle className="h-8 w-8 text-amber-400 mx-auto" />
                  <h3 className="text-sm font-semibold text-foreground">Generation Cancelled</h3>
                  <p className="text-xs text-muted-foreground">
                    This clip generation job was stopped by the user.
                  </p>
                  <Button
                    onClick={() => clipConfig.renderClip()}
                    disabled={clipConfig.isRendering || Boolean(clipConfig.validationError)}
                    variant="outline"
                    size="sm"
                    className="gap-1.5 text-xs mt-2"
                  >
                    <Scissors className="h-3.5 w-3.5" />
                    <span>Re-Render 9:16 Clip</span>
                  </Button>
                </div>
              ) : (
                /* Draft / Unrendered State */
                <div className="w-full max-w-md p-8 rounded-xl border border-dashed border-border text-center space-y-3">
                  <Scissors className="h-8 w-8 text-primary mx-auto" />
                  <h3 className="text-sm font-semibold text-foreground">Unrendered Draft Clip</h3>
                  <p className="text-xs text-muted-foreground">
                    Configure boundaries and framing on the right, then render this clip to a 9:16 MP4.
                  </p>
                  <Button
                    onClick={() => clipConfig.renderClip()}
                    disabled={clipConfig.isRendering || Boolean(clipConfig.validationError)}
                    size="sm"
                    className="gap-1.5 text-xs mt-2 bg-primary text-primary-foreground"
                    data-testid="draft-render-clip-btn"
                  >
                    <Scissors className="h-3.5 w-3.5" />
                    <span>Render 9:16 Video</span>
                  </Button>
                </div>
              )}
            </Card>

            {/* Unified Interactive Clip Boundary & Subtitle Timeline Component */}
            <SubtitleTimeline
              clipDurationMs={clip.duration_ms}
              currentTimeMs={subtitles.currentTimeMs}
              events={subtitles.events}
              selectedEventId={subtitles.selectedEventId}
              onSelectEvent={handleSelectEvent}
              onSeek={handleSeek}
              onUpdateEventTiming={subtitles.updateEventTiming}
              onCommitTimingChange={subtitles.commitHistorySnapshot}
              onSplitAtPlayhead={handleSplitAtPlayhead}
              sourceDurationMs={clipConfig.sourceDurationMs}
              clipStartMs={clipConfig.draft.startMs}
              clipEndMs={clipConfig.draft.endMs}
              clipTitle={clipConfig.draft.title}
              onChangeClipBounds={isClipBusy ? undefined : clipConfig.updateBounds}
              onCommitClipBounds={clipConfig.commitHistorySnapshot}
            />
          </div>

          {/* Right Column: Clip Configuration, Subtitles, Styling, Export, Specifications */}
          <div className="lg:col-span-5 space-y-4">
            {/* Phase 19: Clip Configuration & Framing Panel */}
            <ClipConfigPanel
              clip={clip}
              draft={clipConfig.draft}
              draftDurationMs={clipConfig.draftDurationMs}
              sourceDurationMs={clipConfig.sourceDurationMs}
              validationError={clipConfig.validationError}
              apiError={clipConfig.apiError}
              hasUnsavedChanges={clipConfig.hasUnsavedChanges}
              mediaNeedsRerender={clipConfig.mediaNeedsRerender}
              canUndo={clipConfig.canUndo}
              canRedo={clipConfig.canRedo}
              isSaving={clipConfig.isSaving}
              isRendering={clipConfig.isRendering}
              isClipBusy={isClipBusy}
              hasActiveExport={isExportActive}
              onUpdateTitle={clipConfig.updateTitle}
              onUpdateBounds={clipConfig.updateBounds}
              onUpdateFramingMode={clipConfig.updateFramingMode}
              onUndo={clipConfig.undo}
              onRedo={clipConfig.redo}
              onDiscard={clipConfig.discardChanges}
              onSave={handleSaveClipConfig}
              onRender={handleRenderClip}
            />

            {/* Empty Track Prompt / Re-Sync Action */}
            {clip.status === "COMPLETED" && !subtitles.track && !subtitles.isLoading && (
              <Card className="border-dashed" data-testid="generate-subtitles-card">
                <CardHeader className="pb-2">
                  <CardTitle className="text-sm flex items-center gap-2">
                    <Wand2 className="h-4 w-4 text-primary" />
                    <span>No Subtitle Track Yet</span>
                  </CardTitle>
                  <CardDescription>
                    Generate clip-relative word-level captions from the source transcript.
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-2.5">
                  <div className="space-y-1">
                    <label
                      htmlFor="studio-subtitle-language-empty"
                      className="text-[11px] font-medium text-muted-foreground block"
                    >
                      Subtitle Language
                    </label>
                    <select
                      id="studio-subtitle-language-empty"
                      data-testid="studio-subtitle-language-select"
                      value={selectedSubtitleLanguage}
                      onChange={(e) => setSelectedSubtitleLanguage(e.target.value)}
                      disabled={isGeneratingSubtitles}
                      className="w-full h-8 rounded-md border border-border bg-background px-2 text-xs text-foreground"
                    >
                      <option value="hinglish">Hinglish (Roman Script) — Default</option>
                      <option value="english">English Translation</option>
                      <option value="hindi">Hindi (Devanagari)</option>
                      <option value="auto">Original / Auto Detected</option>
                    </select>
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    onClick={() => handleGenerateOrResyncSubtitles(false)}
                    disabled={isGeneratingSubtitles}
                    className="w-full gap-1.5 text-xs"
                    data-testid="generate-subtitles-btn"
                  >
                    {isGeneratingSubtitles ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Wand2 className="h-3.5 w-3.5" />
                    )}
                    <span>
                      {isGeneratingSubtitles ? "Generating Captions..." : "Generate Subtitles from Transcript"}
                    </span>
                  </Button>
                </CardContent>
              </Card>
            )}

            {clip.status === "COMPLETED" && subtitles.track && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/60 bg-card/50 px-2.5 py-1.5">
                  <div className="flex items-center gap-2">
                    <Badge
                      variant="outline"
                      className="text-[10px] font-mono uppercase bg-primary/10 text-primary border-primary/30"
                      data-testid="studio-subtitle-language-badge"
                    >
                      {subtitles.track.language || "hinglish"}
                    </Badge>
                    <select
                      aria-label="Subtitle output language"
                      data-testid="studio-subtitle-language-select"
                      value={selectedSubtitleLanguage}
                      onChange={(e) => setSelectedSubtitleLanguage(e.target.value)}
                      disabled={isGeneratingSubtitles || isClipBusy}
                      className="h-7 rounded border border-border bg-background px-2 text-[11px] text-foreground"
                    >
                      <option value="hinglish">Hinglish (Roman)</option>
                      <option value="english">English Translation</option>
                      <option value="hindi">Hindi (Devanagari)</option>
                      <option value="auto">Original / Auto Detected</option>
                    </select>
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => handleGenerateOrResyncSubtitles(true)}
                    disabled={isGeneratingSubtitles || isClipBusy}
                    className="h-7 px-2.5 text-[11px] gap-1.5 text-zinc-400 hover:text-foreground"
                    data-testid="resync-subtitles-btn"
                  >
                    {isGeneratingSubtitles ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3 w-3" />
                    )}
                    <span>Re-Sync Subtitles from Transcript</span>
                  </Button>
                </div>

                {subtitles.events.some((ev) => ev.needs_review) && (
                  <div
                    className="p-2.5 rounded-lg border border-amber-500/35 bg-amber-500/10 text-amber-300 text-[11px] flex items-start gap-2"
                    data-testid="studio-subtitles-needs-review-alert"
                  >
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                    <span>
                      {subtitles.events.filter((ev) => ev.needs_review).length} caption line(s) flagged for review
                      due to uncertain transliteration or translation. Select flagged blocks below to verify.
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* Subtitle Event Editor */}
            {clip.status === "COMPLETED" && (
              <SubtitleEventEditor
                selectedEvent={subtitles.selectedEvent}
                clipDurationMs={clip.duration_ms}
                currentTimeMs={subtitles.currentTimeMs}
                canUndo={subtitles.canUndo}
                canRedo={subtitles.canRedo}
                onUndo={subtitles.undo}
                onRedo={subtitles.redo}
                onUpdateText={subtitles.updateEventText}
                onUpdateTiming={subtitles.updateEventTiming}
                onSplitEvent={(eventId, splitMs) => subtitles.splitEvent(eventId, splitMs)}
                onMergeWithNext={handleMergeWithNext}
                onDeleteEvent={subtitles.deleteEvent}
                onCreateEvent={subtitles.createEvent}
                onSave={handleSaveSubtitles}
                hasUnsavedChanges={subtitles.hasUnsavedChanges}
                isSaving={subtitles.isSaving}
                nextEventExists={nextEventExists}
                prevEventEndMs={prevEventEndMs}
                nextEventStartMs={nextEventStartMs}
              />
            )}

            {/* Subtitle Styling & Presets Configuration Panel */}
            <SubtitleStylingPanel
              clipId={clip.id}
              trackId={subtitles.track?.id}
              onStyleUpdated={() => subtitles.refreshStyle()}
            />

            {/* Phase 18.6 / 19: Final Subtitle Burn-In & Rendered MP4 Export Card */}
            {clip.status === "COMPLETED" && (
              <Card data-testid="subtitle-burn-in-card">
                <CardHeader className="pb-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Film className="h-4 w-4 text-primary" />
                      <CardTitle className="text-sm">Subtitle Burn-In Export</CardTitle>
                    </div>
                    {activeExport && <EntityStatusBadge status={activeExport.status} />}
                  </div>
                  <CardDescription>
                    Render final 9:16 MP4 (H.264 / AAC / 1080×1920) with permanent libass captions.
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-3 text-xs">
                  {clipConfig.hasUnsavedChanges ? (
                    <p className="text-amber-400" data-testid="unsaved-clip-burn-warning">
                      Save or discard clip configuration changes before exporting.
                    </p>
                  ) : clipConfig.mediaNeedsRerender ? (
                    <p className="text-amber-400" data-testid="rerender-required-burn-warning">
                      Clip trim or framing was updated. Re-render the 9:16 clip video before burning subtitles.
                    </p>
                  ) : !subtitles.track ? (
                    <p className="text-muted-foreground">
                      Generate or load a subtitle track before burning into MP4.
                    </p>
                  ) : !subtitles.track.is_enabled ? (
                    <p className="text-amber-400">
                      Subtitles are disabled on the active track. Enable subtitles before burning.
                    </p>
                  ) : subtitles.track.compile_status !== "COMPILED" ? (
                    <p className="text-amber-400">
                      Subtitle track status is {subtitles.track.compile_status}. Save or compile subtitles first.
                    </p>
                  ) : hasOutOfRangeSubtitles ? (
                    <p className="text-amber-400" data-testid="out-of-range-subtitles-warning">
                      Some subtitle events exceed the current clip duration ({(clip.duration_ms / 1000).toFixed(1)}s). Re-sync or trim out-of-range subtitles before burning MP4.
                    </p>
                  ) : subtitles.hasUnsavedChanges ? (
                    <p className="text-amber-400" data-testid="unsaved-burn-warning">
                      Save your subtitle edits before burning so the rendered MP4 uses the latest captions.
                    </p>
                  ) : null}

                  {exportError && (
                    <div
                      className="p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-rose-300 flex items-start gap-2"
                      data-testid="burn-in-error-banner"
                    >
                      <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
                      <span className="break-words">{exportError}</span>
                    </div>
                  )}

                  {activeExport && isExportActive && (
                    <div className="space-y-2 p-3 rounded-lg bg-secondary/40 border border-border/60">
                      <div className="flex items-center justify-between text-muted-foreground font-mono">
                        <span>
                          {activeExport.status === "QUEUED" ? "Queued for Render..." : "Burning Subtitles..."}
                        </span>
                        <span>{Math.round(activeExport.progress_percent || 0)}%</span>
                      </div>
                      <Progress value={activeExport.progress_percent || 0} className="h-2" />
                      <div className="flex items-center justify-between text-[11px] text-muted-foreground font-mono">
                        <span>Encoder: {activeExport.encoder}</span>
                        <Button
                          variant="destructive"
                          size="sm"
                          onClick={handleCancelBurnInExport}
                          disabled={isCancellingExport}
                          className="h-7 px-2.5 text-[11px] gap-1"
                          data-testid="cancel-burn-in-btn"
                        >
                          {isCancellingExport ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <StopCircle className="h-3 w-3" />
                          )}
                          <span>Cancel Render</span>
                        </Button>
                      </div>
                    </div>
                  )}

                  {activeExport && activeExport.status === "COMPLETED" && (
                    <div
                      className={`p-3 rounded-lg border space-y-2 ${
                        exportIsStale
                          ? "bg-amber-500/10 border-amber-500/30"
                          : "bg-emerald-500/10 border-emerald-500/30"
                      }`}
                      data-testid="burn-in-completed-panel"
                    >
                      <div
                        className={`flex items-center gap-1.5 font-semibold ${
                          exportIsStale ? "text-amber-300" : "text-emerald-400"
                        }`}
                      >
                        <CheckCircle2 className="h-4 w-4" />
                        <span>
                          {exportIsStale
                            ? "Previous Burned MP4 Available (Outdated)"
                            : "Verified Subtitled MP4 Ready"}
                        </span>
                      </div>
                      <div className="grid grid-cols-2 gap-1.5 font-mono text-[11px] text-muted-foreground">
                        <span>Encoder: <strong className="text-foreground">{activeExport.encoder}</strong></span>
                        <span>Size: <strong className="text-foreground">{formatBytes(activeExport.file_size_bytes)}</strong></span>
                        <span>
                          Render Time:{" "}
                          <strong className="text-foreground">
                            {activeExport.render_time_seconds != null
                              ? `${activeExport.render_time_seconds.toFixed(1)}s`
                              : "--"}
                          </strong>
                        </span>
                        <span>Resolution: <strong className="text-foreground">{activeExport.resolution}</strong></span>
                      </div>
                      <div className="flex flex-wrap gap-2 pt-1">
                        {burnedDownloadUrl && (
                          <Button asChild size="sm" className="flex-1 gap-1.5 text-xs" data-testid="download-burned-mp4-btn">
                            <a href={burnedDownloadUrl} download={activeExport.output_filename}>
                              <Download className="h-3.5 w-3.5" />
                              <span>Download Subtitled MP4</span>
                            </a>
                          </Button>
                        )}
                        {burnedStreamUrl && (
                          <Button
                            type="button"
                            variant={previewBurnedExport ? "secondary" : "outline"}
                            size="sm"
                            onClick={() => setPreviewMode(!previewBurnedExport)}
                            className="gap-1.5 text-xs"
                            data-testid="toggle-burned-preview-btn"
                          >
                            <Eye className="h-3.5 w-3.5" />
                            <span>{previewBurnedExport ? "Live Overlay" : "Preview Burned"}</span>
                          </Button>
                        )}
                      </div>
                    </div>
                  )}

                  {activeExport && activeExport.status === "CANCELLED" && (
                    <p className="text-amber-400 text-[11px] font-mono">
                      Last burn-in render was cancelled.
                    </p>
                  )}

                  <label className="flex items-center gap-2 text-[11px] text-zinc-400 cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={exportForceCpu}
                      disabled={isExportActive || isTriggeringExport}
                      onChange={(e) => setExportForceCpu(e.target.checked)}
                      className="rounded border-zinc-700 bg-zinc-900 accent-violet-500"
                    />
                    <span>Force CPU libx264 encoder for export</span>
                  </label>

                  <Button
                    type="button"
                    size="sm"
                    onClick={handleTriggerBurnInExport}
                    disabled={!canRenderBurnedMp4}
                    className="w-full gap-1.5 text-xs"
                    data-testid="trigger-burn-in-btn"
                  >
                    {isTriggeringExport ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Sparkles className="h-3.5 w-3.5" />
                    )}
                    <span>
                      {isExportActive
                        ? "Render In Progress..."
                        : activeExport?.status === "COMPLETED"
                        ? "Re-Render Subtitled MP4"
                        : "Burn & Render MP4"}
                    </span>
                  </Button>
                </CardContent>
              </Card>
            )}

            {/* Clip Specifications Card */}
            <Card>
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <FileVideo className="h-4 w-4 text-primary" />
                    <CardTitle className="text-sm">Clip Specifications</CardTitle>
                  </div>
                  <EntityStatusBadge status={clip.status} />
                </div>
                <CardDescription>
                  Verified stream characteristics probed by FFprobe.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                <div className="grid grid-cols-2 gap-2 text-muted-foreground font-mono">
                  <div className="p-2 rounded bg-secondary/30 border border-border/50 space-y-1">
                    <span className="text-[10px] uppercase text-zinc-500">Resolution</span>
                    <p className="text-foreground font-semibold">
                      {clip.width && clip.height ? `${clip.width} × ${clip.height}` : "1080 × 1920"}
                    </p>
                  </div>

                  <div className="p-2 rounded bg-secondary/30 border border-border/50 space-y-1">
                    <span className="text-[10px] uppercase text-zinc-500">Aspect Ratio</span>
                    <p className="text-foreground font-semibold">9:16 Vertical</p>
                  </div>

                  <div className="p-2 rounded bg-secondary/30 border border-border/50 space-y-1">
                    <span className="text-[10px] uppercase text-zinc-500">Frame Rate</span>
                    <p className="text-foreground font-semibold">
                      {clip.fps ? `${clip.fps.toFixed(0)} FPS` : "30 FPS"}
                    </p>
                  </div>

                  <div className="p-2 rounded bg-secondary/30 border border-border/50 space-y-1">
                    <span className="text-[10px] uppercase text-zinc-500">Video Codec</span>
                    <p className="text-foreground font-semibold uppercase">
                      {clip.video_codec || "H.264"}
                    </p>
                  </div>

                  <div className="p-2 rounded bg-secondary/30 border border-border/50 space-y-1">
                    <span className="text-[10px] uppercase text-zinc-500">Audio Codec</span>
                    <p className="text-foreground font-semibold uppercase">
                      {clip.audio_codec || "None"}
                    </p>
                  </div>

                  <div className="p-2 rounded bg-secondary/30 border border-border/50 space-y-1">
                    <span className="text-[10px] uppercase text-zinc-500">File Size</span>
                    <p className="text-foreground font-semibold">
                      {formatBytes(clip.file_size_bytes)}
                    </p>
                  </div>
                </div>

                <div className="pt-2 border-t border-border/50 space-y-1.5 font-mono text-[11px]">
                  <div className="flex justify-between text-muted-foreground">
                    <span>Duration:</span>
                    <span className="text-foreground font-semibold">
                      {(clip.duration_ms / 1000).toFixed(1)}s ({clip.duration_ms} ms)
                    </span>
                  </div>

                  <div className="flex justify-between text-muted-foreground">
                    <span>Conversion Mode:</span>
                    <Badge variant="outline" className="text-[10px]">
                      {clip.conversion_mode || clip.aspect_ratio_mode}
                    </Badge>
                  </div>

                  {clip.encoding_backend && (
                    <div className="flex justify-between text-muted-foreground">
                      <span>Encoder Backend:</span>
                      <Badge variant="secondary" className="text-[10px] font-mono">
                        {clip.encoding_backend}
                      </Badge>
                    </div>
                  )}

                  {clip.output_filename && (
                    <div className="flex justify-between text-muted-foreground truncate">
                      <span>Output File:</span>
                      <span className="text-foreground truncate max-w-[160px]" title={clip.output_filename}>
                        {clip.output_filename}
                      </span>
                    </div>
                  )}
                </div>

                {clip.status === "COMPLETED" && (
                  <div className="pt-2">
                    <Button asChild size="sm" variant="secondary" className="w-full gap-2 text-xs">
                      <a href={downloadUrl} download={clip.output_filename || `${clip.title}.mp4`}>
                        <Download className="h-3.5 w-3.5" />
                        <span>Download Raw 9:16 MP4</span>
                      </a>
                    </Button>
                  </div>
                )}
              </CardContent>
            </Card>
          </div>
        </div>
      )}
    </PageContainer>
  );
};
