"""Turns texts into vectors for searching by meaning. Runs on the CPU, so the GPU stays free."""

import os
import threading
from collections import OrderedDict
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

import numpy as np

from cgd.domain.errors import ModelError
from cgd.domain.passages import of_turn

# multilingual-e5-small by Microsoft (MIT licence), converted and reduced to 8 bits.
MODEL = "Xenova/multilingual-e5-small"
# A fixed version, so that the files cannot be exchanged unnoticed.
REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
FILES = ("tokenizer.json", "onnx/model_quantized.onnx")  # the large file marks it as complete
THREADS = 4
MAX_TOKENS = 512
REMEMBERED = 32  # questions, as the same one is asked again while the user types
# All vectors of this model point in a similar direction, so the likeness alone does not tell
# whether something fits. What everyday questions have in common is therefore taken away first.
EVERYDAY = (
    "Was ist die Hauptstadt von Frankreich?", "Schreib eine Einladung zum Grillfest",
    "Der Drucker druckt nicht", "Erzähl mir einen Witz", "Wie alt ist die Erde?",
    "Vergleiche zwei Handytarife", "Ein Lied für den Chor auswählen", "Meine Rechnung ist falsch",
    "Regeln beim Tischtennis", "Farbe für das Wohnzimmer", "Bewerbung als Koch",
    "Geschichte des Römischen Reichs", "Milch, Brot und Käse einkaufen",
    "Zug nach Hamburg verspätet", "Hausaufgaben in Mathematik", "Kopfschmerzen und Fieber",
    "Fotos vom Handy sichern", "Neue Schuhe kaufen", "Was kommt heute im Fernsehen?",
    "Umzug in eine andere Stadt",
)  # fmt: skip
# Measured with 26 made-up chats: 26 of 30 descriptions reach it with the right chat, and 2 of 20
# that fit no chat.
FITS = 0.2


class LocalEmbedder:
    """Implements the `Embedder` port. May be used from several threads."""

    name = f"{MODEL}@{REVISION[:8]}"

    def __init__(self, folder: Path):
        self._folder = folder
        self._lock = threading.Lock()
        self._loaded: tuple[Any, Any] | None = None
        self._centres: tuple[Any, Any] | None = None
        self._questions: OrderedDict[str, Any] = OrderedDict()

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
        wanted = self._question(query)
        table = np.frombuffer(b"".join(v for _, v in vectors), "<f2").reshape(len(vectors), -1)
        likeness: Any = table.astype(np.float32) @ wanted
        best: list[int] = np.argsort(-likeness, kind="stable")[:limit].tolist()
        return [(vectors[i][0], float(likeness[i])) for i in best]

    def fitting(
        self, query: str, vectors: Sequence[tuple[int, bytes]]
    ) -> Sequence[tuple[int, float]]:
        if not vectors:
            return []
        if self._centres is None:
            turns = [of_turn(question, "Gern.")[0].text for question in EVERYDAY]
            self._centres = (
                self._vectors([f"passage: {text}" for text in turns]).mean(0),
                self._vectors([f"query: {question}" for question in EVERYDAY]).mean(0),
            )
        of_passages, of_questions = self._centres
        wanted = self._question(query) - of_questions
        table = np.frombuffer(b"".join(v for _, v in vectors), "<f2").reshape(len(vectors), -1)
        rest: Any = table.astype(np.float32) - of_passages
        sizes: Any = np.sqrt((rest * rest).sum(1) * (wanted @ wanted)) + 1e-9
        likeness: Any = (rest @ wanted) / sizes
        best: list[int] = np.argsort(-likeness, kind="stable").tolist()
        return [(vectors[i][0], float(likeness[i])) for i in best if likeness[i] >= FITS]

    def _question(self, query: str) -> Any:
        found = self._questions.pop(query, None)
        if found is None:
            found = self._vectors([f"query: {query}"])[0]
        self._questions[query] = found
        while len(self._questions) > REMEMBERED:
            self._questions.popitem(last=False)
        return found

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
