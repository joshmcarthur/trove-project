"""The ``embed@1`` bounded text embedding tool."""

import hashlib
import math
import os
import struct
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from trove_decisions import Tool, ToolBlob, ToolInput, ToolOutput
from trove_provider_openrouter import (
    OpenRouterClient,
    usage_cost,
)

MAX_TEXT_CHARS = 256 * 1024
MAX_CHUNK_CHARS = 4096
MAX_CHUNK_COUNT = 512
MAX_DIMENSION = 4096
PROVIDER_TIMEOUT = 40.0
API_BASE = "https://openrouter.ai/api/v1"
MIN_DERIVED_TEXT_WORDS = 4


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: Annotated[str, Field(min_length=1, max_length=256)] = Field(
        default_factory=lambda: os.environ.get("TROVE_EMBED_MODEL", "").strip()
    )
    chunk_chars: Annotated[int, Field(ge=1, le=MAX_CHUNK_CHARS)] = 512
    overlap: Annotated[int, Field(ge=0, le=MAX_CHUNK_CHARS)] = 64

    @model_validator(mode="after")
    def validate_overlap(self) -> "Options":
        if self.overlap >= self.chunk_chars:
            raise ValueError("overlap must be less than chunk_chars")
        return self


class Chunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, Field(min_length=1, max_length=128)]
    source: Annotated[str, Field(min_length=1, max_length=128)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(ge=0)]
    preview: Annotated[str, Field(max_length=160)]


class EmbedResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Annotated[str, Field(max_length=64)]
    model: Annotated[str, Field(max_length=256)]
    responseModel: Annotated[str, Field(max_length=256)]
    dimension: Annotated[int, Field(ge=1, le=MAX_DIMENSION)]
    precision: Annotated[str, Field(max_length=32)]
    normalization: Annotated[str, Field(max_length=32)]
    chunkCount: Annotated[int, Field(ge=1, le=MAX_CHUNK_COUNT)]
    chunks: list[Chunk] = Field(max_length=MAX_CHUNK_COUNT)
    cost: float | None = Field(default=None, ge=0)
    diagnostics: list[str] = Field(default_factory=list, max_length=16)


def embed(tool_input: ToolInput) -> ToolOutput:
    options = tool_input.options
    if not isinstance(options, Options):
        raise ValueError("embed received invalid options")

    configured_model = os.environ.get("TROVE_EMBED_MODEL", "").strip()
    if not configured_model:
        raise ValueError("TROVE_EMBED_MODEL is required")
    if options.model != configured_model:
        raise ValueError("embed model options must match TROVE_EMBED_MODEL")
    api_key = embed_api_key()

    sources = embed_sources(tool_input.record.attributes, tool_input.outputs)
    text = "\n".join(source["text"] for source in sources)
    if not text:
        raise ValueError("embed has no text to embed")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"embed text exceeds {MAX_TEXT_CHARS} characters")

    chunks = _chunks(sources, options.chunk_chars, options.overlap)
    if len(chunks) > MAX_CHUNK_COUNT:
        raise ValueError(f"embed exceeds {MAX_CHUNK_COUNT} chunks")

    result_model, vectors, response = embed_texts(
        [chunk["text"] for chunk in chunks], configured_model, api_key
    )
    dimension = len(vectors[0])
    blob = struct.pack(
        f"<{dimension * len(vectors)}f",
        *(value for vector in vectors for value in vector),
    )

    diagnostics = []
    provider = response.get("provider")
    if isinstance(provider, dict):
        name = provider.get("name")
        if isinstance(name, str) and name:
            diagnostics.append(f"provider={name[:64]}")
    if isinstance(response.get("model"), str):
        diagnostics.append(f"resolved_model={response['model'][:256]}")

    result = EmbedResult(
        provider="openrouter",
        model=configured_model,
        responseModel=result_model,
        dimension=dimension,
        precision="float32",
        normalization="l2",
        chunkCount=len(chunks),
        chunks=[
            Chunk(
                id=chunk["id"],
                source=chunk["source"],
                start=chunk["start"],
                end=chunk["end"],
                preview=chunk["text"][:160],
            )
            for chunk in chunks
        ],
        cost=usage_cost(response),
        diagnostics=diagnostics,
    )
    return ToolOutput(
        result=result.model_dump(mode="json"),
        blobs=(ToolBlob("vectors", "application/x-trove-float32le", blob),),
    )


def embed_api_key() -> str:
    api_key = os.environ.get("TROVE_EMBED_API_KEY")
    api_key_file = os.environ.get("TROVE_EMBED_API_KEY_FILE")
    if api_key:
        value = api_key.strip()
    elif api_key_file:
        value = Path(api_key_file).read_text(encoding="utf-8").strip()
    else:
        value = ""
    if not value:
        raise ValueError("a TROVE_EMBED API key or API key file is required")
    return value


def embed_texts(
    texts: list[str], model: str, api_key: str, timeout: float = PROVIDER_TIMEOUT
) -> tuple[str, list[list[float]], dict]:
    """Embed texts with the hosted provider.

    Returns the resolved model, one L2-normalised vector per text, and the raw
    response (for cost and diagnostics). Used by the tool and by search queries,
    so documents and queries share one definition of a vector.
    """
    response = OpenRouterClient(api_key, API_BASE, timeout).post(
        "embeddings", {"model": model, "input": texts}
    )
    result_model, vectors = _validate_response(response, model, len(texts))
    return result_model, [_normalize(vector) for vector in vectors], response


def embed_sources(
    attributes: Mapping[str, Sequence[str]], outputs: Mapping[str, object]
) -> list[dict[str, str]]:
    """Return the text sources embed reads: attributes, then earlier outputs."""
    sources = []
    for name in ("title", "notes", "url"):
        for value in attributes.get(name, ()):
            text = str(value).strip()
            if text:
                sources.append({"source": f"attr:{name}", "text": text})

    for name in sorted(outputs):
        text = _output_text(outputs[name])
        if len(text.split()) >= MIN_DERIVED_TEXT_WORDS:
            sources.append({"source": f"output:{name}", "text": text})
    return sources


def _output_text(result: object) -> str:
    parts: list[str] = []

    def collect(value: object, key: str | None = None) -> None:
        if key == "blobs":
            return
        if isinstance(value, str):
            text = value.strip()
            if text:
                parts.append(text)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            for child_key, child_value in value.items():
                collect(child_value, child_key)

    collect(result)
    return "\n".join(dict.fromkeys(parts))


def _chunks(
    sources: list[dict[str, str]], chunk_chars: int, overlap: int
) -> list[dict[str, object]]:
    chunks = []
    for source in sources:
        text = source["text"]
        start = 0
        while start < len(text):
            end = min(len(text), start + chunk_chars)
            chunk_text = text[start:end]
            source_name = source["source"]
            digest = hashlib.sha256(
                f"{source_name}\0{start}\0{end}\0{chunk_text}".encode()
            ).hexdigest()
            chunks.append(
                {
                    "id": digest,
                    "source": source_name,
                    "start": start,
                    "end": end,
                    "text": chunk_text,
                }
            )
            if end == len(text):
                break
            start = end - overlap
    return chunks


def _validate_response(
    response: object, requested_model: str, chunk_count: int
) -> tuple[str, list[list[float]]]:
    if not isinstance(response, dict):
        raise ValueError("provider returned invalid embeddings")
    result_model = response.get("model")
    if not isinstance(result_model, str) or not result_model:
        raise ValueError("provider returned no embedding model")
    canonical_requested = requested_model.rsplit("/", 1)[-1]
    if result_model != requested_model and result_model != canonical_requested:
        raise ValueError("provider response model differs from requested model")

    data = response.get("data")
    if not isinstance(data, list) or len(data) != chunk_count:
        raise ValueError("provider returned the wrong embedding count")

    vectors = []
    dimension = None
    for expected_index, item in enumerate(data):
        index = item.get("index") if isinstance(item, dict) else None
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index != expected_index
        ):
            raise ValueError("provider returned invalid embedding indexes")
        embedding = item.get("embedding")
        if not isinstance(embedding, list) or not embedding:
            raise ValueError("provider returned invalid embedding vectors")
        if len(embedding) > MAX_DIMENSION:
            raise ValueError("embedding dimension exceeds limit")
        if dimension is None:
            dimension = len(embedding)
        elif len(embedding) != dimension:
            raise ValueError("provider returned inconsistent embedding dimensions")
        vector = []
        for value in embedding:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("provider returned an invalid embedding value")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("provider returned a non-finite embedding value")
            vector.append(number)
        vectors.append(vector)
    return result_model, vectors


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


EMBED = Tool(
    name="embed",
    version="1",
    description=(
        "Embed record attributes and text from earlier tools for vector search. "
        "Choose embed last, after earlier tools that produced searchable text."
    ),
    options=Options,
    run=embed,
    dependencies=("trove-provider-openrouter",),
    requires_content=False,
)
