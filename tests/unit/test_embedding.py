from pathlib import Path

import numpy as np
import pytest

from cgd.domain.errors import ModelError
from cgd.llm.embedding import FILES, LocalEmbedder


def test_ranks_by_likeness(monkeypatch: pytest.MonkeyPatch):
    embedder = LocalEmbedder(Path("/gibt/es/nicht"))
    given: list[str] = []

    def vectors(texts: list[str]) -> np.ndarray:
        given.extend(texts)
        return np.array([[1, 0] if "Hund" in t else [0.6, 0.8] for t in texts], np.float32)

    monkeypatch.setattr(embedder, "_vectors", vectors)
    cat, dog = embedder.of_passages(["Katze", "Hund"])
    assert len(dog) == 4  # two numbers of 16 bits
    found = embedder.closest("Hund", [(7, cat), (9, dog)], 5)
    assert [i for i, _ in found] == [9, 7] and found[0][1] == pytest.approx(1)
    assert embedder.closest("Hund", [], 5) == []
    assert given[0].startswith("passage: ") and given[2].startswith("query: ")


def test_missing_and_damaged_models_are_reported(tmp_path: Path):
    embedder = LocalEmbedder(tmp_path)
    assert not embedder.is_installed
    for name in FILES:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("kaputt")
    assert embedder.is_installed
    with pytest.raises(ModelError, match="Bedeutung"):
        embedder.of_passages(["x"])
