"""Pairing proposals over the store, and the operator's decision on them."""
from __future__ import annotations

import time
from pathlib import Path

from pydantic import BaseModel, Field

from ..registry.loader import load_line
from ..workbench.pairing import group, placed_records
from .store import Conflict, Store
from .worker import registry_entries

SETTLED = ("needs_review", "completed", "attention")


class PairRequest(BaseModel):
    revision: int = Field(ge=1)
    other_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    other_revision: int = Field(ge=1)
    # Required when the evidence neither supports nor rejects the pair.
    accept_undetermined: bool = False


class Pairing:
    def __init__(self, store: Store, registry):
        self.store, self.registry = store, Path(registry)

    def _line(self, line_id):
        paths = [x["path"] for x in registry_entries(self.registry) if x["id"] == line_id]
        return load_line(paths[0]) if len(paths) == 1 else None

    def proposal(self, identity):
        row = self.store.get(identity)
        if not row:
            raise KeyError(identity)
        out = {"incident_id": identity, "revision": row["number"], "status": "none", "reason": "",
               "candidates": [], "records": [], "unplaced": [], "rejected": 0,
               "merged_into": self.store.merged_into(identity), "merged_from": self.store.merged_from(identity)}
        if out["merged_into"]:
            out["reason"] = "This incident's records were added to another incident."
            return out
        if row["state"] not in SETTLED or not row["bundle"]:
            out["reason"] = "Pairing starts once the records have been inspected."
            return out
        placed, out["unplaced"] = placed_records(row["bundle"], row["metadata"])
        out["records"] = [{k: r[k] for k in ("name", "line_id", "end", "basis")} for r in placed]
        lines = {r["line_id"] for r in placed}
        if len(lines) != 1:
            out["status"] = "not assessable"
            out["reason"] = ("Records here are placed on different lines; resolve that first." if lines else
                             "No record here has a known line and end together with a usable fault.")
            return out
        line_id = lines.pop()
        line = self._line(line_id)
        if line is None:
            out["status"] = "not assessable"
            out["reason"] = f"{line_id} does not resolve to exactly one registry definition."
            return out
        out.update(group(identity, {**self.store.signatures(line_id), identity: placed}, line))
        out["ends"] = sorted({r["end"] for r in placed})
        for c in out["candidates"]:
            other = self.store.get(c["incident_id"])
            c.update(name=other["name"], revision=other["number"])
        out["reason"] = {
            "none": "No other incident on this line fits these records electrically.",
            "unique": "The records fit one event. Confirm before they are analysed together.",
            "ambiguous": "More than one grouping fits. Nothing is preferred; compare the evidence.",
        }[out["status"]]
        return out

    def confirm(self, identity, body: PairRequest):
        plan = self.proposal(identity)
        if plan["revision"] != body.revision:
            raise Conflict("This incident changed. Refresh before pairing.")
        match = next((c for c in plan["candidates"] if c["incident_id"] == body.other_id), None)
        if match is None:
            raise ValueError("The evidence does not support this pair, so it was not made. "
                             "To combine the records anyway, attach the files to this incident.")
        if match["revision"] != body.other_revision:
            raise Conflict("The other incident changed. Refresh before pairing.")
        if match["verdict"] != "consistent" and not body.accept_undetermined:
            raise ValueError("The evidence is undetermined; accept that explicitly to pair these incidents.")
        row, other = self.store.get(identity), self.store.get(body.other_id)
        prefix = f"paired-{body.other_id[:8]}/"
        moved = [{**f, "name": prefix + f["name"]} for f in other["files"]]
        if any(len(f["name"]) > 220 for f in moved):
            raise ValueError("A file path in the other incident is too long to combine.")
        old, extra = row["metadata"], other["metadata"]
        lines = {r["line_id"] for r in plan["records"]}
        metadata = {"line_id": old.get("line_id") or lines.pop(), "auto_analyse": False,
                    "assignments": {**old.get("assignments", {}),
                                    **{prefix + n: v for n, v in extra.get("assignments", {}).items()}}}
        # Two primaries at one end is an operator decision, so none is made here.
        taken = {v["end"] for v in old.get("assignments", {}).values() if v["role"] == "primary"}
        for name in list(metadata["assignments"]):
            value = metadata["assignments"][name]
            if name.startswith(prefix) and value["role"] == "primary" and value["end"] in taken:
                metadata["assignments"][name] = {**value, "role": "corroborating"}
        evidence = {"verdict": match["verdict"], "status": plan["status"], "checks": match["checks"],
                    "accepted_undetermined": body.accept_undetermined}
        return self.store.link(row, other, prefix, row["files"] + moved, metadata, evidence)

    def undo(self, identity, revision, source_id):
        row = self.store.get(identity)
        if not row:
            raise KeyError(identity)
        if row["number"] != revision:
            raise Conflict("This incident changed. Refresh before separating it.")
        return self.store.unlink(row, source_id)


def install_pairing(app, store, registry):
    service = Pairing(store, registry)
    app.state.pairing = service

    @app.get('/api/incidents/{incident_id}/pairing')
    def proposal(incident_id: str):
        started = time.perf_counter()
        out = service.proposal(incident_id)
        out['elapsed_ms'] = round((time.perf_counter() - started) * 1000, 1)
        return out

    @app.post('/api/incidents/{incident_id}/pairing', status_code=202)
    def confirm(incident_id: str, body: PairRequest):
        return service.confirm(incident_id, body)

    @app.delete('/api/incidents/{incident_id}/pairing/{source_id}', status_code=202)
    def undo(incident_id: str, source_id: str, revision: int):
        return service.undo(incident_id, revision, source_id)
