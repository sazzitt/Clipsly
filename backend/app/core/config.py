from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized application configuration managing local workstation paths, ports, and models."""
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    APP_NAME: str = "Clipsly"
    VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Local-only loopback binding
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    API_V1_PREFIX: str = "/api/v1"

    # CORS origins: Strictly local Vite dev server
    CORS_ORIGINS: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    ALLOWED_HOSTS: list[str] = [
        "127.0.0.1",
        "localhost",
        "127.0.0.1:8000",
        "localhost:8000",
    ]

    # Base filesystem paths relative to Clipsly root
    PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent.parent
    DATA_DIR: Path = PROJECT_ROOT / "data"
    LOGS_DIR: Path = PROJECT_ROOT / "logs"
    STORAGE_DIR: Path = PROJECT_ROOT / "storage"

    DATABASE_URL: str = f"sqlite+aiosqlite:///{PROJECT_ROOT / 'data' / 'clipsly.db'}"

    # Request limits & timeouts
    MAX_UPLOAD_SIZE_BYTES: int = 10 * 1024 * 1024 * 1024  # 10GB max file size
    MIN_VIDEO_DURATION_SECONDS: float = 300.0  # 5 minutes
    MAX_VIDEO_DURATION_SECONDS: float = 7200.0  # 120 minutes
    ENFORCE_DURATION_LIMITS: bool = True
    ALLOWED_VIDEO_EXTENSIONS: list[str] = [".mp4", ".mkv", ".mov", ".webm"]
    UPLOAD_CHUNK_SIZE_BYTES: int = 1024 * 1024  # 1MB buffer
    API_TIMEOUT_SECONDS: int = 30
    LOG_LEVEL: str = "INFO"

    # Hardware & Model Defaults (ADR-002: 4GB VRAM constraint)
    TRANSCRIPTION_MODEL: str = "base"
    TRANSCRIPTION_COMPUTE_TYPE: str = "float16"
    FORCE_CPU_TRANSCRIPTION: bool = False
    WHISPER_BEAM_SIZE: int = 5
    DEFAULT_WHISPER_LANGUAGE: str | None = None  # None = auto-detect
    DEFAULT_SUBTITLE_LANGUAGE: str = "hinglish"
    ENABLE_WORD_TIMESTAMPS: bool = True

    # Long-Audio Streaming Chunking (videos up to 2h / 7200s)
    LONG_AUDIO_CHUNK_THRESHOLD_SECONDS: float = 900.0  # Chunk WAVs longer than 15 minutes
    LONG_AUDIO_CHUNK_SECONDS: float = 900.0            # 15-minute sequential transcription windows
    LONG_AUDIO_CHUNK_OVERLAP_SECONDS: float = 5.0      # 5s boundary overlap for seam deduplication

    # Silero VAD & Audio Conditioning Settings (tuned for mixed Hindi/Hinglish/Indian-English speech)
    VAD_ENABLED: bool = True
    VAD_THRESHOLD: float = 0.38
    VAD_MIN_SPEECH_DURATION_MS: int = 200
    VAD_MAX_SPEECH_DURATION_S: float = 30.0
    VAD_MIN_SILENCE_DURATION_MS: int = 600
    VAD_SPEECH_PAD_MS: int = 180
    AUDIO_DIALOGUE_FILTER_ENABLED: bool = True

    # Anti-Hallucination & Code-Switching Whisper Inference Guardrails
    WHISPER_REPETITION_PENALTY: float = 1.12
    WHISPER_NO_REPEAT_NGRAM_SIZE: int = 3
    WHISPER_COMPRESSION_RATIO_THRESHOLD: float = 2.2
    WHISPER_HALLUCINATION_SILENCE_THRESHOLD: float = 1.5
    WHISPER_HOTWORDS: str = (
        "AI, API, Python, React, FastAPI, FFmpeg, Clipsly, Whisper, CUDA, VRAM, "
        "project, software, server, database, coding, subscribe, guys"
    )

    DEFAULT_VIDEO_ENCODER: str = "h264_nvenc"
    MIN_FREE_DISK_SPACE_GB: int = 10

    # Optional External AI API Key (None by default, sovereign heuristic engine preferred)
    EXTERNAL_AI_API_KEY: str | None = None

    @property
    def UPLOAD_DIR(self) -> Path:
        return self.STORAGE_DIR / "uploads"

    @property
    def EXPORT_DIR(self) -> Path:
        return self.STORAGE_DIR / "exports"

    @property
    def CLIPS_DIR(self) -> Path:
        return self.STORAGE_DIR / "clips"

    @property
    def CACHE_DIR(self) -> Path:
        return self.STORAGE_DIR / "cache"

    @property
    def AUDIO_DIR(self) -> Path:
        return self.STORAGE_DIR / "audio"

    @property
    def TEMP_DIR(self) -> Path:
        return self.STORAGE_DIR / "temp"

    # Social Publishing OAuth 2.0 Configuration (optional env defaults; tokens encrypted at rest)
    OAUTH_ENCRYPTION_KEY: str | None = None
    YOUTUBE_CLIENT_ID: str | None = None
    YOUTUBE_CLIENT_SECRET: str | None = None
    YOUTUBE_REDIRECT_URI: str = "http://127.0.0.1:8000/api/v1/publishing/oauth/youtube/callback"
    INSTAGRAM_CLIENT_ID: str | None = None
    INSTAGRAM_CLIENT_SECRET: str | None = None
    INSTAGRAM_REDIRECT_URI: str = "http://127.0.0.1:8000/api/v1/publishing/oauth/instagram/callback"

    @property
    def SUBTITLES_DIR(self) -> Path:
        return self.STORAGE_DIR / "subtitles"

    @property
    def WHISPER_MODELS_DIR(self) -> Path:
        return self.DATA_DIR / "models" / "whisper"

    def model_post_init(self, __context) -> None:
        """Ensures that all local filesystem storage directories exist."""
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        self.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        self.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
        self.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        self.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        self.SUBTITLES_DIR.mkdir(parents=True, exist_ok=True)
        self.WHISPER_MODELS_DIR.mkdir(parents=True, exist_ok=True)


settings = Settings()
