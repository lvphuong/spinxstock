"""Embedding identities shared by the app and the team server.

Vectors are comparable only within one model, fed the same text. The app's providers and the
server's optional embedding worker therefore name a model and build the text to embed with the
functions here: a vector the server makes for ``api:voyage/voyage-4@1024`` sits in the same space
as one the app made for that id.
"""

from __future__ import annotations

VOYAGE_DEFAULT_MODEL = "voyage-4"
OLLAMA_DEFAULT_MODEL = "bge-m3"
#: Dimensions of the Ollama models the app knows; others must be configured.
OLLAMA_DIMS = {"bge-m3": 1024, "nomic-embed-text": 768, "mxbai-embed-large": 1024}


def voyage_model_id(model: str, dim: int) -> str:
    return f"api:voyage/{model}@{dim}"


def ollama_model_id(model: str) -> str:
    return f"local:ollama/{model}"


def embedding_text(heading: str | None, text: str) -> str:
    """What is embedded for a chunk: its heading line, then its text."""
    return text if heading is None else f"{heading}\n{text}"
