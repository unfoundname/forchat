import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_frontend import main  # noqa: E402

if __name__ == "__main__":
    main(sys.argv[1], Path(__file__).resolve().parent / "seed")
