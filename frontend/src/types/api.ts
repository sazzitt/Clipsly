/**
 * Canonical TypeScript Interfaces for Clipsly Frontend
 * Strictly aligns with Phase 04 REST API contracts (docs/05-API.md) and Phase 03 Database Schema (docs/04-DATABASE.md).
 */

export interface ApiError {
  detail: string;
  error_code?: string;
  status_code?: number;
}

export interface RootApiResponse {
  application: string;
  version: string;
  docs: string;
  health: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface SystemHealth {
  status: "healthy" | "degraded" | "unhealthy";
  version: string;
  database_connected: boolean;
  cuda_available: boolean;
  nvenc_available: boolean;
  nvenc_encoder_present?: boolean;
  nvenc_runtime_available?: boolean;
  selected_video_encoder?: string;
  nvenc_fallback_reason?: string | null;
  active_jobs_count: number;
  uptime_seconds: number;
}

export interface SystemHardwareTelemetry {
  gpu_vram_used_mb: number;
  gpu_vram_total_mb: number;
  gpu_vram_free_mb: number;
  gpu_utilization_percent: number;
  cpu_load_percent: number;
  system_ram_used_gb: number;
  system_ram_total_gb: number;
  ssd_free_space_gb: number;
  nvenc_encoder_present?: boolean;
  nvenc_runtime_available?: boolean;
  selected_video_encoder?: string;
  nvenc_fallback_reason?: string | null;
}

export type VideoStatus = "uploaded" | "processing" | "ready" | "failed" | string;

export interface Video {
  id: string;
  filename: string;
  original_filename: string;
  original_name?: string;
  storage_label?: string;
  file_path?: string;
  file_size_bytes: number;
  duration_seconds: number;
  width: number;
  height: number;
  aspect_ratio: string;
  fps: number;
  video_codec: string;
  video_codec_profile?: string | null;
  pixel_format?: string | null;
  bit_depth?: number | null;
  video_bitrate?: number | null;
  rotation?: number;
  orientation?: "landscape" | "portrait" | "square" | string;
  has_audio?: boolean;
  audio_codec?: string | null;
  audio_sample_rate?: number | null;
  audio_channels?: number | null;
  channel_layout?: string | null;
  audio_bitrate?: number | null;
  container_format?: string | null;
  bitrate?: number | null;
  status: VideoStatus;
  metadata_status?: "PENDING" | "PROCESSING" | "COMPLETED" | "FAILED" | string;
  metadata_extracted_at?: string | null;
  error_message?: string | null;
  file_exists?: boolean;
  audio_asset?: AudioAsset | null;
  audio_streams?: AudioStreamInfo[] | null;
  processing_jobs_count?: number;
  clips_count?: number;
  transcripts_count?: number;
  highlights_count?: number;
  created_at: string;
  updated_at?: string | null;
}

export type JobStatus =
  | "queued"
  | "extracting_audio"
  | "transcribing"
  | "scoring"
  | "completed"
  | "failed"
  | "cancelled"
  | string;

export interface ProcessingJob {
  id: string;
  video_id: string;
  job_type: string;
  status: JobStatus;
  current_step: string;
  current_stage?: string;
  progress_percent: number;
  error_message?: string | null;
  process_pid?: number | null;
  started_at?: string | null;
  completed_at?: string | null;
  created_at: string;
  updated_at?: string | null;
}

export interface AudioStreamInfo {
  index: number;
  codec_name: string;
  channels: number;
  sample_rate: number;
  channel_layout?: string | null;
  bit_rate?: number | null;
  language?: string | null;
  title?: string | null;
  is_default: boolean;
}

export interface AudioAsset {
  id: string;
  video_id: string;
  job_id?: string | null;
  filename: string;
  format: string;
  codec: string;
  sample_rate: number;
  channels: number;
  channel_layout: string;
  bit_depth: number;
  duration_seconds: number;
  file_size_bytes: number;
  source_stream_index: number;
  status: string;
  error_message?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface AudioExtractionRequest {
  stream_index?: number | null;
  force_reextract?: boolean;
}

export interface AudioExtractionJobResponse {
  job_id: string;
  video_id: string;
  status: string;
  progress_percent: number;
  current_step: string;
  audio_asset?: AudioAsset | null;
}

export interface Transcript {
  id: string;
  video_id: string;
  audio_asset_id?: string | null;
  model_name: string;
  compute_type?: string;
  device?: string;
  language: string;
  language_probability?: number | null;
  status?: string;
  full_text?: string;
  word_count?: number;
  segment_count?: number;
  audio_duration_seconds?: number | null;
  duration_seconds?: number | null;
  processing_time_seconds?: number;
  error_message?: string | null;
  is_active?: boolean;
  created_at: string;
  updated_at?: string | null;
  segments?: TranscriptSegment[] | null;
}

export interface WordTimestamp {
  word: string;
  start_ms: number;
  end_ms: number;
  probability?: number | null;
  start?: number;
  end?: number;
  score?: number;
}

export interface TranscriptSegment {
  id: string;
  transcript_id: string;
  segment_index?: number;
  start_ms: number;
  end_ms: number;
  text: string;
  words?: WordTimestamp[];
  avg_confidence?: number;
  no_speech_prob?: number | null;
  speaker_id?: string | null;
  created_at?: string | null;
  start_time?: number;
  end_time?: number;
  confidence?: number;
}

export interface TranscriptSegmentListResponse {
  transcript_id: string;
  total: number;
  offset: number;
  limit: number;
  segments: TranscriptSegment[];
}

export interface TranscriptionRequest {
  model_name?: string | null;
  device?: string | null;
  compute_type?: string | null;
  language?: string | null;
  vad_filter?: boolean | null;
  word_timestamps?: boolean | null;
  force_retranscribe?: boolean;
}

export interface TranscriptionJobResponse {
  job_id: string;
  video_id: string;
  status: string;
  progress_percent: number;
  current_step: string;
  transcript?: Transcript | null;
}

export interface ModelOptionInfo {
  model_name: string;
  description: string;
  parameters: string;
  vram_required_mb: number;
  approx_download_size_mb?: number | null;
  is_cached_locally?: boolean;
  recommended_for: string;
  devices_supported: string[];
}

export interface AvailableModelsResponse {
  models: ModelOptionInfo[];
  default_model: string;
  cuda_available: boolean;
  detected_gpu?: string | null;
  cuda_compute_types: string[];
  cpu_compute_types: string[];
}

export interface SegmentUpdateRequest {
  text: string;
}

export interface Highlight {
  id: string;
  video_id: string;
  transcript_id?: string;
  start_ms?: number;
  end_ms?: number;
  start_time?: number;
  end_time?: number;
  duration_ms?: number;
  duration_seconds?: number;
  hook_sentence?: string;
  summary?: string;
  transcript_excerpt?: string | null;
  hook_score?: number;
  flow_score?: number;
  coherence_score?: number;
  density_score?: number;
  energy_score?: number;
  sentiment_score?: number;
  composite_score: number;
  category?: string;
  detection_method?: string;
  status: string;
  rank?: number;
  scoring_version?: string;
  explanation?: string | null;
  warnings?: string[];
  detection_metadata?: Record<string, unknown>;
  reviewed_at?: string | null;
  rejection_reason?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface HighlightListResponse {
  video_id: string;
  total: number;
  highlights: Highlight[];
}

export interface HighlightDetectionRequest {
  target_duration_presets?: string[];
  min_duration_seconds?: number;
  max_duration_seconds?: number;
  min_score?: number;
  max_results?: number;
  overlap_threshold?: number;
  hook_weight?: number;
  coherence_weight?: number;
  density_weight?: number;
  sentiment_weight?: number;
  force_redetect?: boolean;
}

export interface HighlightDetectionJobResponse {
  job_id: string;
  video_id: string;
  status: string;
  progress_percent: number;
  current_step: string;
  created_at: string;
  highlights?: Highlight[];
}

export interface HighlightUpdateRequest {
  start_ms?: number;
  end_ms?: number;
  summary?: string;
  status?: string;
}

export interface HighlightRejectRequest {
  rejection_reason?: string;
}

export type AspectRatio = "9:16" | "1:1" | "16:9" | string;
export type CropMode = "blur_fill" | "center_crop" | string;
export type ConversionMode = "BLUR_PAD" | "CROP_CENTER" | "FIT_LETTERBOX" | string;
export type ClipStatus =
  | "DRAFT"
  | "QUEUED"
  | "PROCESSING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "draft"
  | "rendered"
  | "exported"
  | string;

export interface ClipGenerationRequest {
  video_id: string;
  highlight_id?: string | null;
  title?: string;
  start_ms: number;
  end_ms: number;
  aspect_ratio_mode?: string;
  conversion_mode?: string;
  target_width?: number;
  target_height?: number;
  target_fps?: number;
  force_cpu?: boolean;
}

export interface ClipGenerationResponse {
  job_id: string;
  clip_id: string;
  video_id: string;
  status: string;
  message: string;
  clip: Clip;
}

export interface ClipUpdateRequest {
  title?: string;
  start_ms?: number;
  end_ms?: number;
  aspect_ratio_mode?: string;
  conversion_mode?: string;
}

export interface ClipRenderRequest {
  title?: string;
  start_ms?: number;
  end_ms?: number;
  aspect_ratio_mode?: string;
  conversion_mode?: string;
  force_cpu?: boolean;
}

export interface Clip {
  id: string;
  video_id: string;
  video_filename?: string | null;
  video_duration_ms?: number | null;
  source_width?: number | null;
  source_height?: number | null;
  source_fps?: number | null;
  source_has_audio?: boolean | null;
  highlight_id?: string | null;
  title: string;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  aspect_ratio_mode: string;
  conversion_mode?: string;
  rendered_start_ms?: number | null;
  rendered_end_ms?: number | null;
  rendered_conversion_mode?: string | null;
  media_needs_rerender?: boolean;
  output_path?: string | null;
  output_filename?: string | null;
  width?: number;
  height?: number;
  fps?: number;
  video_codec?: string;
  audio_codec?: string | null;
  file_size_bytes?: number | null;
  encoding_backend?: string | null;
  error_message?: string | null;
  completed_at?: string | null;
  subtitle_enabled: boolean;
  subtitle_style_preset: string;
  subtitle_font_family?: string;
  subtitle_font_size?: number;
  subtitle_primary_color?: string;
  subtitle_highlight_color?: string;
  subtitle_outline_color?: string;
  subtitle_outline_width?: number;
  subtitle_vertical_position?: string;
  custom_subtitle_text?: string | null;
  status: ClipStatus;
  file_path?: string | null;
  created_at: string;
  updated_at?: string | null;
}

export type ExportStatus =
  | "QUEUED"
  | "RENDERING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "pending"
  | "rendering"
  | "completed"
  | "failed"
  | string;

export interface ExportJob {
  id: string;
  clip_id: string;
  clip_title?: string | null;
  video_id?: string;
  output_filename: string;
  output_path?: string | null;
  resolution: string;
  fps: number;
  encoder: string;
  render_time_seconds?: number | null;
  file_size_bytes?: number | null;
  status: ExportStatus;
  progress_percent: number;
  error_message?: string | null;
  process_pid?: number | null;
  file_exists?: boolean;
  started_at?: string | null;
  completed_at?: string | null;
  created_at: string;
}

export interface ExportTriggerRequest {
  force_cpu?: boolean;
}

export interface ExportTriggerResponse {
  job_id: string;
  export_id: string;
  clip_id: string;
  video_id: string;
  status: ExportStatus;
  encoder: string;
  message: string;
  export: ExportJob;
}

export interface DashboardCounts {
  total_videos: number;
  total_clips: number;
  active_jobs: number;
  completed_exports: number;
  total_transcripts: number;
  total_highlights: number;
}

export interface DashboardStorageSummary {
  ssd_free_gb: number;
  ssd_total_gb: number;
  clipsly_storage_bytes: number;
  storage_path: string;
  is_critical: boolean;
}

export interface DashboardRecentVideoItem {
  id: string;
  filename: string;
  original_filename: string;
  file_size_bytes: number;
  duration_seconds: number;
  width: number;
  height: number;
  fps: number;
  status: string;
  created_at?: string | null;
}

export interface DashboardRecentJobItem {
  id: string;
  video_id: string;
  job_type: string;
  status: string;
  progress_percent: number;
  current_step: string;
  error_message?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface DashboardSummary {
  counts: DashboardCounts;
  storage: DashboardStorageSummary;
  hardware: SystemHardwareTelemetry;
  system: SystemHealth;
  recent_videos: DashboardRecentVideoItem[];
  recent_jobs: DashboardRecentJobItem[];
}

export interface UploadProgress {
  loaded: number;
  total: number;
  percentage: number;
  speedBytesPerSec: number;
  remainingSeconds: number | null;
}

export interface UploadOptions {
  onProgress?: (progress: UploadProgress) => void;
  signal?: AbortSignal;
}

export interface SubtitlePreset {
  id: string;
  name: string;
  description: string;
  font_family: string;
  font_size: number;
  is_bold: boolean;
  is_italic: boolean;
  primary_color: string;
  primary_color_hex: string;
  secondary_color: string;
  secondary_color_hex: string;
  outline_color: string;
  outline_color_hex: string;
  back_color: string;
  back_color_hex: string;
  outline_width: number;
  shadow_depth: number;
  alignment: number;
  margin_l: number;
  margin_r: number;
  margin_v: number;
  spacing: number;
  border_style: number;
  karaoke_mode: "none" | "k" | "kf";
}

export interface FontMetadata {
  family: string;
  is_available: boolean;
  category: "system" | "user" | "curated" | string;
}

export interface FontValidationResult {
  font_family: string;
  is_available: boolean;
  resolved_font: string;
  is_fallback: boolean;
  fallback_chain: string[];
}

export interface SubtitleStyleConfig {
  clip_id: string;
  track_id: string;
  preset_name: string;
  custom_style_overrides: Record<string, unknown> | null;
  resolved_style: SubtitlePreset;
  resolved_font: string;
  is_font_fallback: boolean;
}

export interface SubtitleStyleUpdateRequest {
  preset_name?: string;
  custom_style_overrides?: Record<string, unknown>;
  recompile?: boolean;
}

export interface SubtitleWord {
  text: string;
  start_ms: number;
  end_ms: number;
  confidence?: number;
}

export type SubtitleLanguageMode = "hinglish" | "english" | "hindi" | "auto";

export interface SubtitleLanguageOption {
  id: SubtitleLanguageMode | string;
  label: string;
  description: string;
}

export interface SubtitleLanguageListResponse {
  languages: SubtitleLanguageOption[];
  default_language: SubtitleLanguageMode | string;
  total: number;
}

export interface SubtitleEvent {
  id: string;
  sequence_index: number;
  start_ms: number;
  end_ms: number;
  text: string;
  original_text?: string | null;
  words: SubtitleWord[];
  style_name: string;
  is_modified: boolean;
  needs_review?: boolean;
  review_reason?: string | null;
}

export interface SubtitleTrack {
  id: string;
  clip_id: string;
  transcript_id?: string | null;
  preset_name: string;
  is_enabled: boolean;
  is_active: boolean;
  language: SubtitleLanguageMode | string;
  source_language?: string | null;
  needs_review_count?: number;
  ass_file_path?: string | null;
  compile_status: string;
  custom_style_overrides?: Record<string, unknown> | null;
  event_count: number;
  events: SubtitleEvent[];
  created_at: string;
  updated_at?: string | null;
}

export interface SubtitleEventCreateRequest {
  start_ms: number;
  end_ms: number;
  text: string;
  style_name?: string;
  words?: SubtitleWord[];
}

export interface SubtitleEventUpdateRequest {
  text?: string;
  start_ms?: number;
  end_ms?: number;
  style_name?: string;
  words?: SubtitleWord[];
}

export interface SubtitleEventSplitRequest {
  split_ms: number;
  first_part_text?: string;
  second_part_text?: string;
}

export interface SubtitleEventsMergeRequest {
  event_ids: string[];
}

export interface SubtitleEventBatchItem {
  id: string;
  start_ms?: number;
  end_ms?: number;
  text?: string;
  style_name?: string;
  words?: SubtitleWord[];
}

export interface SubtitleEventsBatchUpdateRequest {
  events: SubtitleEventBatchItem[];
  replace_all?: boolean;
}

export type AutoClipDurationPreset = "15-30" | "30-60" | "60-90" | "all";

export interface AiAutoClipRunRequest {
  desired_clip_count?: number;
  clip_duration_preset?: AutoClipDurationPreset | string;
  min_duration_seconds?: number;
  max_duration_seconds?: number;
  min_highlight_score?: number;
  conversion_mode?: ConversionMode;
  subtitle_enabled?: boolean;
  subtitle_preset?: string;
  subtitle_language?: SubtitleLanguageMode | string;
  auto_generate_clips?: boolean;
  auto_publish?: boolean;
  force_cpu?: boolean;
  force_redetect?: boolean;
  force_retranscribe?: boolean;
  model_name?: string;
  language?: string;
}

export interface AiAutoClipItemPatchRequest {
  is_selected?: boolean;
  conversion_mode?: ConversionMode;
  subtitle_preset?: string;
}

export interface AiAutoClipBatchActionRequest {
  conversion_mode?: ConversionMode;
  subtitle_enabled?: boolean;
  subtitle_preset?: string;
  subtitle_language?: SubtitleLanguageMode | string;
  force_cpu?: boolean;
}

export interface AiAutoClipItem {
  id: string;
  batch_id: string;
  highlight_id?: string | null;
  clip_id?: string | null;
  rank: number;
  is_selected: boolean;
  conversion_mode: ConversionMode;
  subtitle_preset: string;
  status: string;
  subtitle_status: string;
  error_message?: string | null;
  start_ms?: number | null;
  end_ms?: number | null;
  duration_ms?: number | null;
  composite_score?: number | null;
  hook_sentence?: string | null;
  transcript_excerpt?: string | null;
  explanation?: string | null;
  category?: string | null;
  clip?: Clip | null;
  completed_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface AiAutoClipBatch {
  id: string;
  video_id: string;
  processing_job_id?: string | null;
  status: string;
  current_stage: string;
  progress_percent: number;
  desired_clip_count: number;
  clip_duration_preset: string;
  min_highlight_score: number;
  conversion_mode: ConversionMode;
  subtitle_enabled: boolean;
  subtitle_style_preset: string;
  subtitle_language?: SubtitleLanguageMode | string;
  auto_generate_clips: boolean;
  auto_publish?: boolean;
  force_cpu: boolean;
  transcription_model?: string | null;
  language?: string | null;
  total_candidates: number;
  selected_count: number;
  completed_clips_count: number;
  failed_clips_count: number;
  error_message?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  items: AiAutoClipItem[];
}

export type SocialPlatform = "youtube" | "instagram";

export type PublishStatus =
  | "DRAFT"
  | "READY"
  | "REVIEW_REQUIRED"
  | "SCHEDULED"
  | "UPLOADING"
  | "PUBLISHED"
  | "FAILED"
  | "CANCELLED";

export type RightsReviewStatus = "RIGHTS_CONFIRMED" | "REVIEW_REQUIRED" | "RIGHTS_UNKNOWN";

export type SourceOwnership =
  | "OWN_ORIGINAL"
  | "LICENSED_PERMISSION"
  | "THIRD_PARTY_COMMENTARY"
  | "UNKNOWN";

export interface PublishingConfig {
  auto_publish_enabled: boolean;
  youtube_enabled: boolean;
  instagram_enabled: boolean;
  default_privacy: "private" | "unlisted" | "public";
  made_for_kids: boolean;
  channel_description_template: string;
  mandatory_disclaimer: string;
  disclaimer_required: boolean;
  youtube_client_id: string;
  has_youtube_credentials: boolean;
  instagram_client_id: string;
  has_instagram_credentials: boolean;
  local_scheduler_notice: string;
  disclaimer_legal_notice: string;
  instagram_api_notice: string;
}

export interface SocialAccount {
  id: string;
  platform: SocialPlatform;
  account_name: string;
  external_account_id: string;
  handle?: string | null;
  account_type: string;
  is_selected: boolean;
  auto_publish_enabled: boolean;
  status: "CONNECTED" | "EXPIRED" | "DISCONNECTED" | "INELIGIBLE";
  has_refresh_token: boolean;
  token_expires_at?: string | null;
  scopes: string[];
  default_privacy: "private" | "unlisted" | "public";
  made_for_kids: boolean;
  default_category_id: string;
  description_template: string;
  mandatory_disclaimer: string;
  disclaimer_required: boolean;
  temp_media_host_consent: boolean;
  temp_media_base_url?: string | null;
  last_error?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ClipRightsReview {
  id?: string | null;
  clip_id: string;
  video_id: string;
  source_ownership: SourceOwnership;
  user_confirmed_rights: boolean;
  third_party_footage: boolean;
  third_party_music: boolean;
  attribution_notes: string;
  license_notes: string;
  review_status: RightsReviewStatus;
  reason: string;
  auto_publish_permitted: boolean;
  reviewed_at?: string | null;
}

export interface PublishPlatformTarget {
  id: string;
  publish_job_id: string;
  social_account_id?: string | null;
  platform: SocialPlatform;
  account_name?: string | null;
  account_handle?: string | null;
  account_type?: string | null;
  account_status?: string | null;
  temp_media_host_consent: boolean;
  status: PublishStatus;
  progress_percent: number;
  title?: string | null;
  caption?: string | null;
  description?: string | null;
  hashtags: string[];
  tags: string[];
  category_id?: string | null;
  privacy_status: string;
  made_for_kids: boolean;
  thumbnail_recommendation?: string | null;
  disclaimer_text: string;
  disclaimer_attached: boolean;
  external_media_id?: string | null;
  external_url?: string | null;
  container_id?: string | null;
  error_message?: string | null;
  attempt_count: number;
  published_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface PublishJob {
  id: string;
  clip_id: string;
  clip_title?: string | null;
  export_job_id?: string | null;
  video_id: string;
  batch_id?: string | null;
  overall_status: PublishStatus;
  schedule_mode: "MANUAL" | "IMMEDIATE" | "SCHEDULED";
  scheduled_for?: string | null;
  rights_status_snapshot: RightsReviewStatus;
  auto_triggered: boolean;
  started_at?: string | null;
  completed_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  targets: PublishPlatformTarget[];
}

export interface ManualPublishPackage {
  publish_job_id: string;
  clip_id: string;
  clip_title?: string | null;
  export_job_id?: string | null;
  download_url?: string | null;
  platforms: Record<
    string,
    {
      title?: string | null;
      caption?: string | null;
      description?: string | null;
      hashtags: string[];
      tags: string[];
      category_id?: string | null;
      privacy_status?: string | null;
      thumbnail_recommendation?: string | null;
      disclaimer_text?: string | null;
    }
  >;
}

