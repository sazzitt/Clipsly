/**
 * Centralized API Client for Clipsly
 * Implements typed endpoints, timeout handling, error unwrapping, and AbortController integration.
 * Strictly adheres to Phase 04 REST API Contracts (docs/05-API.md).
 */

import {
  ApiError,
  AudioAsset,
  AudioExtractionJobResponse,
  AudioExtractionRequest,
  AudioStreamInfo,
  AvailableModelsResponse,
  Clip,
  ClipGenerationRequest,
  ClipGenerationResponse,
  ClipRenderRequest,
  ClipUpdateRequest,
  DashboardSummary,
  ExportJob,
  ExportTriggerRequest,
  ExportTriggerResponse,
  FontMetadata,
  FontValidationResult,
  Highlight,
  HighlightDetectionJobResponse,
  HighlightDetectionRequest,
  HighlightListResponse,
  HighlightRejectRequest,
  HighlightUpdateRequest,
  PaginatedResponse,
  ProcessingJob,
  RootApiResponse,
  SubtitleLanguageListResponse,
  SubtitleLanguageMode,
  SubtitlePreset,
  SubtitleStyleConfig,
  SubtitleStyleUpdateRequest,
  SubtitleTrack,
  SubtitleEventCreateRequest,
  SubtitleEventUpdateRequest,
  SubtitleEventSplitRequest,
  SubtitleEventsMergeRequest,
  SubtitleEventsBatchUpdateRequest,
  AiAutoClipBatch,
  AiAutoClipBatchActionRequest,
  AiAutoClipItemPatchRequest,
  AiAutoClipRunRequest,
  SystemHardwareTelemetry,
  SystemHealth,
  Transcript,
  TranscriptionJobResponse,
  TranscriptionRequest,
  TranscriptSegment,
  TranscriptSegmentListResponse,
  UploadOptions,
  Video,
} from "../types/api";

const API_BASE_URL = "/api/v1";
const DEFAULT_TIMEOUT_MS = 10000;

export class ClipslyApiError extends Error {
  public readonly statusCode: number;
  public readonly errorCode?: string;
  public readonly detail: string;

  constructor(statusCode: number, detail: string, errorCode?: string) {
    super(`[API ${statusCode}] ${detail}`);
    this.name = "ClipslyApiError";
    this.statusCode = statusCode;
    this.errorCode = errorCode;
    this.detail = detail;
  }
}

interface RequestOptions extends RequestInit {
  timeoutMs?: number;
}

async function request<T>(endpoint: string, options: RequestOptions = {}): Promise<T> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, headers, signal, ...rest } = options;

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

  // Link caller signal if provided
  if (signal) {
    signal.addEventListener("abort", () => controller.abort());
  }

  const url = endpoint.startsWith("http") || endpoint.startsWith("/api") || endpoint === "/"
    ? endpoint
    : `${API_BASE_URL}${endpoint.startsWith("/") ? "" : "/"}${endpoint}`;

  try {
    const response = await fetch(url, {
      ...rest,
      signal: controller.signal,
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        ...headers,
      },
    });

    if (!response.ok) {
      let detail = response.statusText;
      let errorCode: string | undefined;

      try {
        const errorBody: ApiError = await response.json();
        if (errorBody && typeof errorBody.detail === "string") {
          detail = errorBody.detail;
          errorCode = errorBody.error_code;
        }
      } catch {
        // Response body wasn't JSON
      }

      throw new ClipslyApiError(response.status, detail, errorCode);
    }

    return (await response.json()) as T;
  } catch (err: unknown) {
    if (err instanceof ClipslyApiError) {
      throw err;
    }
    if (err instanceof Error) {
      if (err.name === "AbortError") {
        throw new ClipslyApiError(408, `Request timed out after ${timeoutMs}ms`);
      }
      throw new ClipslyApiError(503, err.message);
    }
    throw new ClipslyApiError(500, "Unknown network communication error occurred");
  } finally {
    clearTimeout(timeoutId);
  }
}

export interface VideoListParams {
  page?: number;
  limit?: number;
  search?: string;
  status?: string;
  sort_by?: string;
  order?: "asc" | "desc";
}

export interface JobListParams {
  page?: number;
  limit?: number;
  video_id?: string;
  status?: string;
  job_type?: string;
  search?: string;
  sort_by?: string;
  order?: "asc" | "desc";
}

export interface ClipListParams {
  page?: number;
  limit?: number;
  video_id?: string;
  status?: string;
  search?: string;
  sort_by?: string;
  order?: "asc" | "desc";
}

export interface ExportListParams {
  page?: number;
  limit?: number;
  clip_id?: string;
  video_id?: string;
  status?: string;
  search?: string;
  sort_by?: string;
  order?: "asc" | "desc";
}

function buildQueryString(params: Record<string, unknown> = {}): string {
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      searchParams.append(key, String(value));
    }
  }
  const str = searchParams.toString();
  return str ? `?${str}` : "";
}

// Scoped API Methods
export const api = {
  system: {
    getHealth: (signal?: AbortSignal) =>
      request<SystemHealth>("/system/health", { method: "GET", signal }),
    getInfo: (signal?: AbortSignal) =>
      request<Record<string, unknown>>("/system/info", { method: "GET", signal }),
    getHardware: (signal?: AbortSignal) =>
      request<SystemHardwareTelemetry>("/system/hardware", { method: "GET", signal }),
    getSettings: (signal?: AbortSignal) =>
      request<{
        settings: Record<string, { value: string; category: string; description?: string; updated_at?: string | null }>;
      }>("/system/settings", { method: "GET", signal }),
    updateSetting: (
      payload: { key: string; value: string; category?: string; description?: string },
      signal?: AbortSignal
    ) =>
      request<{ success: boolean; setting: Record<string, unknown> }>("/system/settings", {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal,
      }),
    getDashboard: (signal?: AbortSignal) =>
      request<DashboardSummary>("/system/dashboard", { method: "GET", signal }),
  },

  videos: {
    list: (params?: VideoListParams | number, limit = 20, signal?: AbortSignal) => {
      let query = "";
      if (typeof params === "number") {
        query = `?page=${params}&limit=${limit}`;
      } else if (params) {
        query = buildQueryString(params as unknown as Record<string, unknown>);
      }
      return request<PaginatedResponse<Video>>(`/videos${query}`, { method: "GET", signal });
    },
    get: (id: string, signal?: AbortSignal) =>
      request<Video>(`/videos/${id}`, { method: "GET", signal }),
    upload: (file: File, options: UploadOptions = {}): Promise<Video> => {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        const startTime = Date.now();

        if (options.signal) {
          if (options.signal.aborted) {
            return reject(new ClipslyApiError(499, "Upload cancelled by client", "CLIENT_CANCELLED"));
          }
          options.signal.addEventListener("abort", () => {
            xhr.abort();
            reject(new ClipslyApiError(499, "Upload cancelled by client", "CLIENT_CANCELLED"));
          });
        }

        xhr.upload.onprogress = (event) => {
          if (event.lengthComputable && options.onProgress) {
            const now = Date.now();
            const elapsedSec = (now - startTime) / 1000;
            const currentSpeed = elapsedSec > 0 ? event.loaded / elapsedSec : 0;
            const remainingBytes = event.total - event.loaded;
            const remainingSeconds = currentSpeed > 0 ? Math.ceil(remainingBytes / currentSpeed) : null;

            options.onProgress({
              loaded: event.loaded,
              total: event.total,
              percentage: Math.min(100, Math.round((event.loaded / event.total) * 100)),
              speedBytesPerSec: Math.round(currentSpeed),
              remainingSeconds,
            });
          }
        };

        xhr.onload = () => {
          let responseData: (Record<string, unknown> & { detail?: string; error?: { message?: string; code?: string }; error_code?: string }) | null = null;
          try {
            responseData = JSON.parse(xhr.responseText);
          } catch {
            responseData = null;
          }

          if (xhr.status >= 200 && xhr.status < 300) {
            resolve((responseData as unknown) as Video);
          } else {
            const detail = responseData?.detail || responseData?.error?.message || xhr.statusText || "Upload failed";
            const errorCode = responseData?.error_code || responseData?.error?.code;
            reject(new ClipslyApiError(xhr.status, detail, errorCode));
          }
        };

        xhr.onerror = () => {
          reject(new ClipslyApiError(503, "Network error occurred during video upload", "NETWORK_ERROR"));
        };

        xhr.ontimeout = () => {
          reject(new ClipslyApiError(408, "Video upload timed out", "TIMEOUT"));
        };

        const formData = new FormData();
        formData.append("file", file);

        xhr.open("POST", `${API_BASE_URL}/videos/upload`);
        xhr.send(formData);
      });
    },
    delete: (id: string, purgeFiles = false, signal?: AbortSignal) =>
      request<{ success: boolean; id: string; file_unlinked?: boolean }>(
        `/videos/${id}?purge_files=${purgeFiles}`,
        { method: "DELETE", signal }
      ),
    refreshMetadata: (id: string, signal?: AbortSignal) =>
      request<Video>(`/videos/${id}/metadata/refresh`, { method: "POST", signal }),
    getStreamUrl: (id: string) => `${API_BASE_URL}/videos/${id}/stream`,
    extractAudio: (id: string, options?: AudioExtractionRequest, signal?: AbortSignal) =>
      request<AudioExtractionJobResponse>(`/videos/${id}/extract-audio`, {
        method: "POST",
        body: JSON.stringify(options || {}),
        signal,
      }),
    getAudio: (id: string, signal?: AbortSignal) =>
      request<AudioAsset>(`/videos/${id}/audio`, { method: "GET", signal }),
    getAudioStreams: (id: string, signal?: AbortSignal) =>
      request<AudioStreamInfo[]>(`/videos/${id}/audio/streams`, { method: "GET", signal }),
    transcribe: (id: string, options?: TranscriptionRequest, signal?: AbortSignal) =>
      request<TranscriptionJobResponse>(`/videos/${id}/transcribe`, {
        method: "POST",
        body: JSON.stringify(options || {}),
        signal,
      }),
    getTranscript: (id: string, signal?: AbortSignal) =>
      request<Transcript>(`/videos/${id}/transcript`, { method: "GET", signal }),
  },

  jobs: {
    list: (params?: JobListParams, signal?: AbortSignal) => {
      const query = buildQueryString(params as unknown as Record<string, unknown>);
      return request<PaginatedResponse<ProcessingJob>>(`/jobs${query}`, { method: "GET", signal });
    },
    get: (jobId: string, signal?: AbortSignal) =>
      request<ProcessingJob>(`/jobs/${jobId}`, { method: "GET", signal }),
    cancel: (jobId: string, signal?: AbortSignal) =>
      request<{ id: string; status: string; current_step: string }>(
        `/jobs/${jobId}/cancel`,
        { method: "POST", signal }
      ),
  },

  transcripts: {
    get: (videoOrTranscriptId: string, signal?: AbortSignal) =>
      request<Transcript>(`/transcripts/${videoOrTranscriptId}`, { method: "GET", signal }),
    getModels: (signal?: AbortSignal) =>
      request<AvailableModelsResponse>("/transcripts/models", { method: "GET", signal }),
    getSegments: (
      transcriptId: string,
      params?: { limit?: number; offset?: number },
      signal?: AbortSignal
    ) => {
      const query = buildQueryString(params as unknown as Record<string, unknown>);
      return request<TranscriptSegmentListResponse>(`/transcripts/${transcriptId}/segments${query}`, {
        method: "GET",
        signal,
      });
    },
    updateSegment: (
      transcriptId: string,
      segmentId: string,
      text: string,
      signal?: AbortSignal
    ) =>
      request<TranscriptSegment>(`/transcripts/${transcriptId}/segments/${segmentId}`, {
        method: "PATCH",
        body: JSON.stringify({ text }),
        signal,
      }),
    transcribe: (videoId: string, options?: TranscriptionRequest, signal?: AbortSignal) =>
      request<TranscriptionJobResponse>("/transcripts/transcribe", {
        method: "POST",
        body: JSON.stringify({ video_id: videoId, ...(options || {}) }),
        signal,
      }),
  },

  highlights: {
    list: async (
      videoId: string,
      params?: { min_score?: number; status?: string; category?: string },
      signal?: AbortSignal
    ): Promise<Highlight[]> => {
      const query = params ? buildQueryString(params as unknown as Record<string, unknown>) : "";
      const res = await request<HighlightListResponse | Highlight[]>(`/highlights/${videoId}${query}`, {
        method: "GET",
        signal,
      });
      if (Array.isArray(res)) return res;
      return res.highlights || [];
    },
    listFull: (
      videoId: string,
      params?: { min_score?: number; status?: string; category?: string },
      signal?: AbortSignal
    ) => {
      const query = params ? buildQueryString(params as unknown as Record<string, unknown>) : "";
      return request<HighlightListResponse>(`/highlights/${videoId}${query}`, {
        method: "GET",
        signal,
      });
    },
    get: (highlightId: string, signal?: AbortSignal) =>
      request<Highlight>(`/highlights/detail/${highlightId}`, { method: "GET", signal }),
    detect: (videoId: string, payload?: HighlightDetectionRequest, signal?: AbortSignal) =>
      request<HighlightDetectionJobResponse>(`/videos/${videoId}/highlights/detect`, {
        method: "POST",
        body: JSON.stringify(payload || {}),
        signal,
      }),
    update: (highlightId: string, payload: HighlightUpdateRequest, signal?: AbortSignal) =>
      request<Highlight>(`/highlights/${highlightId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal,
      }),
    accept: (highlightId: string, signal?: AbortSignal) =>
      request<Highlight>(`/highlights/${highlightId}/accept`, {
        method: "POST",
        signal,
      }),
    reject: (highlightId: string, payload?: HighlightRejectRequest, signal?: AbortSignal) =>
      request<Highlight>(`/highlights/${highlightId}/reject`, {
        method: "POST",
        body: payload ? JSON.stringify(payload) : undefined,
        signal,
      }),
  },

  clips: {
    list: (params?: ClipListParams | string, signal?: AbortSignal) => {
      let query = "";
      if (typeof params === "string") {
        query = `?video_id=${params}`;
      } else if (params) {
        query = buildQueryString(params as unknown as Record<string, unknown>);
      }
      return request<PaginatedResponse<Clip>>(`/clips${query}`, { method: "GET", signal });
    },
    get: (clipId: string, signal?: AbortSignal) =>
      request<Clip>(`/clips/${clipId}`, { method: "GET", signal }),
    update: (clipId: string, payload: ClipUpdateRequest, signal?: AbortSignal) =>
      request<Clip>(`/clips/${encodeURIComponent(clipId)}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal,
      }),
    render: (clipId: string, payload?: ClipRenderRequest, signal?: AbortSignal) =>
      request<ClipGenerationResponse>(`/clips/${encodeURIComponent(clipId)}/render`, {
        method: "POST",
        body: JSON.stringify(payload || {}),
        signal,
      }),
    generate: (payload: ClipGenerationRequest, signal?: AbortSignal) =>
      request<ClipGenerationResponse>("/clips/generate", {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    cancel: (clipId: string, signal?: AbortSignal) =>
      request<{ success: boolean; id: string; status: string }>(`/clips/${encodeURIComponent(clipId)}/cancel`, {
        method: "POST",
        signal,
      }),
    getStreamUrl: (clipId: string) => `${API_BASE_URL}/clips/${encodeURIComponent(clipId)}/stream`,
    getDownloadUrl: (clipId: string) => `${API_BASE_URL}/clips/${encodeURIComponent(clipId)}/download`,
    delete: (clipId: string, signal?: AbortSignal) =>
      request<{ success: boolean; id: string }>(`/clips/${clipId}`, { method: "DELETE", signal }),
  },

  subtitles: {
    getLanguages: (signal?: AbortSignal) =>
      request<SubtitleLanguageListResponse>("/subtitles/languages", {
        method: "GET",
        signal,
      }),
    getPresets: (signal?: AbortSignal) =>
      request<{ presets: SubtitlePreset[]; default_preset: string; total: number }>("/subtitles/presets", {
        method: "GET",
        signal,
      }),
    getPreset: (presetId: string, signal?: AbortSignal) =>
      request<SubtitlePreset>(`/subtitles/presets/${encodeURIComponent(presetId)}`, {
        method: "GET",
        signal,
      }),
    getFonts: (refresh = false, signal?: AbortSignal) =>
      request<{ fonts: FontMetadata[]; total: number }>(`/subtitles/fonts?refresh=${refresh}`, {
        method: "GET",
        signal,
      }),
    validateFont: (fontFamily: string, signal?: AbortSignal) =>
      request<FontValidationResult>("/subtitles/fonts/validate", {
        method: "POST",
        body: JSON.stringify({ font_family: fontFamily }),
        signal,
      }),
    getClipStyle: (clipId: string, signal?: AbortSignal) =>
      request<SubtitleStyleConfig>(`/clips/${encodeURIComponent(clipId)}/subtitles/style`, {
        method: "GET",
        signal,
      }),
    updateClipStyle: (clipId: string, payload: SubtitleStyleUpdateRequest, signal?: AbortSignal) =>
      request<SubtitleStyleConfig>(`/clips/${encodeURIComponent(clipId)}/subtitles/style`, {
        method: "PUT",
        body: JSON.stringify(payload),
        signal,
      }),
    resetClipStyle: (clipId: string, signal?: AbortSignal) =>
      request<SubtitleStyleConfig>(`/clips/${encodeURIComponent(clipId)}/subtitles/style/reset`, {
        method: "POST",
        signal,
      }),
    getAssUrl: (clipId: string) => `${API_BASE_URL}/clips/${encodeURIComponent(clipId)}/subtitles.ass`,
    getTrack: (clipId: string, signal?: AbortSignal) =>
      request<SubtitleTrack>(`/clips/${encodeURIComponent(clipId)}/subtitles`, {
        method: "GET",
        signal,
      }),
    generateTrack: (
      clipId: string,
      payload: {
        preset_name?: string;
        language?: SubtitleLanguageMode | string;
        max_words_per_line?: number;
      },
      signal?: AbortSignal
    ) =>
      request<SubtitleTrack>(`/clips/${encodeURIComponent(clipId)}/subtitles/generate`, {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    createEvent: (clipId: string, payload: SubtitleEventCreateRequest, signal?: AbortSignal) =>
      request<SubtitleTrack>(`/clips/${encodeURIComponent(clipId)}/subtitles/events`, {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    updateEvent: (
      clipId: string,
      eventId: string,
      payload: SubtitleEventUpdateRequest,
      signal?: AbortSignal
    ) =>
      request<SubtitleTrack>(
        `/clips/${encodeURIComponent(clipId)}/subtitles/events/${encodeURIComponent(eventId)}`,
        {
          method: "PUT",
          body: JSON.stringify(payload),
          signal,
        }
      ),
    deleteEvent: (clipId: string, eventId: string, signal?: AbortSignal) =>
      request<SubtitleTrack>(
        `/clips/${encodeURIComponent(clipId)}/subtitles/events/${encodeURIComponent(eventId)}`,
        {
          method: "DELETE",
          signal,
        }
      ),
    splitEvent: (
      clipId: string,
      eventId: string,
      payload: SubtitleEventSplitRequest,
      signal?: AbortSignal
    ) =>
      request<SubtitleTrack>(
        `/clips/${encodeURIComponent(clipId)}/subtitles/events/${encodeURIComponent(eventId)}/split`,
        {
          method: "POST",
          body: JSON.stringify(payload),
          signal,
        }
      ),
    mergeEvents: (clipId: string, payload: SubtitleEventsMergeRequest, signal?: AbortSignal) =>
      request<SubtitleTrack>(`/clips/${encodeURIComponent(clipId)}/subtitles/events/merge`, {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    batchUpdateEvents: (
      clipId: string,
      payload: SubtitleEventsBatchUpdateRequest,
      signal?: AbortSignal
    ) =>
      request<SubtitleTrack>(`/clips/${encodeURIComponent(clipId)}/subtitles/events/batch`, {
        method: "PUT",
        body: JSON.stringify(payload),
        signal,
      }),
  },

  exports: {
    list: (params?: ExportListParams, signal?: AbortSignal) => {
      const query = buildQueryString(params as unknown as Record<string, unknown>);
      return request<PaginatedResponse<ExportJob>>(`/exports${query}`, { method: "GET", signal });
    },
    get: (exportId: string, signal?: AbortSignal) =>
      request<ExportJob>(`/exports/${encodeURIComponent(exportId)}`, { method: "GET", signal }),
    renderClip: (clipId: string, payload?: ExportTriggerRequest, signal?: AbortSignal) =>
      request<ExportTriggerResponse>(`/clips/${encodeURIComponent(clipId)}/export`, {
        method: "POST",
        body: JSON.stringify(payload || {}),
        signal,
      }),
    create: (payload: { clip_id: string; force_cpu?: boolean }, signal?: AbortSignal) =>
      request<ExportTriggerResponse>("/exports", {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    cancel: (exportId: string, signal?: AbortSignal) =>
      request<{ success: boolean; id: string; status: string; export?: ExportJob }>(
        `/exports/${encodeURIComponent(exportId)}/cancel`,
        { method: "POST", signal }
      ),
    getStreamUrl: (exportId: string) =>
      `${API_BASE_URL}/exports/${encodeURIComponent(exportId)}/stream`,
    getDownloadUrl: (exportId: string) =>
      `${API_BASE_URL}/exports/${encodeURIComponent(exportId)}/download`,
    delete: (exportId: string, deleteFile = false, signal?: AbortSignal) =>
      request<{ success: boolean; id: string; file_unlinked?: boolean }>(
        `/exports/${encodeURIComponent(exportId)}?delete_file=${deleteFile}`,
        { method: "DELETE", signal }
      ),
  },

  aiClips: {
    run: (videoId: string, payload?: AiAutoClipRunRequest, signal?: AbortSignal) =>
      request<AiAutoClipBatch>(`/ai-clips/videos/${encodeURIComponent(videoId)}/run`, {
        method: "POST",
        body: JSON.stringify(payload || {}),
        signal,
      }),
    listBatches: (videoId: string, signal?: AbortSignal) =>
      request<AiAutoClipBatch[]>(`/ai-clips/videos/${encodeURIComponent(videoId)}/batches`, {
        method: "GET",
        signal,
      }),
    getBatch: (batchId: string, signal?: AbortSignal) =>
      request<AiAutoClipBatch>(`/ai-clips/batches/${encodeURIComponent(batchId)}`, {
        method: "GET",
        signal,
      }),
    updateItem: (
      batchId: string,
      itemId: string,
      payload: AiAutoClipItemPatchRequest,
      signal?: AbortSignal
    ) =>
      request<AiAutoClipBatch>(
        `/ai-clips/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(itemId)}`,
        {
          method: "PATCH",
          body: JSON.stringify(payload),
          signal,
        }
      ),
    generateSelected: (
      batchId: string,
      payload?: AiAutoClipBatchActionRequest,
      signal?: AbortSignal
    ) =>
      request<AiAutoClipBatch>(`/ai-clips/batches/${encodeURIComponent(batchId)}/generate`, {
        method: "POST",
        body: JSON.stringify(payload || {}),
        signal,
      }),
    retryBatch: (
      batchId: string,
      payload?: AiAutoClipBatchActionRequest,
      signal?: AbortSignal
    ) =>
      request<AiAutoClipBatch>(`/ai-clips/batches/${encodeURIComponent(batchId)}/retry`, {
        method: "POST",
        body: JSON.stringify(payload || {}),
        signal,
      }),
    regenerateItem: (
      batchId: string,
      itemId: string,
      payload?: AiAutoClipBatchActionRequest,
      signal?: AbortSignal
    ) =>
      request<AiAutoClipBatch>(
        `/ai-clips/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(itemId)}/regenerate`,
        {
          method: "POST",
          body: JSON.stringify(payload || {}),
          signal,
        }
      ),
    cancelBatch: (batchId: string, signal?: AbortSignal) =>
      request<AiAutoClipBatch>(`/ai-clips/batches/${encodeURIComponent(batchId)}/cancel`, {
        method: "POST",
        signal,
      }),
  },

  publishing: {
    getConfig: (signal?: AbortSignal) =>
      request<import("@/types/api").PublishingConfig>("/publishing/config", { method: "GET", signal }),
    updateConfig: (
      payload: Partial<
        import("@/types/api").PublishingConfig & {
          youtube_client_secret?: string;
          instagram_client_secret?: string;
        }
      >,
      signal?: AbortSignal
    ) =>
      request<import("@/types/api").PublishingConfig>("/publishing/config", {
        method: "PUT",
        body: JSON.stringify(payload),
        signal,
      }),
    getAccounts: (signal?: AbortSignal) =>
      request<{ accounts: import("@/types/api").SocialAccount[] }>("/publishing/accounts", {
        method: "GET",
        signal,
      }),
    startOAuth: (platform: "youtube" | "instagram", frontendOrigin?: string, signal?: AbortSignal) =>
      request<{ platform: string; state: string; auth_url: string; expires_at: string }>(
        `/publishing/oauth/${platform}/start`,
        {
          method: "POST",
          body: JSON.stringify({ frontend_origin: frontendOrigin || window.location.origin }),
          signal,
        }
      ),
    updateAccount: (
      accountId: string,
      payload: Partial<import("@/types/api").SocialAccount>,
      signal?: AbortSignal
    ) =>
      request<import("@/types/api").SocialAccount>(`/publishing/accounts/${encodeURIComponent(accountId)}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal,
      }),
    disconnectAccount: (accountId: string, signal?: AbortSignal) =>
      request<import("@/types/api").SocialAccount>(`/publishing/accounts/${encodeURIComponent(accountId)}`, {
        method: "DELETE",
        signal,
      }),
    getRights: (clipId: string, signal?: AbortSignal) =>
      request<import("@/types/api").ClipRightsReview>(`/publishing/clips/${encodeURIComponent(clipId)}/rights`, {
        method: "GET",
        signal,
      }),
    updateRights: (
      clipId: string,
      payload: {
        source_ownership: import("@/types/api").SourceOwnership;
        user_confirmed_rights: boolean;
        third_party_footage: boolean;
        third_party_music: boolean;
        attribution_notes?: string;
        license_notes?: string;
      },
      signal?: AbortSignal
    ) =>
      request<import("@/types/api").ClipRightsReview>(`/publishing/clips/${encodeURIComponent(clipId)}/rights`, {
        method: "PUT",
        body: JSON.stringify(payload),
        signal,
      }),
    listJobs: (params?: { clip_id?: string; status?: string }, signal?: AbortSignal) => {
      const sp = new URLSearchParams();
      if (params?.clip_id) sp.set("clip_id", params.clip_id);
      if (params?.status) sp.set("status", params.status);
      const q = sp.toString();
      return request<{ jobs: import("@/types/api").PublishJob[] }>(`/publishing/jobs${q ? `?${q}` : ""}`, {
        method: "GET",
        signal,
      });
    },
    createJob: (
      payload: {
        clip_id: string;
        platforms?: string[];
        export_job_id?: string;
        schedule_mode?: "MANUAL" | "IMMEDIATE" | "SCHEDULED";
        scheduled_for?: string;
        ensure_export?: boolean;
      },
      signal?: AbortSignal
    ) =>
      request<import("@/types/api").PublishJob>("/publishing/jobs", {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    getJob: (jobId: string, signal?: AbortSignal) =>
      request<import("@/types/api").PublishJob>(`/publishing/jobs/${encodeURIComponent(jobId)}`, {
        method: "GET",
        signal,
      }),
    regenerateMetadata: (jobId: string, platform?: string, signal?: AbortSignal) =>
      request<import("@/types/api").PublishJob>(`/publishing/jobs/${encodeURIComponent(jobId)}/regenerate`, {
        method: "POST",
        body: JSON.stringify(platform ? { platform } : {}),
        signal,
      }),
    updateTarget: (
      jobId: string,
      targetId: string,
      payload: {
        title?: string;
        caption?: string;
        description?: string;
        hashtags?: string[];
        tags?: string[];
        category_id?: string;
        privacy_status?: string;
        made_for_kids?: boolean;
      },
      signal?: AbortSignal
    ) =>
      request<import("@/types/api").PublishJob>(
        `/publishing/jobs/${encodeURIComponent(jobId)}/targets/${encodeURIComponent(targetId)}`,
        {
          method: "PUT",
          body: JSON.stringify(payload),
          signal,
        }
      ),
    publishJob: (
      jobId: string,
      payload: {
        mode?: "IMMEDIATE" | "SCHEDULED";
        scheduled_for?: string;
        platforms?: string[];
        retry_failed_only?: boolean;
      },
      signal?: AbortSignal
    ) =>
      request<import("@/types/api").PublishJob>(`/publishing/jobs/${encodeURIComponent(jobId)}/publish`, {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      }),
    cancelJob: (jobId: string, signal?: AbortSignal) =>
      request<import("@/types/api").PublishJob>(`/publishing/jobs/${encodeURIComponent(jobId)}/cancel`, {
        method: "POST",
        signal,
      }),
    getManualPackage: (jobId: string, signal?: AbortSignal) =>
      request<import("@/types/api").ManualPublishPackage>(
        `/publishing/jobs/${encodeURIComponent(jobId)}/manual-package`,
        { method: "GET", signal }
      ),
  },
};

// Backward-compatibility helpers for Phase 06 components
export async function fetchSystemHealth(signal?: AbortSignal): Promise<SystemHealth> {
  return api.system.getHealth(signal);
}

export async function fetchRootMeta(signal?: AbortSignal): Promise<RootApiResponse> {
  return request<RootApiResponse>("/", { method: "GET", signal });
}
