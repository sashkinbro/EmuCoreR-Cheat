#!/usr/bin/env python3
"""Reproducible link-only batches from DuckStation chtdb revisions and forks.

chtdb cheat data is copyright its original authors, so these files are never
mirrored: each accepted file is linked through its immutable pinned raw URL
and recorded in ``audits/<batch>.json`` with its size and SHA-256.

A whole file is accepted only when
- its name is ``SERIAL.cht`` or ``SERIAL_HASH.cht`` and the serial is in the
  redump PlayStation DAT pinned below;
- every line is parsed by the catalog parser (no ``??`` selector templates,
  no assembly bodies) and every code uses an instruction the EmuCoreR core
  supports, with RAM addresses inside the 2 MiB main RAM;
- it does not depend on emulator setting overrides (``Override*``/``Force*``)
  that the app does not apply;
- every block brings codes that no other catalog pack for that serial has, and
  the file is not a >= 90 percent Jaccard look-alike of such a pack.
An older chtdb-family copy of the same file (same path, same single serial)
whose codes are all contained in the accepted file is withdrawn as
superseded. Files whose bytes equal an already linked file are skipped
(the audit keeps one record per content hash).

Usage:
    python scripts/curate_chtdb_batch.py --batch batch-012            # dry run
    python scripts/curate_chtdb_batch.py --batch batch-012 --write
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import urllib.parse
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from curate_libretro_batch import catalog_codes, fetch
from import_ps1_collection import AUTHOR_RE, parse_cheat_text

ROOT = Path(__file__).resolve().parents[1]
DAT_REVISION = "cfa993720857619c41e117863462e857fa3db9a9"
DAT_PATH = "metadat/redump/Sony - PlayStation.dat"
SERIAL_EVIDENCE_URL = (
    f"https://github.com/libretro/libretro-database/blob/{DAT_REVISION}/"
    "metadat/redump/Sony%20-%20PlayStation.dat"
)
FALLBACK_AUTHOR = "DuckStation CHTDB contributors / original code authors"
LICENSE = "Cheat data copyright the original authors; link-only"
CHTDB_FAMILY = ("duckstation/chtdb", "crashGG/ps1.chtdb")

# First byte of every instruction the EmuCoreR core (DuckStation cheats.h) accepts.
CORE_TYPES = {
    "00", "30", "80", "1F", "10", "11", "20", "21", "C1", "C0", "D5", "D6", "D4", "D0", "D1", "D2",
    "D3", "E0", "E1", "E2", "E3", "50", "C2", "53", "90", "A5", "A0", "A1", "A2", "A3", "A4", "60",
    "61", "A6", "A7", "F0", "F1", "F2", "F3", "F4", "F5", "31", "32", "81", "82", "91", "92", "D7",
    "C3", "C4", "C5", "C6", "51", "52",
}
ADDRESS_TYPES = {
    "80", "30", "10", "11", "20", "21", "D0", "D1", "D2", "D3", "E0", "E1", "E2", "E3", "31", "32",
    "81", "82", "90", "91", "92", "60", "61", "A0", "A1", "A2", "A3", "A6", "A7",
}
DATA_FOLLOWS = {"50": 1, "C2": 1, "53": 1}
OVERRIDE_RE = re.compile(r"^\s*(Override\w*|Force\w*|Enable8MBRAM|Disallow\w*)\s*=", re.M | re.I)
TYPE_RE = re.compile(r"^\s*Type\s*=\s*(\w+)", re.M | re.I)
NAME_RE = re.compile(r"^([A-Z]{4}-\d{5})(?:[_-]([0-9A-F]{16}))?\.cht$")

BATCHES: dict[str, dict[str, object]] = {
    "batch-012": {
        "description": "duckstation/chtdb files at a newer upstream revision",
        "archives": [
            {
                "sourceId": "chtdb",
                "repository": "duckstation/chtdb",
                "revision": "2927a622d03bbdbe9a677271462c29023c26cb95",
                "sourceName": "DuckStation Community Cheat Database",
                "prefixes": ["cheats/", "patches/"],
            },
        ],
    },
    "batch-013": {
        "description": "unmerged contributions in forks of duckstation/chtdb",
        "files": [
            # (source id, repository, pinned branch-tip commit, path, contributor).
            # Every cheats/ or patches/ file changed on a fork branch (all 45 forks of
            # duckstation/chtdb were checked) that upstream has not merged: files whose
            # path upstream later changed in a commit by the same contributor (merged
            # pull requests, newer versions) are left out, and only each contributor's
            # latest version of a path is listed.
            ("chtdb-fork-jsekellick", "JSekellick/chtdb", "f3fd06007fe882c6491a008b17298da4a85d8296", "cheats/SCPS-45014.cht", "Jared_S"),
            ("chtdb-fork-jsekellick", "JSekellick/chtdb", "f3fd06007fe882c6491a008b17298da4a85d8296", "cheats/SCPS-45015.cht", "Jared_S"),
            ("chtdb-fork-jsekellick", "JSekellick/chtdb", "f3fd06007fe882c6491a008b17298da4a85d8296", "cheats/SCPS-45016.cht", "Jared_S"),
            ("chtdb-fork-jsekellick", "JSekellick/chtdb", "f3fd06007fe882c6491a008b17298da4a85d8296", "cheats/SCPS-45017.cht", "Jared_S"),
            ("chtdb-fork-sapelain", "Sapelain/chtdb", "61fe114f3987414eb789b4bf705591f55b178f8f", "cheats/SLES-01734.cht", "Sapelain"),
            ("chtdb-fork-icelancers", "IceLancerS/chtdb", "0f7f64c68da156415c797fb4a9209c6cfccad642", "cheats/SLUS-00662.cht", "IceLancerS"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCES-02380.cht", "Blackbird88"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCES-12380.cht", "Blackbird88"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCPS-10116.cht", "Blackbird88"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCPS-10117_15C9C27ADCC5392D.cht", "Blackbird88"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCPS-10117_AF43A0F5B7E3BA22.cht", "Blackbird88"),
            ("chtdb-fork-mandude", "ManDude/chtdb", "f997ca321665a9e435df30e3402facf6e8c61c02", "patches/SCUS-94154.cht", "Alex"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCUS-94455_B421447B10306C8B.cht", "Blackbird88"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCUS-94488_6C4C043E1B0B34C6.cht", "Blackbird88"),
            ("chtdb-fork-blackbird88", "Blackbird88/chtdb", "2301e58139a8e0d55711ca8b9a2802d1ad5504a2", "patches/SCUS-94488_8B7E10FBEC3A5767.cht", "Blackbird88"),
            ("chtdb-fork-cor094", "cor094/chtdb", "2ab99d63efebe2c4aeb42f246ff29dba2668796a", "patches/SLUS-00329.cht", "cor094"),
            ("chtdb-fork-wawwefix", "WawWeFix/chtdb", "284fc734a12d39d750cdc05e1b2b01e4c5e999b5", "patches/SLUS-00684.cht", "WawWeFix"),
        ],
    },
}
FORK_SOURCE_NAMES: dict[str, str] = {
    source_id: f"DuckStation CHTDB fork by {repository.split('/')[0]}"
    for source_id, repository, *_ in BATCHES["batch-013"]["files"]
}


def norm(code: str) -> str:
    return re.sub(r"[\s:+-]+", " ", code.strip()).upper()


def redump_serials() -> dict[str, str]:
    body = fetch(
        f"https://raw.githubusercontent.com/libretro/libretro-database/{DAT_REVISION}/"
        + urllib.parse.quote(DAT_PATH)
    ).decode("utf-8")
    serials: dict[str, str] = {}
    for match in re.finditer(r'^game \(\s*\n\s*name "(.*?)"\s*\n(.*?)^\)', body, re.M | re.S):
        field = re.search(r'^\s*serial "(.*?)"', match.group(2), re.M)
        for serial in re.findall(r"[A-Z]{4}-\d{5}", (field.group(1) if field else "").upper()):
            serials.setdefault(serial, match.group(1))
    return serials


def code_problem(codes: list[str]) -> str | None:
    skip = 0
    for raw in codes:
        parts = re.split(r"[\s:+-]+", raw.strip())
        if len(parts) != 2 or len(parts[0]) != 8:
            return f"malformed {raw!r}"
        if skip:
            skip -= 1
            continue
        code_type = parts[0][:2].upper()
        if code_type not in CORE_TYPES:
            return f"code type {code_type}"
        if code_type in ADDRESS_TYPES and int(parts[0][2:], 16) >= 0x200000:
            return f"address {parts[0]}"
        skip = DATA_FOLLOWS.get(code_type, 0)
    return None


def file_problem(text: str, blocks) -> str | None:
    if OVERRIDE_RE.search(text):
        return "needs emulator setting overrides"
    for value in TYPE_RE.findall(text):
        if value.lower() != "gameshark":
            return f"Type = {value}"
    for title, codes in blocks:
        problem = code_problem(codes)
        if problem:
            return f"{title}: {problem}"
    return None


def clean_title(name: str) -> str:
    return re.sub(r"\s*\([^)]*\)", "", name).strip()


def archive_candidates(spec: dict[str, object]):
    repository, revision = str(spec["repository"]), str(spec["revision"])
    archive = zipfile.ZipFile(io.BytesIO(fetch(f"https://codeload.github.com/{repository}/zip/{revision}")))
    root = archive.namelist()[0].split("/", 1)[0] + "/"
    for member in sorted(archive.infolist(), key=lambda m: m.filename):
        relative = member.filename.removeprefix(root)
        if member.is_dir() or not relative.endswith(".cht"):
            continue
        if not any(relative.startswith(prefix) for prefix in spec["prefixes"]):
            continue
        yield (str(spec["sourceId"]), repository, revision, relative, None, archive.read(member))


def file_candidates(files):
    for source_id, repository, revision, path, contributor in files:
        encoded = urllib.parse.quote(path, safe="/")
        body = fetch(f"https://raw.githubusercontent.com/{repository}/{revision}/{encoded}")
        yield (source_id, repository, revision, path, contributor, body)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", required=True, choices=sorted(BATCHES))
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    batch = BATCHES[args.batch]

    catalog_path = ROOT / "cheats.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    entries: list[dict[str, object]] = catalog["entries"]
    titles = json.loads((ROOT / "scripts" / "ps1_titles.json").read_text(encoding="utf-8"))
    dat = redump_serials()
    known_hashes: set[str] = set()
    for audit_file in sorted((ROOT / "audits").glob("batch-*.json")):
        for record in json.loads(audit_file.read_text(encoding="utf-8"))["entries"]:
            known_hashes.add(str(record["sha256"]).upper())

    by_serial: dict[str, list[dict[str, object]]] = defaultdict(list)
    for entry in entries:
        for serial in entry.get("serials", []):
            by_serial[serial].append(entry)
    code_cache: dict[str, set[str]] = {}

    def codes_of(entry: dict[str, object]) -> set[str]:
        url = str(entry["downloadUrl"])
        if url not in code_cache:
            code_cache[url] = catalog_codes(entry)
        return code_cache[url]

    candidates = []
    for spec in batch.get("archives", []):
        candidates.extend(archive_candidates(spec))
    candidates.extend(file_candidates(batch.get("files", [])))

    new_entries: list[dict[str, object]] = []
    records: list[dict[str, object]] = []
    withdrawn: list[dict[str, object]] = []
    withdrawn_ids: set[str] = set()
    skipped: dict[str, int] = defaultdict(int)
    batch_by_digest: dict[str, tuple[dict[str, object], dict[str, object]]] = {}
    for source_id, repository, revision, path, contributor, body in candidates:
        name = path.rsplit("/", 1)[-1]
        match = NAME_RE.fullmatch(name)
        if not match:
            skipped["file name is not a serial"] += 1
            continue
        serial, disc_hash = match.group(1), match.group(2)
        if serial not in dat:
            skipped["serial not in redump DAT"] += 1
            continue
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            skipped["not UTF-8"] += 1
            continue
        parsed = parse_cheat_text(text)
        if parsed is None:
            skipped["lines the catalog parser rejects (selector templates, assembly)"] += 1
            continue
        blocks = parsed["blocks"]
        problem = file_problem(text, blocks)
        if problem:
            key = "setting overrides" if problem.startswith("needs") else "unsupported code type or address"
            skipped[key] += 1
            continue
        digest = hashlib.sha256(body).hexdigest().upper()
        if digest in batch_by_digest:
            entry, record = batch_by_digest[digest]
            if serial not in entry["serials"] and not by_serial.get(serial):
                # Identical file for another disc or release of the same game.
                entry["serials"].append(serial)
                entry["description"] = str(entry["description"]).replace("for this serial", "for these discs")
                record["serials"].append(serial)
                record["codeEvidenceNotes"] += f" Identical file {path} lists {serial} ({dat[serial]})."
                by_serial[serial].append(entry)
                print(f"    + {serial} {path} (identical file)")
                continue
        if digest in known_hashes:
            skipped["same bytes already linked"] += 1
            continue
        codes = {norm(code) for _, block_codes in blocks for code in block_codes}
        same_serial = [e for e in by_serial.get(serial, []) if e["id"] not in withdrawn_ids]
        if codes <= set().union(*(codes_of(e) for e in same_serial)) if same_serial else False:
            skipped["all codes already in the catalog"] += 1
            continue
        supersede = [
            e for e in same_serial
            if str(e["downloadUrl"]).endswith("/" + path)
            and any(f"githubusercontent.com/{family}/" in str(e["downloadUrl"]) for family in CHTDB_FAMILY)
            and e.get("serials") == [serial]
            and codes_of(e) <= codes
        ]
        others = [e for e in same_serial if e not in supersede]
        existing = set().union(*(codes_of(e) for e in others)) if others else set()
        if any({norm(c) for c in block_codes} <= existing for _, block_codes in blocks):
            skipped["some blocks already in other packs"] += 1
            continue
        if any(len(codes & codes_of(e)) / len(codes | codes_of(e)) >= 0.9 for e in others):
            skipped["look-alike of another pack"] += 1
            continue

        title = str(others[0]["title"]) if others else (
            str(supersede[0]["title"]) if supersede else titles.get(serial.replace("-", ""), clean_title(dat[serial])))
        authors: list[str] = []
        for line in text.splitlines():
            author = AUTHOR_RE.fullmatch(line.strip())
            if author and author.group(1).strip() not in authors:
                authors.append(author.group(1).strip())
        if contributor and contributor not in authors:
            authors.append(contributor)
        if not authors:
            authors = [FALLBACK_AUTHOR]
        labels: list[str] = []
        for label, _ in blocks:
            if label not in labels:
                labels.append(label)
        encoded = urllib.parse.quote(path, safe="/")
        short = revision[:8]
        kind = "patches" if path.startswith("patches/") else "cheats"
        if supersede:
            origin = f"Newer copy of the chtdb {kind} file at {short}; replaces the older pinned copy."
        elif others:
            origin = f"chtdb {kind} file at {short}; every block adds codes the other packs for this serial lack."
        else:
            origin = f"chtdb {kind} file at {short}; the first pack for this serial."
        if source_id in FORK_SOURCE_NAMES:
            owner = repository.split("/")[0]
            origin = origin.replace(f"chtdb {kind} file at {short}",
                                    f"Unmerged {kind} file from {owner}'s chtdb fork ({short})", 1)
        if disc_hash:
            origin += f" For the disc revision DuckStation identifies by hash {disc_hash}."
        description = f"{', '.join(labels[:3])}. {origin}"
        entry_id = f"{source_id}-{short}-" + re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")
        source_name = FORK_SOURCE_NAMES.get(source_id, "DuckStation Community Cheat Database")
        new_entry = {
            "id": entry_id,
            "title": title,
            "serials": [serial],
            "authors": authors,
            "description": description,
            "downloadUrl": f"https://raw.githubusercontent.com/{repository}/{revision}/{encoded}",
            "sourceUrl": f"https://github.com/{repository}/blob/{revision}/{encoded}",
            "sourceName": source_name,
            "license": LICENSE,
            "blockCount": len(labels),
        }
        new_entries.append(new_entry)
        records.append({
            "kind": "external",
            "path": path,
            "source": repository,
            "revision": revision,
            "sizeBytes": len(body),
            "sha256": digest,
            "serials": [serial],
            "blockCount": len(labels),
            "titleOverride": title,
            "serialEvidenceUrl": SERIAL_EVIDENCE_URL,
            "codeEvidenceUrl": new_entry["sourceUrl"],
            "codeEvidenceNotes": (
                "Whole unchanged upstream file. Strict checks: every line parsed by the catalog parser, "
                "only core-supported GameShark instructions with in-RAM addresses, no setting overrides; "
                "every block adds codes no other catalog pack for this serial has"
                + (f"; supersedes {', '.join(str(e['id']) for e in supersede)}" if supersede else "")
                + f". Serial verified in the redump DAT ({dat[serial]})."
            ),
        })
        known_hashes.add(digest)
        batch_by_digest[digest] = (new_entry, records[-1])
        for old in supersede:
            withdrawn_ids.add(str(old["id"]))
            withdrawn.append({
                "id": old["id"], "title": old["title"], "serials": old["serials"],
                "downloadUrl": old["downloadUrl"],
                "keptInstead": [{"serial": serial, "id": entry_id, "relation": "superseded"}],
            })
        by_serial[serial].append(new_entry)
        code_cache[str(new_entry["downloadUrl"])] = codes
        print(f"ADD {serial} {len(labels):4d} blocks {path} {title}"
              + (f" (supersedes {', '.join(str(e['id']) for e in supersede)})" if supersede else ""))

    for reason, count in sorted(skipped.items()):
        print(f"skip {count:5d} {reason}")
    print(f"{len(new_entries)} new entries, {len(withdrawn)} superseded")
    if not args.write or not new_entries:
        return

    known_ids = {str(e["id"]) for e in entries}
    for entry in new_entries:
        if entry["id"] in known_ids:
            raise SystemExit(f"duplicate id {entry['id']}")
    removed_urls = {str(w["downloadUrl"]) for w in withdrawn}
    entries[:] = [e for e in entries if str(e["id"]) not in withdrawn_ids]
    entries.extend(new_entries)
    entries.sort(key=lambda e: (str(e["title"]).casefold(), str(e["id"])))
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    catalog["generatedAt"] = now
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    audit = {"batchId": args.batch, "verifiedAt": now, "entries": records}
    (ROOT / "audits" / f"{args.batch}.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    if withdrawn:
        for audit_file in sorted((ROOT / "audits").glob("batch-*.json")):
            data = json.loads(audit_file.read_text(encoding="utf-8"))
            kept = [r for r in data["entries"]
                    if f"https://raw.githubusercontent.com/{r['source']}/{r['revision']}/"
                    + urllib.parse.quote(r["path"], safe="/") not in removed_urls]
            if len(kept) != len(data["entries"]):
                data["entries"] = kept
                audit_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8", newline="\n")
        withdrawal_path = ROOT / "audits" / "withdrawals" / f"{now[:10]}-superseded-{args.batch}.json"
        withdrawal_path.write_text(json.dumps({
            "withdrawnAt": now[:10],
            "reason": (
                f"Superseded by {args.batch}: a newer pinned copy of the same chtdb file (same path, same "
                "serial) contains every code of the withdrawn copy."
            ),
            "entries": withdrawn,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
