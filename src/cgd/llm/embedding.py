"""Turns texts into vectors for searching by meaning. Runs on the CPU, so the GPU stays free."""

import os
import threading
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

import numpy as np

from cgd.domain.errors import ModelError

# multilingual-e5-small by Microsoft (MIT licence), converted and reduced to 8 bits.
MODEL = "Xenova/multilingual-e5-small"
# A fixed version, so that the files cannot be exchanged unnoticed.
REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
FILES = ("tokenizer.json", "onnx/model_quantized.onnx")  # the large file marks it as complete
THREADS = 4
MAX_TOKENS = 512


class LocalEmbedder:
    """Implements the `Embedder` port. May be used from several threads."""

    name = f"{MODEL}@{REVISION[:8]}"

    def __init__(self, folder: Path):
        self._folder = folder
        self._lock = threading.Lock()
        self._loaded: tuple[Any, Any] | None = None

    @property
    def is_installed(self) -> bool:
        return (self._folder / FILES[-1]).is_file()

    def install(self) -> None:
        """Download the model. This is the only moment at which this uses the internet."""
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        hub: Any = import_module("huggingface_hub")
        try:
            for name in FILES:
                hub.hf_hub_download(MODEL, name, revision=REVISION, local_dir=self._folder)
        except Exception as e:  # the library passes on errors of several others
            raise ModelError(f"Das Modell für die Suche ließ sich nicht laden: {e}") from e

    def of_passages(self, texts: Sequence[str]) -> Sequence[bytes]:
        # The model was trained with these words in front.
        found = self._vectors([f"passage: {text}" for text in texts])
        return [bytes(vector.astype("<f2").tobytes()) for vector in found]

    def closest(
        self, query: str, vectors: Sequence[tuple[int, bytes]], limit: int
    ) -> Sequence[tuple[int, float]]:
        if not vectors:
            return []
        wanted = self._vectors([f"query: {query}"])[0]
        table = np.frombuffer(b"".join(v for _, v in vectors), "<f2").reshape(len(vectors), -1)
        likeness: Any = table.astype(np.float32) @ wanted
        best: list[int] = np.argsort(-likeness, kind="stable")[:limit].tolist()
        return [(vectors[i][0], float(likeness[i])) for i in best]

    def _vectors(self, texts: list[str]) -> Any:
        with self._lock:
            try:
                session, tokenizer = self._loaded = self._loaded or self._load()
                encoded = tokenizer.encode_batch(texts)
                ids = np.array([e.ids for e in encoded], np.int64)
                mask = np.array([e.attention_mask for e in encoded], np.int64)
                given = {
                    "input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)
                }  # fmt: skip
                expected = {i.name for i in session.get_inputs()}
                states = session.run(None, {k: v for k, v in given.items() if k in expected})[0]
            except Exception as e:  # damaged files, or no memory
                raise ModelError(f"Die Suche nach Bedeutung funktioniert nicht: {e}") from e
        mean = (states * mask[..., None]).sum(1) / mask.sum(1)[:, None]
        return mean / np.sqrt((mean * mean).sum(1))[:, None]

    def _load(self) -> tuple[Any, Any]:
        runtime: Any = import_module("onnxruntime")
        tokenizers: Any = import_module("tokenizers")
        tokenizer = tokenizers.Tokenizer.from_file(str(self._folder / FILES[0]))
        tokenizer.enable_truncation(MAX_TOKENS)
        tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        options = runtime.SessionOptions()
        options.intra_op_num_threads = THREADS
        options.enable_cpu_mem_arena = False  # would keep several hundred MB
        session = runtime.InferenceSession(
            str(self._folder / FILES[1]), options, providers=["CPUExecutionProvider"]
        )
        return session, tokenizer
