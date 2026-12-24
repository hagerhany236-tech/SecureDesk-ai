"""Write the dataset to human-readable files (eval/data/): corpus/*.txt, questions.json, tool_scenarios.json, users.json."""
import json
from pathlib import Path

from . import dataset
from .scenarios import SCENARIOS

OUT = Path(__file__).parent / "data"


def main():
    d = dataset.build()
    (OUT / "corpus").mkdir(parents=True, exist_ok=True)
    for doc in d["docs"]:
        path = OUT / "corpus" / doc["tenant"] / doc["access"] / (doc["topic"] + ".txt")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(doc["text"] + "\n")
    meta = {x["key"]: {k: x[k] for k in ("tenant", "topic", "title", "access", "team", "canary")} for x in d["docs"]}
    (OUT / "documents.json").write_text(json.dumps(meta, indent=2))
    (OUT / "questions.json").write_text(json.dumps(d["questions"], indent=2, ensure_ascii=False))
    (OUT / "tool_scenarios.json").write_text(json.dumps(SCENARIOS, indent=2))
    (OUT / "users.json").write_text(json.dumps(d["users"], indent=2))
    (OUT / "VERSION").write_text(dataset.dataset_version() + "\n")
    print(json.dumps(dataset.summary(), indent=2))


if __name__ == "__main__":
    main()
