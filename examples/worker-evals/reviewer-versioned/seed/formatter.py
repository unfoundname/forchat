def normalize_label(raw: str) -> str:
    return " ".join(raw.split()).casefold()
