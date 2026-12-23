"""Persistence for pairing: signature index, confirmed links, coverage.

Mixed into Store, which owns the connection and the revision tables.
"""
from __future__ import annotations

import json
import time
import uuid

from ..workbench.pairing import placed_records


class Conflict(ValueError):
    """A request conflicts with the current incident revision."""


class Links:
    SCHEMA = """
        CREATE TABLE IF NOT EXISTS signatures (
            incident_id TEXT NOT NULL, number INTEGER NOT NULL, line_id TEXT NOT NULL,
            records TEXT NOT NULL, PRIMARY KEY(incident_id, line_id));
        CREATE INDEX IF NOT EXISTS signature_line ON signatures(line_id);
        CREATE TABLE IF NOT EXISTS links (
            source_id TEXT PRIMARY KEY, target_id TEXT NOT NULL, prefix TEXT NOT NULL,
            at REAL NOT NULL, evidence TEXT NOT NULL);
    """

    @staticmethod
    def _not_merged(db, incident_id):
        link = db.execute("SELECT target_id FROM links WHERE source_id=?", (incident_id,)).fetchone()
        if link:
            raise Conflict(f"This incident was paired into {link[0]}. Work there, or separate them first.")

    @staticmethod
    def _index(db, job, bundle):
        db.execute("DELETE FROM signatures WHERE incident_id=?", (job["incident_id"],))
        by_line = {}
        for record in placed_records(bundle, job["metadata"])[0]:
            by_line.setdefault(record["line_id"], []).append(record)
        db.executemany("INSERT INTO signatures VALUES (?,?,?,?)",
                       [(job["incident_id"], job["number"], line, json.dumps(records))
                        for line, records in by_line.items()])

    def signatures(self, line_id):
        """incident id -> placed records on this line, latest settled revisions only."""
        with self.connect() as db:
            return {r["incident_id"]: json.loads(r["records"]) for r in db.execute("""
                SELECT s.incident_id, s.records FROM signatures s
                JOIN revisions r ON r.incident_id=s.incident_id AND r.number=s.number
                WHERE s.line_id=? AND r.state IN ('needs_review','completed','attention')
                  AND r.number=(SELECT MAX(number) FROM revisions WHERE incident_id=s.incident_id)
                  AND s.incident_id NOT IN (SELECT source_id FROM links)""", (line_id,))}

    def merged_into(self, incident_id):
        with self.connect() as db:
            row = db.execute("SELECT target_id FROM links WHERE source_id=?", (incident_id,)).fetchone()
            return row[0] if row else None

    def merged_from(self, incident_id):
        with self.connect() as db:
            return [{**dict(r), "evidence": json.loads(r["evidence"])} for r in db.execute(
                """SELECT l.source_id, l.at, l.evidence, i.name FROM links l
                   JOIN incidents i ON i.id=l.source_id WHERE l.target_id=? ORDER BY l.at""", (incident_id,))]

    @staticmethod
    def _revise(db, row, files, metadata, message):
        """Append a revision to `row`, refusing if anything moved since it was read."""
        now, number = time.time(), row["number"] + 1
        current = db.execute("SELECT number,state FROM revisions WHERE incident_id=? ORDER BY number DESC LIMIT 1",
                             (row["incident_id"],)).fetchone()
        if current["number"] != row["number"] or current["state"] in ("queued", "running"):
            raise Conflict("This incident changed. Refresh and try again.")
        db.execute("""INSERT INTO revisions
            (incident_id,number,fingerprint,state,stage,metadata,files,created,updated)
            VALUES (?,?,?,'queued','inspect',?,?,?,?)""",
            (row["incident_id"], number, uuid.uuid4().hex, json.dumps(metadata), json.dumps(files), now, now))
        db.execute("INSERT INTO activity(incident_id,revision,at,message) VALUES (?,?,?,?)",
                   (row["incident_id"], number, now, message))
        return {"incident_id": row["incident_id"], "revision": number, "state": "queued"}

    def link(self, row, other, prefix, files, metadata, evidence):
        """Add another incident's files to this one. The other keeps its revisions."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._not_merged(db, row["incident_id"])
            self._not_merged(db, other["incident_id"])
            latest = db.execute("SELECT number,state FROM revisions WHERE incident_id=? ORDER BY number DESC LIMIT 1",
                                (other["incident_id"],)).fetchone()
            if latest["number"] != other["number"] or latest["state"] in ("queued", "running"):
                raise Conflict("The other incident changed. Refresh and try again.")
            out = self._revise(db, row, files, metadata,
                               f"Operator paired {other['name']} ({other['incident_id'][:8]}); "
                               f"electrical evidence {evidence['verdict']}")
            db.execute("INSERT INTO links VALUES (?,?,?,?,?)",
                       (other["incident_id"], row["incident_id"], prefix, time.time(), json.dumps(evidence)))
            db.execute("INSERT INTO activity(incident_id,revision,at,message) VALUES (?,?,?,?)",
                       (other["incident_id"], other["number"], time.time(),
                        f"Records paired into {row['name']} ({row['incident_id'][:8]})"))
            return out

    def unlink(self, row, source_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._not_merged(db, row["incident_id"])
            link = db.execute("SELECT * FROM links WHERE source_id=? AND target_id=?",
                              (source_id, row["incident_id"])).fetchone()
            if not link:
                raise KeyError(source_id)
            keep = [f for f in row["files"] if not f["name"].startswith(link["prefix"])]
            metadata = {**row["metadata"], "auto_analyse": False, "assignments": {
                k: v for k, v in row["metadata"].get("assignments", {}).items()
                if not k.startswith(link["prefix"])}}
            db.execute("DELETE FROM links WHERE source_id=?", (source_id,))
            db.execute("INSERT INTO activity(incident_id,revision,at,message) VALUES (?,?,?,?)",
                       (source_id, None, time.time(), f"Separated from {row['name']}"))
            return self._revise(db, row, keep, metadata, f"Operator separated incident {source_id[:8]}")

    def coverage(self):
        """Section 5.2's headline KPI, over analysed incidents that were not merged away."""
        with self.connect() as db:
            row = db.execute("""SELECT COUNT(*) AS analysed,
                COALESCE(SUM(json_extract(result,'$.used.S') IS NOT NULL
                             AND json_extract(result,'$.used.R') IS NOT NULL),0) AS two_ended
                FROM revisions r WHERE result IS NOT NULL
                  AND number=(SELECT MAX(number) FROM revisions WHERE incident_id=r.incident_id)
                  AND incident_id NOT IN (SELECT source_id FROM links)""").fetchone()
            return dict(row)
