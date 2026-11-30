"""Suggests a standard name for each diagnosis phrase, for a person to review.

Writes a CSV with PetBERT's three closest standard names per phrase and a blank
approved_standard_name column. Nothing here decides a match: in testing PetBERT scored
"Overactive thyroid" and "Underactive thyroid" as near-identical, so only rows a
reviewer fills in belong in the app's alias table (AryaPet-MVP's diagnosis_aliases.dart).

Runs on a laptop and needs about 1GB of memory. torch and transformers are deliberately
not in pyproject.toml, so install them in a separate environment:

    python3.12 -m venv /tmp/aliases && /tmp/aliases/bin/pip install torch transformers
    /tmp/aliases/bin/python eval/tools/suggest_diagnosis_aliases.py \
        --phrases eval/private/diagnoses.txt --standard-names names.txt --out review.csv

Both input files hold one entry per line. Real diagnoses belong in eval/private/.
"""

import argparse
import csv
from pathlib import Path

MODEL = "SAVSNET/PetBERT"
# Pinned so suggestions are reproducible and the licence reviewed still applies.
REVISION = "d51038dd9828abbcef1469c3c7753b53c57f5001"
SUGGESTIONS = 3


def read_lines(path: Path) -> list[str]:
    """Non-blank lines, first spelling kept when only case or spacing differs."""
    seen: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = " ".join(line.split())
        if text:
            seen.setdefault(text.lower(), text)
    return list(seen.values())


def load_embedder(cache_dir: str | None):
    import torch
    from transformers import AutoModel, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=REVISION, cache_dir=cache_dir)
    # safetensors only: the repo's other weight files are pickles, which run code on load.
    model = AutoModel.from_pretrained(MODEL, revision=REVISION, cache_dir=cache_dir, use_safetensors=True)
    model.eval()

    def embed(text: str) -> list[float]:
        batch = tokenizer(text, return_tensors="pt", truncation=True, max_length=64)
        with torch.no_grad():
            hidden = model(**batch).last_hidden_state
        mask = batch["attention_mask"].unsqueeze(-1).float()
        vector = (hidden * mask).sum(1) / mask.sum(1)
        return torch.nn.functional.normalize(vector, dim=1)[0].tolist()

    return embed


def suggest(phrases: list[str], names: list[str], embed) -> list[dict[str, str]]:
    name_vectors = [(name, embed(name)) for name in names]
    rows = []
    for phrase in phrases:
        vector = embed(phrase)
        scored = sorted(
            ((sum(a * b for a, b in zip(vector, other, strict=True)), name) for name, other in name_vectors),
            reverse=True,
        )
        row = {"phrase": phrase}
        for rank, (score, name) in enumerate(scored[:SUGGESTIONS], start=1):
            row[f"suggestion_{rank}"] = name
            row[f"score_{rank}"] = f"{score:.3f}"
        row["approved_standard_name"] = ""
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--phrases", type=Path, required=True)
    parser.add_argument("--standard-names", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache-dir", help="where to keep the downloaded model (413MB)")
    args = parser.parse_args()

    names = read_lines(args.standard_names)
    known = {name.lower() for name in names}
    phrases = [phrase for phrase in read_lines(args.phrases) if phrase.lower() not in known]

    rows = suggest(phrases, names, load_embedder(args.cache_dir))

    fields = ["phrase"]
    for rank in range(1, SUGGESTIONS + 1):
        fields += [f"suggestion_{rank}", f"score_{rank}"]
    fields.append("approved_standard_name")
    with args.out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} phrases to review in {args.out}")


if __name__ == "__main__":
    main()
