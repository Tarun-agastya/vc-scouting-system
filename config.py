from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # Database
    database_url: str = "postgresql://scout@localhost:5432/vc_scouting"  # real value in .env (DATABASE_URL)

    # Qdrant
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333

    # Ollama
    ollama_base_url: str = "http://localhost:11434"
    ollama_embed_model: str = "nomic-embed-text"
    ollama_reason_model: str = "qwen3:14b"

    # Discord
    discord_bot_token: Optional[str] = None

    # Gmail
    gmail_credentials_path: str = "./credentials/gmail_credentials.json"

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    log_level: str = "INFO"

    # Worker Queue
    max_qwen_workers: int = 1    # Raise via env MAX_QWEN_WORKERS; keep at 1 on Mac Mini
    page_queue_size: int = 5     # Max pages buffered between crawler and chunker
    chunk_queue_size: int = 20   # Max chunks buffered between chunker and Qwen workers
    storage_queue_size: int = 50 # Max startup dicts buffered before storage

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
