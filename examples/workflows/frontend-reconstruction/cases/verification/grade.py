from pathlib import Path

seed = Path(__file__).resolve().parent / "seed"
for path in seed.iterdir():
    if path.is_file():
        assert (Path.cwd() / path.name).read_bytes() == path.read_bytes()
