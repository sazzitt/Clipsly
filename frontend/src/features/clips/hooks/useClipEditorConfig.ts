import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ClipslyApiError } from "../../../services/api";
import { Clip, ClipGenerationResponse, ConversionMode } from "../../../types/api";

export const MAX_CLIP_CONFIG_HISTORY = 30;
export const MIN_CLIP_DURATION_MS = 5000;

export interface ClipConfigDraft {
  title: string;
  startMs: number;
  endMs: number;
  conversionMode: ConversionMode;
}

interface ClipHistoryState {
  stack: ClipConfigDraft[];
  index: number;
}

function normalizeMode(mode?: string | null): ConversionMode {
  const upper = (mode || "BLUR_PAD").trim().toUpperCase();
  if (upper === "CROP_CENTER" || upper === "CENTER_CROP" || upper === "CROP") {
    return "CROP_CENTER";
  }
  if (
    upper === "FIT_LETTERBOX" ||
    upper === "FIT_WITH_BACKGROUND" ||
    upper === "FIT" ||
    upper === "LETTERBOX"
  ) {
    return "FIT_LETTERBOX";
  }
  return "BLUR_PAD";
}

function draftFromClip(clip: Clip): ClipConfigDraft {
  return {
    title: clip.title || "Untitled Clip",
    startMs: clip.start_ms,
    endMs: clip.end_ms,
    conversionMode: normalizeMode(clip.conversion_mode || clip.aspect_ratio_mode),
  };
}

function serializeDraft(draft: ClipConfigDraft): string {
  return JSON.stringify({
    title: draft.title.trim(),
    startMs: draft.startMs,
    endMs: draft.endMs,
    conversionMode: draft.conversionMode,
  });
}

function draftsEqual(a: ClipConfigDraft, b: ClipConfigDraft): boolean {
  return (
    a.title === b.title &&
    a.startMs === b.startMs &&
    a.endMs === b.endMs &&
    a.conversionMode === b.conversionMode
  );
}

export function validateClipDraft(
  draft: ClipConfigDraft,
  sourceDurationMs?: number | null
): string | null {
  if (!draft.title.trim()) {
    return "Clip title cannot be blank.";
  }
  if (!Number.isFinite(draft.startMs) || !Number.isFinite(draft.endMs)) {
    return "Start and end timestamps must be valid numbers.";
  }
  if (draft.startMs < 0) {
    return "Start timestamp cannot be negative.";
  }
  if (draft.endMs <= draft.startMs) {
    return "End timestamp must be strictly greater than start timestamp.";
  }
  if (draft.endMs - draft.startMs < MIN_CLIP_DURATION_MS) {
    return `Clip duration must be at least ${(MIN_CLIP_DURATION_MS / 1000).toFixed(1)} seconds (${MIN_CLIP_DURATION_MS} ms).`;
  }
  if (sourceDurationMs && sourceDurationMs > 0 && draft.endMs > sourceDurationMs) {
    return `End timestamp exceeds source video duration (${(sourceDurationMs / 1000).toFixed(2)}s).`;
  }
  return null;
}

export interface UseClipEditorConfigProps {
  clip: Clip | null;
  onClipUpdated: (updated: Clip) => void;
  onRenderQueued?: (response: ClipGenerationResponse) => void;
}

export function useClipEditorConfig({
  clip,
  onClipUpdated,
  onRenderQueued,
}: UseClipEditorConfigProps) {
  const initialDraft: ClipConfigDraft = clip
    ? draftFromClip(clip)
    : { title: "", startMs: 0, endMs: 5000, conversionMode: "BLUR_PAD" };

  const [syncedClipId, setSyncedClipId] = useState<string | null>(() => clip?.id ?? null);
  const [draft, setDraft] = useState<ClipConfigDraft>(initialDraft);
  const [savedKey, setSavedKey] = useState<string>(() =>
    clip ? serializeDraft(draftFromClip(clip)) : ""
  );
  const [history, setHistory] = useState<ClipHistoryState>({
    stack: [initialDraft],
    index: 0,
  });
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isRendering, setIsRendering] = useState<boolean>(false);
  const [apiError, setApiError] = useState<string | null>(null);

  const prevClipIdRef = useRef<string | null>(clip?.id ?? null);
  const draftRef = useRef<ClipConfigDraft>(draft);
  const savedKeyRef = useRef<string>(savedKey);

  // Immediately synchronize state on first clip load or clipId switch before any child mounts
  let effectiveDraft = draft;
  let effectiveSavedKey = savedKey;
  let effectiveHistory = history;
  if (clip && syncedClipId !== clip.id) {
    const serverDraft = draftFromClip(clip);
    const serverKey = serializeDraft(serverDraft);
    effectiveDraft = serverDraft;
    effectiveSavedKey = serverKey;
    effectiveHistory = { stack: [serverDraft], index: 0 };
    prevClipIdRef.current = clip.id;
    setSyncedClipId(clip.id);
    setDraft(serverDraft);
    setSavedKey(serverKey);
    setHistory(effectiveHistory);
    setApiError(null);
  }
  draftRef.current = effectiveDraft;
  savedKeyRef.current = effectiveSavedKey;

  const hasUnsavedChanges = useMemo(() => {
    if (!clip) return false;
    return serializeDraft(effectiveDraft) !== effectiveSavedKey;
  }, [clip, effectiveDraft, effectiveSavedKey]);

  // Synchronize draft from backend clip refresh when user has no unsaved edits
  useEffect(() => {
    if (!clip) return;
    const serverDraft = draftFromClip(clip);
    const serverKey = serializeDraft(serverDraft);
    const isNewClip = prevClipIdRef.current !== clip.id;
    prevClipIdRef.current = clip.id;

    if (isNewClip || serializeDraft(draftRef.current) === savedKeyRef.current) {
      draftRef.current = serverDraft;
      savedKeyRef.current = serverKey;
      setDraft(serverDraft);
      setSavedKey(serverKey);
      setHistory({ stack: [serverDraft], index: 0 });
      setApiError(null);
    } else {
      savedKeyRef.current = serverKey;
      setSavedKey(serverKey);
    }
  }, [clip]);

  const pushSnapshot = useCallback((nextDraft: ClipConfigDraft) => {
    setHistory((prev) => {
      const sliced = prev.stack.slice(0, prev.index + 1);
      const top = sliced[sliced.length - 1];
      if (top && draftsEqual(top, nextDraft)) {
        return prev;
      }
      const nextStack = [...sliced, nextDraft];
      if (nextStack.length > MAX_CLIP_CONFIG_HISTORY) {
        nextStack.shift();
      }
      return { stack: nextStack, index: nextStack.length - 1 };
    });
  }, []);

  const updateTitle = useCallback(
    (title: string, commitHistory = true) => {
      const next = { ...draftRef.current, title };
      draftRef.current = next;
      setDraft(next);
      setApiError(null);
      if (commitHistory) pushSnapshot(next);
    },
    [pushSnapshot]
  );

  const updateBounds = useCallback(
    (startMs: number, endMs: number, commitHistory = true) => {
      const safeStart = Math.round(startMs);
      const safeEnd = Math.round(endMs);
      const next = { ...draftRef.current, startMs: safeStart, endMs: safeEnd };
      draftRef.current = next;
      setDraft(next);
      setApiError(null);
      if (commitHistory) pushSnapshot(next);
    },
    [pushSnapshot]
  );

  const commitHistorySnapshot = useCallback(() => {
    pushSnapshot(draftRef.current);
  }, [pushSnapshot]);

  const updateFramingMode = useCallback(
    (mode: ConversionMode) => {
      const next = { ...draftRef.current, conversionMode: normalizeMode(mode) };
      draftRef.current = next;
      setDraft(next);
      setApiError(null);
      pushSnapshot(next);
    },
    [pushSnapshot]
  );

  const undo = useCallback(() => {
    setHistory((prev) => {
      if (prev.index <= 0) return prev;
      const targetIndex = prev.index - 1;
      const targetDraft = prev.stack[targetIndex];
      draftRef.current = targetDraft;
      setDraft(targetDraft);
      setApiError(null);
      return { ...prev, index: targetIndex };
    });
  }, []);

  const redo = useCallback(() => {
    setHistory((prev) => {
      if (prev.index >= prev.stack.length - 1) return prev;
      const targetIndex = prev.index + 1;
      const targetDraft = prev.stack[targetIndex];
      draftRef.current = targetDraft;
      setDraft(targetDraft);
      setApiError(null);
      return { ...prev, index: targetIndex };
    });
  }, []);

  const discardChanges = useCallback(() => {
    if (!clip) return;
    const resetDraft = draftFromClip(clip);
    const resetKey = serializeDraft(resetDraft);
    draftRef.current = resetDraft;
    savedKeyRef.current = resetKey;
    setDraft(resetDraft);
    setSavedKey(resetKey);
    setHistory({ stack: [resetDraft], index: 0 });
    setApiError(null);
  }, [clip]);

  const sourceDurationMs = clip?.video_duration_ms ?? null;
  const draftDurationMs = Math.max(0, effectiveDraft.endMs - effectiveDraft.startMs);

  const validationError = useMemo(
    () => validateClipDraft(effectiveDraft, sourceDurationMs),
    [effectiveDraft, sourceDurationMs]
  );

  const hasMediaAffectingUnsavedChanges = useMemo(() => {
    if (!clip) return false;
    const savedMode = normalizeMode(clip.conversion_mode || clip.aspect_ratio_mode);
    return (
      effectiveDraft.startMs !== clip.start_ms ||
      effectiveDraft.endMs !== clip.end_ms ||
      effectiveDraft.conversionMode !== savedMode
    );
  }, [clip, effectiveDraft]);

  const mediaNeedsRerender = Boolean(
    clip &&
      (clip.status !== "COMPLETED" ||
        clip.media_needs_rerender ||
        hasMediaAffectingUnsavedChanges)
  );

  const saveConfig = useCallback(async (): Promise<Clip | null> => {
    if (!clip) return null;
    const err = validateClipDraft(draftRef.current, clip.video_duration_ms);
    if (err) {
      setApiError(err);
      return null;
    }

    setIsSaving(true);
    setApiError(null);
    try {
      const updated = await api.clips.update(clip.id, {
        title: draftRef.current.title.trim(),
        start_ms: draftRef.current.startMs,
        end_ms: draftRef.current.endMs,
        conversion_mode: draftRef.current.conversionMode,
        aspect_ratio_mode: draftRef.current.conversionMode,
      });
      const updatedDraft = draftFromClip(updated);
      const nextKey = serializeDraft(updatedDraft);
      draftRef.current = updatedDraft;
      savedKeyRef.current = nextKey;
      setDraft(updatedDraft);
      setSavedKey(nextKey);
      setHistory({ stack: [updatedDraft], index: 0 });
      onClipUpdated(updated);
      return updated;
    } catch (error: unknown) {
      const msg =
        error instanceof ClipslyApiError
          ? error.detail
          : error instanceof Error
          ? error.message
          : "Failed to save clip configuration.";
      setApiError(msg);
      return null;
    } finally {
      setIsSaving(false);
    }
  }, [clip, onClipUpdated]);

  const renderClip = useCallback(
    async (forceCpu = false): Promise<Clip | null> => {
      if (!clip) return null;
      const err = validateClipDraft(draftRef.current, clip.video_duration_ms);
      if (err) {
        setApiError(err);
        return null;
      }

      setIsRendering(true);
      setApiError(null);
      try {
        const res = await api.clips.render(clip.id, {
          title: draftRef.current.title.trim(),
          start_ms: draftRef.current.startMs,
          end_ms: draftRef.current.endMs,
          conversion_mode: draftRef.current.conversionMode,
          aspect_ratio_mode: draftRef.current.conversionMode,
          force_cpu: forceCpu,
        });
        const updatedDraft = draftFromClip(res.clip);
        const nextKey = serializeDraft(updatedDraft);
        draftRef.current = updatedDraft;
        savedKeyRef.current = nextKey;
        setDraft(updatedDraft);
        setSavedKey(nextKey);
        setHistory({ stack: [updatedDraft], index: 0 });
        onClipUpdated(res.clip);
        onRenderQueued?.(res);
        return res.clip;
      } catch (error: unknown) {
        const msg =
          error instanceof ClipslyApiError
            ? error.detail
            : error instanceof Error
            ? error.message
            : "Failed to queue clip rendering.";
        setApiError(msg);
        return null;
      } finally {
        setIsRendering(false);
      }
    },
    [clip, onClipUpdated, onRenderQueued]
  );

  return {
    draft: effectiveDraft,
    draftDurationMs,
    sourceDurationMs,
    hasUnsavedChanges,
    hasMediaAffectingUnsavedChanges,
    mediaNeedsRerender,
    validationError,
    apiError,
    isSaving,
    isRendering,
    canUndo: effectiveHistory.index > 0,
    canRedo: effectiveHistory.index < effectiveHistory.stack.length - 1,
    updateTitle,
    updateBounds,
    commitHistorySnapshot,
    updateFramingMode,
    undo,
    redo,
    discardChanges,
    saveConfig,
    renderClip,
  };
}
