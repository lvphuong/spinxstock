"""Settings screen: the editable sections of ``settings.toml`` (never API keys)."""

from __future__ import annotations

from pydantic import Field

from spinx_backend.config import EmbeddingSettings, LLMSettings, MarketSettings, RagSettings
from spinx_backend.contracts.common import ContractModel


class EditableSettings(ContractModel):
    llm: LLMSettings
    embeddings: EmbeddingSettings
    rag: RagSettings
    market: MarketSettings


class SettingsView(ContractModel):
    settings: EditableSettings = Field(description="Giá trị đang có hiệu lực.")
    defaults: EditableSettings
    env_overrides: list[str] = Field(
        default_factory=list,
        description="Các mục bị biến môi trường SPINX_* ghi đè (VD 'llm.model'); sửa trong file "
        "không có tác dụng cho tới khi bỏ biến đó.",
    )
    config_path: str
    data_dir: str
    vector_models: list[str] = Field(
        default_factory=list,
        description="model_id của các vector đã lưu; khác model embedding hiện tại thì cần tạo "
        "lại chỉ mục.",
    )
