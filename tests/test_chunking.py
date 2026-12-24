import pytest

from app.rag.chunking import chunk_text

TEXT = "\n\n".join(f"Paragraph {i}. " + ("word " * 60) for i in range(8))


def test_recursive_respects_size_and_prefers_paragraph_boundaries():
    chunks = chunk_text(TEXT, "recursive", size=400, overlap=50)
    assert len(chunks) > 1
    assert all(len(c) <= 400 for c in chunks)
    assert chunks[0].startswith("Paragraph 0")


def test_fixed_chunks_have_overlap():
    text = "abcdefghij" * 50
    chunks = chunk_text(text, "fixed", size=100, overlap=20)
    assert all(len(c) <= 100 for c in chunks)
    assert chunks[0][-20:] == chunks[1][:20]


def test_empty_and_bad_params():
    assert chunk_text("   ", "recursive") == []
    with pytest.raises(ValueError):
        chunk_text("hello", "recursive", size=10, overlap=10)
    with pytest.raises(ValueError):
        chunk_text("hello", "magic")
