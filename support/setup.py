"""One-time, streaming download. Inference itself has no network dependency."""

import hashlib
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "shop"
RUNTIME = ROOT / ".runtime"
MODEL = RUNTIME / "Qwen3-0.6B-Q8_0.gguf"
REVISION = "23749fefcc72300e3a2ad315e1317431b06b590a"
URL = f"https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/{REVISION}/{MODEL.name}"
SHA256 = "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031"


def valid(path: Path) -> bool:
    if not path.exists():
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == SHA256


def download():
    RUNTIME.mkdir(exist_ok=True)
    if not valid(MODEL):
        part = MODEL.with_suffix(".gguf.part")
        subprocess.run(
            ["curl", "-fL", "--retry", "3", "--connect-timeout", "20", "-o", str(part), URL],
            check=True,
        )
        if not valid(part):
            part.unlink()
            raise SystemExit("Ошибка SHA-256. Повторите загрузку.")
        part.replace(MODEL)
    print(f"{MODEL.name} OK")


if __name__ == "__main__":
    download()
