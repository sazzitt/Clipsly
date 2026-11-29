import { useCallback, useEffect, useRef, useState } from "react";
import {
  SubtitleEvent,
  SubtitleStyleConfig,
  SubtitleTrack,
} from "../../../types/api";
import { api, ClipslyApiError } from "../../../services/api";

const MAX_HISTORY = 30;

export interface UseSubtitleWorkstationProps {
  clipId: string;
  clipDurationMs: number;
}

export function useSubtitleWorkstation({
  clipId,
  clipDurationMs,
}: UseSubtitleWorkstationProps) {
  const [track, setTrack] = useState<SubtitleTrack | null>(null);
  const [events, setEvents] = useState<SubtitleEvent[]>([]);
  const [styleConfig, setStyleConfig] = useState<SubtitleStyleConfig | null>(null);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [currentTimeMs, setCurrentTimeMs] = useState<number>(0);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState<boolean>(false);

  // Undo / Redo history stacks
  const historyRef = useRef<SubtitleEvent[][]>([]);
  const historyIndexRef = useRef<number>(-1);

  const pushHistory = useCallback((newEvents: SubtitleEvent[]) => {
    const currentIdx = historyIndexRef.current;
    const truncated = historyRef.current.slice(0, currentIdx + 1);
    if (truncated.length >= MAX_HISTORY) {
      truncated.shift();
    }
    truncated.push(JSON.parse(JSON.stringify(newEvents)));
    historyRef.current = truncated;
    historyIndexRef.current = truncated.length - 1;
  }, []);

  const canUndo = historyIndexRef.current > 0;
  const canRedo = historyIndexRef.current < historyRef.current.length - 1;

  // Active playing event (at currentTimeMs)
  const activeEvent = events.find(
    (ev) => currentTimeMs >= ev.start_ms && currentTimeMs <= ev.end_ms
  ) || null;

  // Selected event object
  const selectedEvent = events.find((ev) => ev.id === selectedEventId) || null;

  // Fetch track and style configuration
  const loadData = useCallback(async () => {
    if (!clipId) return;
    setIsLoading(true);
    setError(null);

    try {
      // 1. Fetch style config
      const style = await api.subtitles.getClipStyle(clipId);
      setStyleConfig(style);

      // 2. Fetch track
      try {
        const trk = await api.subtitles.getTrack(clipId);
        setTrack(trk);
        const sorted = [...(trk.events || [])].sort(
          (a, b) => a.start_ms - b.start_ms
        );
        setEvents(sorted);
        historyRef.current = [JSON.parse(JSON.stringify(sorted))];
        historyIndexRef.current = 0;
        setHasUnsavedChanges(false);
      } catch (err) {
        if (err instanceof ClipslyApiError && err.statusCode === 404) {
          // Attempt automatic generation if no track exists yet
          try {
            const trk = await api.subtitles.generateTrack(clipId, {
              preset_name: style?.preset_name || "KARAOKE_AMBER",
            });
            setTrack(trk);
            const sorted = [...(trk.events || [])].sort(
              (a, b) => a.start_ms - b.start_ms
            );
            setEvents(sorted);
            historyRef.current = [JSON.parse(JSON.stringify(sorted))];
            historyIndexRef.current = 0;
            setHasUnsavedChanges(false);
          } catch {
            setTrack(null);
            setEvents([]);
          }
        } else {
          throw err;
        }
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

  // Update text for an event locally
  const updateEventText = useCallback(
    (eventId: string, newText: string) => {
      setEvents((prev) => {
        const updated = prev.map((e) =>
          e.id === eventId
            ? { ...e, text: newText, is_modified: true }
            : e
        );
        pushHistory(updated);
        setHasUnsavedChanges(true);
        return updated;
      });
    },
    [pushHistory]
  );

  // Update timing for an event locally
  const updateEventTiming = useCallback(
    (eventId: string, startMs: number, endMs: number) => {
      setEvents((prev) => {
        const clampedStart = Math.max(0, startMs);
        const clampedEnd = Math.min(clipDurationMs || 9999999, Math.max(clampedStart + 50, endMs));

        const updated = prev.map((e) =>
          e.id === eventId
            ? { ...e, start_ms: clampedStart, end_ms: clampedEnd, is_modified: true }
            : e
        );
        // Sort chronologically and re-index
        updated.sort((a, b) => a.start_ms - b.start_ms);
        updated.forEach((e, idx) => {
          e.sequence_index = idx;
        });

        pushHistory(updated);
        setHasUnsavedChanges(true);
        return updated;
      });
    },
    [clipDurationMs, pushHistory]
  );

  // Undo
  const undo = useCallback(() => {
    if (historyIndexRef.current > 0) {
      historyIndexRef.current -= 1;
      const snapshot = JSON.parse(
        JSON.stringify(historyRef.current[historyIndexRef.current])
      );
      setEvents(snapshot);
      setHasUnsavedChanges(true);
    }
  }, []);

  // Redo
  const redo = useCallback(() => {
    if (historyIndexRef.current < historyRef.current.length - 1) {
      historyIndexRef.current += 1;
      const snapshot = JSON.parse(
        JSON.stringify(historyRef.current[historyIndexRef.current])
      );
      setEvents(snapshot);
      setHasUnsavedChanges(true);
    }
  }, []);

  // Create event
  const createEvent = useCallback(
    async (startMs: number, endMs: number, text: string) => {
      if (!clipId) return;
      setIsSaving(true);
      setError(null);
      try {
        const trk = await api.subtitles.createEvent(clipId, {
          start_ms: Math.max(0, startMs),
          end_ms: Math.min(clipDurationMs, Math.max(startMs + 50, endMs)),
          text: text.trim() || "New Subtitle",
        });
        setTrack(trk);
        const sorted = [...(trk.events || [])].sort((a, b) => a.start_ms - b.start_ms);
        setEvents(sorted);
        pushHistory(sorted);
        setHasUnsavedChanges(false);
      } catch (err: unknown) {
        const msg =
          err instanceof ClipslyApiError
            ? err.detail
            : err instanceof Error
            ? err.message
            : "Failed to create subtitle event.";
        setError(msg);
      } finally {
        setIsSaving(false);
      }
    },
    [clipId, clipDurationMs, pushHistory]
  );

  // Delete event
  const deleteEvent = useCallback(
    async (eventId: string) => {
      if (!clipId) return;
      setIsSaving(true);
      setError(null);
      try {
        const trk = await api.subtitles.deleteEvent(clipId, eventId);
        setTrack(trk);
        const sorted = [...(trk.events || [])].sort((a, b) => a.start_ms - b.start_ms);
        setEvents(sorted);
        if (selectedEventId === eventId) {
          setSelectedEventId(null);
        }
        pushHistory(sorted);
        setHasUnsavedChanges(false);
      } catch (err: unknown) {
        const msg =
          err instanceof ClipslyApiError
            ? err.detail
            : err instanceof Error
            ? err.message
            : "Failed to delete subtitle event.";
        setError(msg);
      } finally {
        setIsSaving(false);
      }
    },
    [clipId, selectedEventId, pushHistory]
  );

  // Split event at timestamp
  const splitEvent = useCallback(
    async (eventId: string, splitMs: number, firstPart?: string, secondPart?: string) => {
      if (!clipId) return;
      setIsSaving(true);
      setError(null);
      try {
        const trk = await api.subtitles.splitEvent(clipId, eventId, {
          split_ms: splitMs,
          first_part_text: firstPart,
          second_part_text: secondPart,
        });
        setTrack(trk);
        const sorted = [...(trk.events || [])].sort((a, b) => a.start_ms - b.start_ms);
        setEvents(sorted);
        pushHistory(sorted);
        setHasUnsavedChanges(false);
      } catch (err: unknown) {
        const msg =
          err instanceof ClipslyApiError
            ? err.detail
            : err instanceof Error
            ? err.message
            : "Failed to split subtitle event.";
        setError(msg);
      } finally {
        setIsSaving(false);
      }
    },
    [clipId, pushHistory]
  );

  // Merge events
  const mergeEvents = useCallback(
    async (eventIds: string[]) => {
      if (!clipId || eventIds.length < 2) return;
      setIsSaving(true);
      setError(null);
      try {
        const trk = await api.subtitles.mergeEvents(clipId, { event_ids: eventIds });
        setTrack(trk);
        const sorted = [...(trk.events || [])].sort((a, b) => a.start_ms - b.start_ms);
        setEvents(sorted);
        setSelectedEventId(eventIds[0]);
        pushHistory(sorted);
        setHasUnsavedChanges(false);
      } catch (err: unknown) {
        const msg =
          err instanceof ClipslyApiError
            ? err.detail
            : err instanceof Error
            ? err.message
            : "Failed to merge subtitle events.";
        setError(msg);
      } finally {
        setIsSaving(false);
      }
    },
    [clipId, pushHistory]
  );

  // Save all modified events to backend (batch update)
  const saveAll = useCallback(async () => {
    if (!clipId) return;
    setIsSaving(true);
    setError(null);
    try {
      const items = events.map((e) => ({
        id: e.id,
        start_ms: e.start_ms,
        end_ms: e.end_ms,
        text: e.text,
      }));
      const trk = await api.subtitles.batchUpdateEvents(clipId, { events: items });
      setTrack(trk);
      const sorted = [...(trk.events || [])].sort((a, b) => a.start_ms - b.start_ms);
      setEvents(sorted);
      setHasUnsavedChanges(false);
    } catch (err: unknown) {
      const msg =
        err instanceof ClipslyApiError
          ? err.detail
          : err instanceof Error
          ? err.message
          : "Failed to save subtitle edits.";
      setError(msg);
    } finally {
      setIsSaving(false);
    }
  }, [clipId, events]);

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

  return {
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
    setCurrentTimeMs,
    setSelectedEventId,
    updateEventText,
    updateEventTiming,
    undo,
    redo,
    createEvent,
    deleteEvent,
    splitEvent,
    mergeEvents,
    saveAll,
    refreshStyle,
    reloadTrack: loadData,
  };
}
