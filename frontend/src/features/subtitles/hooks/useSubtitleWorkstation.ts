import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  SubtitleEvent,
  SubtitleStyleConfig,
  SubtitleTrack,
  SubtitleWord,
} from "../../../types/api";
import { api, ClipslyApiError } from "../../../services/api";

export const MAX_SUBTITLE_HISTORY = 30;
export const MIN_SUBTITLE_EVENT_DURATION_MS = 50;

export interface UseSubtitleWorkstationProps {
  clipId: string;
  clipDurationMs: number;
}

interface HistoryState {
  stack: SubtitleEvent[][];
  index: number;
}

function cloneEvents(events: SubtitleEvent[]): SubtitleEvent[] {
  return events.map((ev) => ({
    ...ev,
    words: (ev.words || []).map((w) => ({ ...w })),
  }));
}

function generateLocalUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

function serializeForDirtyCheck(events: SubtitleEvent[]): string {
  return JSON.stringify(
    events.map((e) => ({
      id: e.id,
      sequence_index: e.sequence_index,
      start_ms: e.start_ms,
      end_ms: e.end_ms,
      text: e.text,
      style_name: e.style_name,
    }))
  );
}

/**
 * Length-weighted proportional word timing interpolator matching backend timing_engine.py.
 */
export function interpolateWordsForText(
  text: string,
  startMs: number,
  endMs: number
): SubtitleWord[] {
  const clean = text.trim();
  if (!clean || endMs <= startMs) return [];

  let tokens = clean.split(/\s+/);
  const durationMs = endMs - startMs;
  if (durationMs < tokens.length) {
    const grouped: string[] = [];
    const perGroup = Math.ceil(tokens.length / durationMs);
    for (let i = 0; i < tokens.length; i += perGroup) {
      grouped.push(tokens.slice(i, i + perGroup).join(" "));
    }
    tokens = grouped.slice(0, durationMs);
  }

  const k = tokens.length;
  const charLengths = tokens.map((t) => Math.max(1, t.length));
  const totalChars = charLengths.reduce((acc, l) => acc + l, 0);

  const baseDurations = charLengths.map((len) =>
    Math.max(1, Math.floor((durationMs * len) / totalChars))
  );
  const allocated = baseDurations.reduce((acc, d) => acc + d, 0);

  if (allocated > durationMs) {
    let excess = allocated - durationMs;
    const indices = [...Array(k).keys()].sort(
      (a, b) => baseDurations[b] - baseDurations[a]
    );
    for (const idx of indices) {
      if (excess <= 0) break;
      const canReduce = baseDurations[idx] - 1;
      if (canReduce > 0) {
        const take = Math.min(excess, canReduce);
        baseDurations[idx] -= take;
        excess -= take;
      }
    }
  } else if (allocated < durationMs) {
    let rem = durationMs - allocated;
    const indices = [...Array(k).keys()].sort(
      (a, b) => charLengths[b] - charLengths[a]
    );
    let i = 0;
    while (rem > 0) {
      baseDurations[indices[i % k]] += 1;
      rem -= 1;
      i += 1;
    }
  }

  let cursor = startMs;
  return tokens.map((tok, idx) => {
    const wStart = cursor;
    const wEnd = idx === k - 1 ? endMs : wStart + baseDurations[idx];
    cursor = wEnd;
    return {
      text: tok,
      start_ms: wStart,
      end_ms: Math.max(wStart + 1, wEnd),
    };
  });
}

function reindexChronologically(events: SubtitleEvent[]): SubtitleEvent[] {
  const sorted = [...events].sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms);
  return sorted.map((ev, idx) => ({
    ...ev,
    sequence_index: idx,
  }));
}

export function useSubtitleWorkstation({
  clipId,
  clipDurationMs,
}: UseSubtitleWorkstationProps) {
  const [track, setTrack] = useState<SubtitleTrack | null>(null);
  const [events, setEvents] = useState<SubtitleEvent[]>([]);
  const [styleConfig, setStyleConfig] = useState<SubtitleStyleConfig | null>(null);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [currentTimeMs, setCurrentTimeMsState] = useState<number>(0);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [historyState, setHistoryState] = useState<HistoryState>({
    stack: [[]],
    index: 0,
  });
  const [lastSavedKey, setLastSavedKey] = useState<string>("[]");

  // Ref pointing to latest events for synchronous drag commit checks
  const eventsRef = useRef<SubtitleEvent[]>([]);
  eventsRef.current = events;
  const loadedClipIdRef = useRef<string>(clipId);

  const setCurrentTimeMs = useCallback((nextMs: number) => {
    const rounded = Math.max(0, Math.round(nextMs));
    setCurrentTimeMsState((prev) => (prev === rounded ? prev : rounded));
  }, []);

  const pushSnapshot = useCallback((nextEvents: SubtitleEvent[]) => {
    const cloned = cloneEvents(nextEvents);
    setHistoryState((prev) => {
      const currentSnapshot = prev.stack[prev.index];
      if (
        currentSnapshot &&
        JSON.stringify(currentSnapshot) === JSON.stringify(cloned)
      ) {
        return prev;
      }
      const nextStack = prev.stack.slice(0, prev.index + 1);
      nextStack.push(cloned);
      if (nextStack.length > MAX_SUBTITLE_HISTORY) {
        nextStack.shift();
      }
      return {
        stack: nextStack,
        index: nextStack.length - 1,
      };
    });
  }, []);

  const canUndo = historyState.index > 0;
  const canRedo = historyState.index < historyState.stack.length - 1;

  const hasUnsavedChanges = useMemo(
    () => serializeForDirtyCheck(events) !== lastSavedKey,
    [events, lastSavedKey]
  );

  // Active playing event (at currentTimeMs)
  const activeEvent = useMemo(
    () =>
      events.find(
        (ev) => currentTimeMs >= ev.start_ms && currentTimeMs <= ev.end_ms
      ) || null,
    [events, currentTimeMs]
  );

  // Selected event object
  const selectedEvent = useMemo(
    () => events.find((ev) => ev.id === selectedEventId) || null,
    [events, selectedEventId]
  );

  // Fetch track and style configuration
  const loadData = useCallback(async () => {
    if (!clipId) return;
    if (loadedClipIdRef.current !== clipId) {
      loadedClipIdRef.current = clipId;
      setTrack(null);
      setEvents([]);
      setStyleConfig(null);
      setSelectedEventId(null);
      setCurrentTimeMsState(0);
      setHistoryState({ stack: [[]], index: 0 });
      setLastSavedKey("[]");
    }
    setIsLoading(true);
    setError(null);

    try {
      // 1. Load active subtitle track (do not auto-generate on 404; Studio displays Generate Subtitles action)
      let loadedTrack: SubtitleTrack | null = null;
      try {
        loadedTrack = await api.subtitles.getTrack(clipId);
      } catch (err) {
        if (err instanceof ClipslyApiError && err.statusCode === 404) {
          loadedTrack = null;
        } else {
          throw err;
        }
      }

      if (loadedTrack) {
        setTrack(loadedTrack);
        const sorted = reindexChronologically(cloneEvents(loadedTrack.events || []));
        setEvents(sorted);
        setHistoryState({ stack: [cloneEvents(sorted)], index: 0 });
        setLastSavedKey(serializeForDirtyCheck(sorted));
        setSelectedEventId((prev) => (prev && sorted.some((e) => e.id === prev) ? prev : null));
      } else {
        setTrack(null);
        setEvents([]);
        setStyleConfig(null);
        setSelectedEventId(null);
        setHistoryState({ stack: [[]], index: 0 });
        setLastSavedKey("[]");
      }

      // 2. Load resolved style configuration independently once track exists (or when mocked)
      try {
        const style = await api.subtitles.getClipStyle(clipId);
        setStyleConfig(style);
      } catch {
        setStyleConfig(null);
      }
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to load subtitle workstation data.";
      setError(msg);
    } finally {
      setIsLoading(false);
    }
  }, [clipId]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  // Update text locally (draft + undo snapshot)
  const updateEventText = useCallback(
    (eventId: string, newText: string) => {
      const next = eventsRef.current.map((e) => {
        if (e.id !== eventId) return e;
        return {
          ...e,
          text: newText,
          words: interpolateWordsForText(newText, e.start_ms, e.end_ms),
          is_modified: true,
        };
      });
      setEvents(next);
      pushSnapshot(next);
    },
    [pushSnapshot]
  );

  // Update timing locally (with optional commitHistory=false during live drag)
  const updateEventTiming = useCallback(
    (
      eventId: string,
      startMs: number,
      endMs: number,
      commitHistory = true
    ) => {
      const current = eventsRef.current;
      const target = current.find((e) => e.id === eventId);
      if (!target) return;

      const maxBound = clipDurationMs > 0 ? clipDurationMs : 9999999;
      const clampedStart = Math.max(0, Math.round(startMs));
      const clampedEnd = Math.min(
        maxBound,
        Math.max(clampedStart + MIN_SUBTITLE_EVENT_DURATION_MS, Math.round(endMs))
      );

      // Compute neighbor non-overlap clamp based on sorted neighbors
      const others = current
        .filter((e) => e.id !== eventId)
        .sort((a, b) => a.start_ms - b.start_ms);

      const prevNeighbor = [...others]
        .reverse()
        .find((o) => o.end_ms <= target.start_ms);
      const nextNeighbor = others.find((o) => o.start_ms >= target.end_ms);

      const minAllowed = prevNeighbor ? prevNeighbor.end_ms : 0;
      const maxAllowed = nextNeighbor ? nextNeighbor.start_ms : maxBound;

      let finalStart = Math.max(minAllowed, clampedStart);
      let finalEnd = Math.min(maxAllowed, clampedEnd);
      if (finalEnd - finalStart < MIN_SUBTITLE_EVENT_DURATION_MS) {
        if (finalStart + MIN_SUBTITLE_EVENT_DURATION_MS <= maxAllowed) {
          finalEnd = finalStart + MIN_SUBTITLE_EVENT_DURATION_MS;
        } else {
          finalStart = Math.max(minAllowed, finalEnd - MIN_SUBTITLE_EVENT_DURATION_MS);
        }
      }

      if (finalStart === target.start_ms && finalEnd === target.end_ms) {
        return;
      }

      const oldDuration = target.end_ms - target.start_ms;
      const newDuration = finalEnd - finalStart;
      const deltaMs = finalStart - target.start_ms;

      let nextWords: SubtitleWord[];
      if (oldDuration === newDuration && target.words && target.words.length > 0) {
        // Pure shift preserves exact relative word timings
        nextWords = target.words.map((w) => ({
          ...w,
          start_ms: w.start_ms + deltaMs,
          end_ms: w.end_ms + deltaMs,
        }));
      } else {
        nextWords = interpolateWordsForText(target.text, finalStart, finalEnd);
      }

      const next = reindexChronologically(
        current.map((e) =>
          e.id === eventId
            ? {
                ...e,
                start_ms: finalStart,
                end_ms: finalEnd,
                words: nextWords,
                is_modified: true,
              }
            : e
        )
      );
      setEvents(next);
      if (commitHistory) {
        pushSnapshot(next);
      }
    },
    [clipDurationMs, pushSnapshot]
  );

  // Commit current events snapshot to history (called on mouseup after drag/resize)
  const commitHistorySnapshot = useCallback(() => {
    pushSnapshot(eventsRef.current);
  }, [pushSnapshot]);

  // Undo
  const undo = useCallback(() => {
    setHistoryState((prev) => {
      if (prev.index <= 0) return prev;
      const newIndex = prev.index - 1;
      const snapshot = cloneEvents(prev.stack[newIndex]);
      setEvents(snapshot);
      if (selectedEventId && !snapshot.some((e) => e.id === selectedEventId)) {
        setSelectedEventId(snapshot[0]?.id || null);
      }
      return { ...prev, index: newIndex };
    });
  }, [selectedEventId]);

  // Redo
  const redo = useCallback(() => {
    setHistoryState((prev) => {
      if (prev.index >= prev.stack.length - 1) return prev;
      const newIndex = prev.index + 1;
      const snapshot = cloneEvents(prev.stack[newIndex]);
      setEvents(snapshot);
      if (selectedEventId && !snapshot.some((e) => e.id === selectedEventId)) {
        setSelectedEventId(snapshot[0]?.id || null);
      }
      return { ...prev, index: newIndex };
    });
  }, [selectedEventId]);

  // Create event locally (draft + undo snapshot)
  const createEvent = useCallback(
    (startMs: number, endMs: number, text: string) => {
      const current = eventsRef.current;
      const maxBound = clipDurationMs > 0 ? clipDurationMs : 9999999;

      // Find nearest free gap starting at or after startMs if overlapping
      const sorted = [...current].sort((a, b) => a.start_ms - b.start_ms);
      let s = Math.max(0, Math.round(startMs));
      let e = Math.min(maxBound, Math.max(s + MIN_SUBTITLE_EVENT_DURATION_MS, Math.round(endMs)));

      // Clamp to avoid overlap with surrounding events
      for (const existing of sorted) {
        if (s >= existing.start_ms && s < existing.end_ms) {
          s = existing.end_ms;
        }
      }
      const nextBlocking = sorted.find((ex) => ex.start_ms >= s);
      if (nextBlocking && e > nextBlocking.start_ms) {
        e = nextBlocking.start_ms;
      }

      if (e - s < MIN_SUBTITLE_EVENT_DURATION_MS || e > maxBound) {
        setError("Not enough empty space on the timeline at this timestamp to insert a subtitle.");
        return;
      }

      setError(null);
      const cleanText = text.trim() || "New Subtitle";
      const newId = generateLocalUuid();
      const newEv: SubtitleEvent = {
        id: newId,
        sequence_index: sorted.length,
        start_ms: s,
        end_ms: e,
        text: cleanText,
        words: interpolateWordsForText(cleanText, s, e),
        style_name: "Default",
        is_modified: true,
      };

      const next = reindexChronologically([...current, newEv]);
      setEvents(next);
      setSelectedEventId(newId);
      pushSnapshot(next);
    },
    [clipDurationMs, pushSnapshot]
  );

  // Delete event locally (draft + undo snapshot)
  const deleteEvent = useCallback(
    (eventId: string) => {
      const current = eventsRef.current;
      if (!current.some((e) => e.id === eventId)) return;
      const next = reindexChronologically(current.filter((e) => e.id !== eventId));
      setEvents(next);
      if (selectedEventId === eventId) {
        setSelectedEventId(null);
      }
      pushSnapshot(next);
    },
    [selectedEventId, pushSnapshot]
  );

  // Split event locally (draft + undo snapshot)
  const splitEvent = useCallback(
    (eventId: string, splitMs: number, firstPart?: string, secondPart?: string) => {
      const current = eventsRef.current;
      const target = current.find((e) => e.id === eventId);
      if (!target) return;

      const minSplit = target.start_ms + MIN_SUBTITLE_EVENT_DURATION_MS;
      const maxSplit = target.end_ms - MIN_SUBTITLE_EVENT_DURATION_MS;
      if (minSplit > maxSplit) {
        setError("Subtitle event is too short to split (minimum 100ms total required).");
        return;
      }
      const clampedSplit = Math.min(maxSplit, Math.max(minSplit, Math.round(splitMs)));

      let t1: string;
      let t2: string;
      if (firstPart !== undefined && secondPart !== undefined) {
        t1 = firstPart.trim();
        t2 = secondPart.trim();
        if (!t1 || !t2) return;
      } else {
        const words = target.text.trim().split(/\s+/);
        if (words.length <= 1) {
          t1 = target.text;
          t2 = target.text;
        } else {
          const ratio =
            (clampedSplit - target.start_ms) / (target.end_ms - target.start_ms);
          const splitIdx = Math.max(1, minSplitIdx(words.length, Math.round(ratio * words.length)));
          t1 = words.slice(0, splitIdx).join(" ");
          t2 = words.slice(splitIdx).join(" ");
        }
      }

      // Preserve original word timestamps if cleanly divisible around splitMs
      let w1: SubtitleWord[] | null = null;
      let w2: SubtitleWord[] | null = null;
      if (target.words && target.words.length >= 2) {
        const left: SubtitleWord[] = [];
        const right: SubtitleWord[] = [];
        for (const w of target.words) {
          const mid = (w.start_ms + w.end_ms) / 2;
          if (mid <= clampedSplit) {
            left.push({
              ...w,
              start_ms: Math.max(target.start_ms, w.start_ms),
              end_ms: Math.min(clampedSplit, Math.max(w.start_ms + 1, w.end_ms)),
            });
          } else {
            right.push({
              ...w,
              start_ms: Math.max(clampedSplit, Math.min(w.start_ms, target.end_ms - 1)),
              end_ms: Math.min(target.end_ms, Math.max(clampedSplit + 1, w.end_ms)),
            });
          }
        }
        if (
          left.length > 0 &&
          right.length > 0 &&
          left.map((w) => w.text).join(" ") === t1 &&
          right.map((w) => w.text).join(" ") === t2
        ) {
          w1 = left;
          w2 = right;
        }
      }

      const part1: SubtitleEvent = {
        ...target,
        end_ms: clampedSplit,
        text: t1,
        words: w1 || interpolateWordsForText(t1, target.start_ms, clampedSplit),
        is_modified: true,
      };
      const part2Id = generateLocalUuid();
      const part2: SubtitleEvent = {
        id: part2Id,
        sequence_index: target.sequence_index + 1,
        start_ms: clampedSplit,
        end_ms: target.end_ms,
        text: t2,
        words: w2 || interpolateWordsForText(t2, clampedSplit, target.end_ms),
        style_name: target.style_name,
        is_modified: true,
      };

      const next = reindexChronologically([
        ...current.filter((e) => e.id !== eventId),
        part1,
        part2,
      ]);
      setEvents(next);
      setError(null);
      pushSnapshot(next);
    },
    [pushSnapshot]
  );

  // Merge adjacent events locally (draft + undo snapshot)
  const mergeEvents = useCallback(
    (eventIds: string[]) => {
      if (eventIds.length < 2) return;
      const current = reindexChronologically(eventsRef.current);
      const idSet = new Set(eventIds);
      if (idSet.size !== eventIds.length) {
        setError("Duplicate event IDs cannot be merged.");
        return;
      }

      const selected = current.filter((e) => idSet.has(e.id));
      if (selected.length !== eventIds.length) return;

      const firstIdx = current.findIndex((e) => e.id === selected[0].id);
      for (let i = 0; i < selected.length; i++) {
        if (current[firstIdx + i]?.id !== selected[i].id) {
          setError("Only consecutive adjacent subtitle events can be merged.");
          return;
        }
      }

      const mergedStart = selected[0].start_ms;
      const mergedEnd = selected[selected.length - 1].end_ms;
      const mergedText = selected.map((e) => e.text.trim()).join(" ");
      const mergedWords: SubtitleWord[] = [];
      for (const ev of selected) {
        if (ev.words && ev.words.length > 0) {
          mergedWords.push(...ev.words.map((w) => ({ ...w })));
        } else {
          mergedWords.push(...interpolateWordsForText(ev.text, ev.start_ms, ev.end_ms));
        }
      }

      const mergedEvent: SubtitleEvent = {
        ...selected[0],
        start_ms: mergedStart,
        end_ms: mergedEnd,
        text: mergedText,
        words: mergedWords,
        is_modified: true,
      };

      const removeIds = new Set(selected.slice(1).map((e) => e.id));
      const next = reindexChronologically(
        current
          .filter((e) => !removeIds.has(e.id))
          .map((e) => (e.id === mergedEvent.id ? mergedEvent : e))
      );
      setEvents(next);
      setSelectedEventId(mergedEvent.id);
      setError(null);
      pushSnapshot(next);
    },
    [pushSnapshot]
  );

  // Save entire reconciled track to backend atomically
  const saveAll = useCallback(async (): Promise<boolean> => {
    if (!clipId) return false;
    setIsSaving(true);
    setError(null);
    try {
      const items = eventsRef.current.map((e) => ({
        id: e.id,
        start_ms: e.start_ms,
        end_ms: e.end_ms,
        text: e.text,
        style_name: e.style_name,
        words: e.words,
      }));
      const trk = await api.subtitles.batchUpdateEvents(clipId, {
        events: items,
        replace_all: true,
      });
      setTrack(trk);
      const sorted = reindexChronologically(cloneEvents(trk.events || []));
      setEvents(sorted);
      setLastSavedKey(serializeForDirtyCheck(sorted));
      return true;
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to save subtitle edits.";
      setError(msg);
      return false;
    } finally {
      setIsSaving(false);
    }
  }, [clipId]);

  // Refresh style configuration when changed in styling panel
  const refreshStyle = useCallback(async () => {
    if (!clipId) return;
    try {
      const cfg = await api.subtitles.getClipStyle(clipId);
      setStyleConfig(cfg);
    } catch {
      // Ignore background style refresh failure
    }
  }, [clipId]);

  return useMemo(
    () => ({
      track,
      events,
      styleConfig,
      selectedEventId,
      selectedEvent,
      activeEvent,
      currentTimeMs,
      isLoading,
      isSaving,
      error,
      hasUnsavedChanges,
      canUndo,
      canRedo,
      historyLength: historyState.stack.length,
      historyIndex: historyState.index,
      setCurrentTimeMs,
      setSelectedEventId,
      updateEventText,
      updateEventTiming,
      commitHistorySnapshot,
      undo,
      redo,
      createEvent,
      deleteEvent,
      splitEvent,
      mergeEvents,
      saveAll,
      refreshStyle,
      reloadTrack: loadData,
    }),
    [
      track,
      events,
      styleConfig,
      selectedEventId,
      selectedEvent,
      activeEvent,
      currentTimeMs,
      isLoading,
      isSaving,
      error,
      hasUnsavedChanges,
      canUndo,
      canRedo,
      historyState.stack.length,
      historyState.index,
      setCurrentTimeMs,
      updateEventText,
      updateEventTiming,
      commitHistorySnapshot,
      undo,
      redo,
      createEvent,
      deleteEvent,
      splitEvent,
      mergeEvents,
      saveAll,
      refreshStyle,
      loadData,
    ]
  );
}

function minSplitIdx(wordCount: number, proposed: number): number {
  return Math.min(wordCount - 1, Math.max(1, proposed));
}
