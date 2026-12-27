export type Speed = 'off' | 'original' | 'light' | 'medium' | 'heavy'
export type MediaStatus = 'idle' | 'queued' | 'encoding' | 'completed' | 'failed' | 'skipped'

export interface Runtimes {
  light: number | null
  medium: number | null
  heavy: number | null
}

export interface AudioTrack {
  abs_index: number
  codec_name: string
  channels: number | string
  channel_layout: string
  lang: string
  title: string
}

export interface SubtitleTrack {
  abs_index: number
  codec_name: string
  lang: string
  title: string
  is_text: boolean
  forced: boolean
  events: number | null
}

export interface ActivityProfile {
  version: number
  bins: number
  combined: number[]
  audio_loudness: number[]
  audio_transients: number[]
  video_bitrate: number[]
  video_cuts: number[]
  video_is_cbr: boolean | null
  video_fixed_gop: boolean | null
  dialog_ref_db?: number | null
  credits_start_bin?: number | null
  gap_busy_pct: number | null
  gap_busy_min?: number | null
}

export interface ProbeResult {
  duration_sec: number
  video_codec: string
  video_fps: number
  audio_tracks: AudioTrack[]
  subtitle_tracks: SubtitleTrack[]
  selected_audio_index: number | null
  selected_sub_index: number | null
  runtimes: Runtimes
  dialog_pct: number | null
  timeline: number[]
  activity?: ActivityProfile | null
  needs_ocr: boolean
  note: string | null
}

export interface Movie {
  tmdb_id: number
  source_id: number
  imdb_id: string
  title: string
  sort_title: string
  year: number
  overview: string
  runtime_min: number
  genres: string[]
  rating: number
  imdb_rating: number | null
  imdb_votes: number
  rt_critics: number | null
  rt_audience: number | null
  rt_certified: boolean
  rt_url: string
  rt_checked_at: number
  studio: string
  studio_card_ts: number | null
  certification: string
  original_language: string
  digital_release: string
  ml_movie_id: number | null
  ml_prediction: number | null
  ml_user_rating: number | null
  ml_num_ratings: number
  ml_checked_at: number
  poster_url: string
  fanart_url: string
  source_file_id: number | null
  source_path: string
  source_rel_path: string
  source_folder: string
  source_size: number
  source_quality: string
  source_scene_name: string
  source_release_group: string
  source_date_added: string
  source_present: boolean
  speed: Speed
  lang_override: string | null
  audio_track: number | null
  sub_track: number | null
  embed_subs: boolean | null
  burn_subs: boolean | null
  extra_args: string
  status: MediaStatus
  output_path: string
  output_size: number
  output_speed: string
  abridged_source_file_id: number | null
  abridged_runtime_min: number | null
  dialog_pct: number | null
  runtimes: Runtimes | null
  timeline: number[]
  saved_min: number | null
  needs_upgrade: boolean
  last_error: string
}

export interface EpisodeFile {
  source_file_id: number
  tvdb_id: number
  season_number: number
  episode_numbers: number[]
  episode_title: string
  episode_overview: string
  air_date: string
  runtime_min: number
  source_path: string
  source_rel_path: string
  source_size: number
  source_quality: string
  source_date_added: string
  source_present: boolean
  speed_override: Speed | null
  effective_speed: Speed
  lang_override: string | null
  audio_track: number | null
  sub_track: number | null
  status: MediaStatus
  output_path: string
  output_size: number
  output_speed: string
  abridged_runtime_min: number | null
  dialog_pct: number | null
  runtimes: Runtimes | null
  timeline: number[]
  saved_min: number | null
  last_error: string
}

export interface SeasonGroup {
  season_number: number
  speed_override: Speed | null
  effective_speed: Speed
  episode_count: number
  abridged_count: number
  queued_count: number
  failed_count: number
  saved_min: number
  episodes: EpisodeFile[]
}

export interface SeriesSummary {
  tvdb_id: number
  source_id: number
  imdb_id: string
  title: string
  sort_title: string
  year: number
  overview: string
  runtime_min: number
  genres: string[]
  network: string
  rating: number
  imdb_rating: number | null
  imdb_votes: number
  rt_critics: number | null
  rt_audience: number | null
  rt_certified: boolean
  rt_url: string
  rt_checked_at: number
  original_language: string
  poster_url: string
  fanart_url: string
  speed: Speed
  auto_abridge: boolean
  lang_override: string | null
  episode_count: number
  abridged_count: number
  queued_count: number
  failed_count: number
  season_count: number
  saved_min: number
  output_size: number
}

export interface SeriesDetail extends SeriesSummary {
  seasons: SeasonGroup[]
}

export interface Job {
  id: number
  job_type?: 'encode' | 'analyze'
  media_type: 'movie' | 'episode'
  media_key: string
  title: string
  subtitle: string
  poster_url: string
  source_path: string
  target_path: string
  speed: Speed
  lang: string
  status: 'queued' | 'encoding' | 'completed' | 'failed' | 'cancelled'
  phase: string
  percentage: number
  segments_done: number
  segments_total: number
  eta_seconds: number | null
  encoder_used: string
  source_size: number
  output_size: number
  summary: string
  runtimes: Runtimes | null
  error: string
  log_tail: string
  priority: number
  created_at: number
  started_at: number | null
  finished_at: number | null
}

export interface DiskInfo {
  path: string
  total_bytes: number
  used_bytes: number
  free_bytes: number
  free_gb: number
  used_pct: number
}

export interface Stats {
  movies_total: number
  movies_abridged: number
  movies_skipped: number
  series_total: number
  episodes_total: number
  episodes_abridged: number
  hours_saved: number
  minutes_saved: number
  output_bytes: number
  source_bytes_abridged: number
  queue_count: number
  encoding_count: number
  failed_count: number
  radarr_enabled: boolean
  sonarr_enabled: boolean
  syncing: boolean
  last_sync_at: number | null
  last_sync_error: string
  encoder: string
  video_codec: string
  min_free_gb: number
  disk: DiskInfo
}

export interface Settings {
  default_movie_speed: Speed
  default_show_speed: Speed
  auto_abridge_movies: boolean
  auto_abridge_shows: boolean
  delete_on_source_removed: boolean
  embed_subs: boolean
  burn_subs: boolean
  cross_lang_detection: boolean
  encoder: 'auto' | 'qsv' | 'vaapi' | 'nvenc' | 'cpu'
  video_codec: 'h264' | 'hevc'
  video_quality: number
  min_free_gb: number
  jobs_parallelism: number
  sync_interval_minutes: number
  movielens_min_ratings: number
  movielens_refresh_days: number
  speed_rules: SpeedRule[]
  plex_url: string
  plex_token: string
  jellyfin_url: string
  jellyfin_api_key: string
}

export interface ConnectionStatus {
  url: string
  root_folder: string
  connected: boolean
  version?: string
  error?: string
}

export type RuleField =
  | 'movielens'
  | 'imdb'
  | 'rt_critics'
  | 'rt_audience'
  | 'genre'
  | 'runtime_min'
  | 'busy_gap_min'

export type RuleOp = 'gte' | 'gt' | 'lte' | 'lt' | 'contains'

export interface SpeedRule {
  id: string
  enabled: boolean
  field: RuleField
  op: RuleOp
  value: number | string
  speed: Speed
}

export interface RulePreviewItem {
  tmdb_id: number
  title: string
  year: number
  current_speed: Speed
  speed_manual: boolean
  status: MediaStatus
  resolved_speed: Speed
  matched_rule: string
  waiting_on: string | null
  would_change: boolean
}

export interface MovieLensStatus {
  cookies_file: string
  configured: boolean
  connected: boolean
  username: string
  num_ratings: number
  error: string
  syncing?: boolean
  last_sync_at?: number | null
}
