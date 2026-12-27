"""Install the two optional Argos OPUS-MT models. Never download at query time."""
from hashlib import sha256
from pathlib import Path
import sys
from urllib.request import urlopen
from zipfile import ZipFile
from io import BytesIO

MODELS = {
    "zh_en": "62e7af5a3a48b530e47b7b3e5c78c2de79073ecd815750d2bf3ab35b4a67da2d",
    "en_zh": "433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab",
}


def install(cache=None):
    root = Path(__file__).resolve().parents[1] / "configs" / "translation"
    for lang, digest in MODELS.items():
        name = f"translate-{lang}-1_9"
        if cache:
            raw = (Path(cache) / f"{lang}.zip").read_bytes()
        else:
            with urlopen(f"https://argos-net.com/v1/{name}.argosmodel", timeout=120) as response:
                raw = response.read()
        if sha256(raw).hexdigest() != digest:
            raise ValueError(f"Unexpected archive for {name}")
        with ZipFile(BytesIO(raw)) as archive:
            for filename in ("README.md", "metadata.json", "sentencepiece.model",
                             "model/config.json", "model/shared_vocabulary.json", "model/model.bin"):
                target = root / lang / filename
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(archive.read(f"{name}/{filename}"))
        print(f"Installed {name}")


if __name__ == "__main__":
    install(*sys.argv[1:])
