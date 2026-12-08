"""Project candidate release contracts from the versioned integration events."""

import json
from pathlib import Path


def candidate_schemas(directory: Path) -> dict:
    def read(name):
        return json.loads((directory / f"nutrition-{name}-v1.schema.json").read_text(encoding="utf-8"))

    branches = []
    for event in ("analysis-completed", "portion-refinement-completed"):
        payload = read(event)["properties"]["payload"]
        for key in ("task_id", "capture_session_id", "meal_id", "result_version"):
            del payload["properties"][key]
            payload["required"].remove(key)
        branches.append(payload)
    return {"input": read("capture-ready"),
            "output": {"$schema": "https://json-schema.org/draft/2020-12/schema", "oneOf": branches}}
