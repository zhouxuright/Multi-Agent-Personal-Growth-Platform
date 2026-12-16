"""应用配置：全部可通过 .env 覆盖。"""
import hashlib
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    APP_NAME: str = "LifeOS · 多 Agent 个人成长操作系统"
    APP_VERSION: str = "1.0.0"
    API_PREFIX: str = "/api"

    DB_HOST: str = "127.0.0.1"
    DB_PORT: int = 3306
    DB_USER: str = "root"
    # 不在源码里写默认密码：代码要进版本库，密码不能跟着进去。
    # 本地和部署都通过 .env 提供（模板见 backend/.env.example）。
    DB_PASSWORD: str = ""
    DB_NAME: str = "growth_os"

    # 可选：填入后 Agent 自动从规则引擎升级为大模型推理
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.deepseek.com/v1"
    LLM_MODEL: str = "deepseek-chat"
    LLM_TIMEOUT: float = 60.0

    # 成本核算单价（元 / 百万 token）。默认取 deepseek-chat 的公开价，
    # 换 provider 必须改这两个值，否则看板上的钱是错的——错的钱比没有钱更糟。
    LLM_PRICE_IN: float = 1.0
    LLM_PRICE_OUT: float = 2.0

    # RAG 向量化。留空则用本地特征哈希向量（零依赖、可复现，但只有字面邻近）；
    # 填了任何 OpenAI 兼容的 /embeddings 服务（云端或本地 ollama）就切换成真语义向量。
    # 目标模型：智源 BGE-M3（1024 维），例如魔搭 ModelScope：
    #   EMBEDDING_BASE_URL=https://api-inference.modelscope.cn/v1
    #   EMBEDDING_MODEL=BAAI/bge-m3
    # 注意：换 provider 或换维度后必须在知识库里「重建索引」，旧向量与新向量不可比。
    EMBEDDING_BASE_URL: str = ""
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_MODEL: str = ""
    # 0 = 自动：OpenAI 兼容接口以模型首次返回的维度为准（BGE-M3 是 1024）；
    # 本地哈希向量用 384。填错也不会坏，实际维度会覆盖它。
    EMBEDDING_DIM: int = 0
    # 单次请求最多送多少段文本。云端 embeddings 通常有批量上限，分批避免 400。
    EMBEDDING_BATCH_SIZE: int = 16
    EMBEDDING_TIMEOUT: float = 60.0

    # RAG 检索默认参数
    RAG_CHUNK_SIZE: int = 420
    RAG_CHUNK_OVERLAP: int = 80
    RAG_TOP_K: int = 4

    CORS_ORIGINS: str = "*"

    # ---- 认证 ----
    # 令牌签名密钥。**生产必须显式配置**，否则换库密码会让所有人掉线。
    AUTH_SECRET: str = ""
    # 首次启动是否灌入演示数据（4 个目标 / 13 个任务 / 5 个习惯 + 21 天打卡）。
    # 本地开发开着，打开就有内容；对外部署必须关掉——
    # 新用户注册完看到的是别人的目标，比看到空白更糟（见第二十六章 B）。
    SEED_DEMO_DATA: bool = True

    # 是否强制所有业务接口携带令牌。
    # 默认关闭：阶段 1 只铺地基，现有前端还没接 token，一开就全站 401。
    # 阶段 3 把业务路由逐个改成依赖 `get_current_user` 后，再翻成 true。
    AUTH_REQUIRED: bool = False
    # 令牌有效期，默认 7 天。个人成长类产品使用频率低，太短会天天要重登。
    TOKEN_TTL: int = 7 * 24 * 3600
    # 兼容期（AUTH_REQUIRED=false）里，无令牌的请求算作哪个用户。
    # 必须是现有数据所属的 1 号用户，否则老数据会「消失」。
    DEFAULT_USER_ID: int = 1

    @property
    def database_url(self) -> str:
        return (
            f"mysql+pymysql://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}?charset=utf8mb4"
        )

    @property
    def auth_secret(self) -> str:
        """未配置时从库密码派生。

        这样重启后已签发的 token 仍然有效（开发时不用天天重登），
        但代价是**换库密码等于全员掉线**。生产环境请显式配 AUTH_SECRET。
        """
        if self.AUTH_SECRET.strip():
            return self.AUTH_SECRET.strip()
        return hashlib.sha256(f"{self.APP_NAME}:{self.DB_PASSWORD}".encode()).hexdigest()

    @property
    def llm_enabled(self) -> bool:
        return bool(self.LLM_API_KEY.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
