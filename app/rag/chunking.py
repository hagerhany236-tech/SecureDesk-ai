from langchain_text_splitters import RecursiveCharacterTextSplitter


def chunk_text(text: str, strategy: str = "recursive", size: int = 800, overlap: int = 100) -> list[str]:
    """Split text into chunks. `strategy` is switchable so experiment E2 can compare them."""
    text = text.strip()
    if not text:
        return []
    if overlap >= size:
        raise ValueError("chunk overlap must be smaller than chunk size")

    if strategy == "fixed":
        step = size - overlap
        chunks = [text[i : i + size] for i in range(0, len(text), step)]
    elif strategy == "recursive":
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=size,
            chunk_overlap=overlap,
            separators=["\n\n", "\n", ". ", " ", ""],
        )
        chunks = splitter.split_text(text)
    else:
        raise ValueError(f"Unknown chunk strategy '{strategy}'")
    return [c.strip() for c in chunks if c.strip()]
