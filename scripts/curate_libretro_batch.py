#!/usr/bin/env python3
"""Reproducible curated batch from a pinned libretro-database PS1 revision.

For each selected source file this script downloads the pinned raw file,
keeps whole ``cheatN`` blocks whose every address/value pair is complete and
uses a supported GameShark code type with an in-RAM address, and drops blocks
whose code set is already present in a catalog pack for the same serials,
near-duplicates (>= 95 percent Jaccard) of an earlier retained block, or
later blocks that reuse a label (the app merges blocks by label). Code text
and order are unchanged. The result is written as a titled-section ``.cht``
mirror under ``files/libretro-ps1/curated/``, appended to ``cheats.json`` and
recorded in ``audits/<batch>.json``.

Usage:
    python scripts/curate_libretro_batch.py            # dry run, print stats
    python scripts/curate_libretro_batch.py --write    # write files and catalog
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from import_ps1_collection import parse_cheat_text

ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPO = "libretro/libretro-database"
REVISION = "106034e10c8962575bd5522023f14ac5d5db412f"
SOURCE_DIR = "cht/Sony - PlayStation/"
BATCH_ID = "batch-011"
DEDUP_COMMIT = "e2c07adf54da9e27ea4b568e5ca62e71803e4b5a"
MIRROR_PREFIX = "https://raw.githubusercontent.com/sashkinbro/EmuCoreR-Cheat/main/"
SERIAL_EVIDENCE_URL = (
    f"https://github.com/{SOURCE_REPO}/blob/{REVISION}/"
    "metadat/redump/Sony%20-%20PlayStation.dat"
)
AUTHORS = ["libretro-database contributors", "GameHacking.org code contributors"]
CACHE = Path(tempfile.gettempdir()) / "emucorer-cheat-cache"

RAW = re.compile(r"^[0-9A-F]{8} [0-9A-F]{4}$")
ADDRESS_TYPES = {"80", "30", "10", "11", "20", "21", "D0", "D1", "D2", "D3", "E0", "E1", "E2", "E3"}
SUPPORTED_TYPES = ADDRESS_TYPES | {"50", "C0", "C1", "C2", "D4", "D5", "D6", "1F", "00"}

# (source file, exact serials from the redump DAT at REVISION, revision note)
SELECTION: list[tuple[str, list[str], str]] = [
    ("Final Fantasy Tactics (USA) (GameShark).cht", ["SCUS-94221"], ""),
    ("Final Fantasy IX (USA, Canada) (GameShark).cht", ["SLUS-01251", "SLUS-01295", "SLUS-01296", "SLUS-01297"], ""),
    ("Final Fantasy VII (USA) (GameShark).cht", ["SCUS-94163"], ""),
    ("Suikoden (USA) (Rev 1) (GameShark).cht", ["SLUS-00292"], "Rev 1"),
    ("Yu-Gi-Oh! Forbidden Memories (USA) (GameShark).cht", ["SLUS-01411"], ""),
    ("Yu-Gi-Oh! Forbidden Memories (Europe) (Game Buster).cht", ["SLES-03947"], ""),
    ("Legend of Legaia (USA) (GameShark).cht", ["SCUS-94254"], ""),
    ("Legend of Legaia (Europe) (Game Buster).cht", ["SCES-01752"], ""),
    ("Breath of Fire IV (USA) (GameShark).cht", ["SLUS-01324"], ""),
    ("Breath of Fire III (USA) (GameShark).cht", ["SLUS-00422"], ""),
    ("Worms Armageddon (USA) (GameShark).cht", ["SLUS-00888"], ""),
    ("Jade Cocoon - Story of the Tamamayu (USA) (GameShark).cht", ["SLUS-00854"], ""),
    ("Tony Hawk's Pro Skater 2 (USA) (GameShark).cht", ["SLUS-01066"], ""),
    ("Tony Hawk's Pro Skater 2 (Europe, Australia) (Game Buster).cht", ["SLES-02908"], ""),
    ("Tony Hawk's Pro Skater (USA) (GameShark).cht", ["SLUS-00860"], ""),
    ("Medal of Honor (USA) (GameShark).cht", ["SLUS-00974"], ""),
    ("Medal of Honor - Underground (USA) (GameShark).cht", ["SLUS-01270"], ""),
    ("Medal of Honor - Underground (Europe) (Game Buster).cht", ["SLES-03124"], ""),
    ("Castlevania - Symphony of the Night (USA) (GameShark).cht", ["SLUS-00067"], ""),
    ("Tenchu 2 - Birth of the Stealth Assassins (USA) (GameShark).cht", ["SLUS-00939"], ""),
    ("Tenchu 2 - Birth of the Stealth Assassins (Europe) (Game Buster).cht", ["SLES-02452"], ""),
    ("Vigilante 8 - 2nd Offense (USA) (GameShark).cht", ["SLUS-00868"], ""),
    ("Digimon World 3 (USA) (GameShark).cht", ["SLUS-01436"], ""),
    ("Star Wars - Episode I - Jedi Power Battles (USA) (GameShark).cht", ["SLUS-01046"], ""),
    ("Spyro the Dragon (USA) (GameShark).cht", ["SCUS-94228"], ""),
    ("Spyro 2 - Ripto's Rage! (USA) (GameShark).cht", ["SCUS-94425"], ""),
    ("Crash Bandicoot 2 - Cortex Strikes Back (USA) (GameShark).cht", ["SCUS-94154"], ""),
    ("Crash Bandicoot - Warped (USA) (GameShark).cht", ["SCUS-94244"], ""),
    ("Crash Bash (USA) (GameShark).cht", ["SCUS-94570"], ""),
    ("Vagrant Story (Europe) (Game Buster).cht", ["SLES-02754"], ""),
    ("Street Fighter Alpha 3 (USA) (GameShark).cht", ["SLUS-00821"], ""),
    ("Dino Crisis 2 (USA) (GameShark).cht", ["SLUS-01279"], ""),
    ("Resident Evil - Director's Cut (USA) (GameShark).cht", ["SLUS-00551"], ""),
    ("Twisted Metal 2 (USA) (GameShark).cht", ["SCUS-94306"], ""),
    ("Harvest Moon - Back to Nature (USA) (GameShark).cht", ["SLUS-01115"], ""),
    ("Wild Arms (USA) (GameShark).cht", ["SCUS-94608"], ""),
    ("Monster Rancher 2 (USA) (GameShark).cht", ["SLUS-00917"], ""),
    ("Monster Rancher (USA) (GameShark).cht", ["SLUS-00568"], ""),
    ("Croc - Legend of the Gobbos (USA) (GameShark).cht", ["SLUS-00530"], ""),
    ("Threads of Fate (USA, Canada) (GameShark).cht", ["SLUS-01019"], ""),
    ("Mega Man X6 (USA) (Rev 1) (GameShark).cht", ["SLUS-01395"], "Rev 1"),
    ("Ace Combat 3 - Electrosphere (USA) (GameShark).cht", ["SLUS-00972"], ""),
    ("Tekken 3 (USA) (GameShark).cht", ["SLUS-00402"], ""),
    ("Tekken 3 (Japan, Asia) (GameShark).cht", ["SLPS-01300", "SCPS-45213", "SCPS-45215"], ""),
    ("Mortal Kombat 4 (USA) (GameShark).cht", ["SLUS-00605"], ""),
    ("Grand Theft Auto 2 (USA) (GameShark).cht", ["SLUS-00789"], ""),
    ("Rayman 2 - The Great Escape (USA) (GameShark).cht", ["SLUS-01235"], ""),
    ("Ape Escape (USA) (GameShark).cht", ["SCUS-94423"], ""),
    ("Syphon Filter (USA) (Rev 1) (GameShark).cht", ["SCUS-94240"], "Rev 1"),
    ("Tomb Raider III - Adventures of Lara Croft (USA) (Rev 2) (GameShark).cht", ["SLUS-00691"], "Rev 2"),
]


def fetch(url: str) -> bytes:
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / hashlib.sha1(url.encode()).hexdigest()
    if cached.is_file():
        return cached.read_bytes()
    request = urllib.request.Request(url, headers={"User-Agent": "EmuCoreR-Catalog-Builder"})
    with urllib.request.urlopen(request, timeout=120) as response:
        body = response.read()
    cached.write_bytes(body)
    return body


def mirror_or_fetch(url: str) -> bytes:
    if url.startswith(MIRROR_PREFIX):
        return (ROOT / urllib.parse.unquote(url.removeprefix(MIRROR_PREFIX))).read_bytes()
    return fetch(url)


def catalog_codes(entry: dict[str, object]) -> set[str]:
    text = mirror_or_fetch(str(entry["downloadUrl"])).decode("utf-8-sig", errors="replace")
    parsed = parse_cheat_text(text)
    if parsed is None:
        return set()
    return {re.sub(r"\s+", " ", code.strip()).upper() for _, codes in parsed["blocks"] for code in codes}


def fix_label(value: str) -> str:
    value = " ".join(value.split())
    try:
        repaired = value.encode("latin-1").decode("utf-8")
        value = repaired
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return value.replace("[", "(").replace("]", ")")


def parse_source(text: str) -> list[dict[str, object]]:
    descs: dict[int, str] = {}
    codes: dict[int, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        match = re.fullmatch(r'cheat(\d+)_desc\s*=\s*"?(.*?)"?\s*', stripped, re.I)
        if match:
            descs[int(match.group(1))] = match.group(2).strip()
            continue
        match = re.fullmatch(r'cheat(\d+)_code\s*=\s*"?(.+?)"?\s*', stripped, re.I)
        if match:
            codes[int(match.group(1))] = match.group(2)
    blocks = []
    for index in sorted(set(descs) | set(codes)):
        tokens = [token.strip().upper() for token in codes.get(index, "").split("+") if token.strip()]
        complete = bool(tokens) and len(tokens) % 2 == 0
        pairs = []
        for position in range(0, len(tokens) - 1, 2):
            pair = f"{tokens[position]} {tokens[position + 1]}"
            if RAW.fullmatch(pair):
                pairs.append(pair)
            else:
                complete = False
        blocks.append({"index": index, "label": fix_label(descs.get(index, "")), "pairs": pairs,
                       "complete": complete and bool(pairs)})
    return blocks


def unsupported(pairs: list[str]) -> bool:
    skip = 0
    for pair in pairs:
        if skip:
            skip -= 1
            continue
        code_type = pair[:2]
        if code_type not in SUPPORTED_TYPES:
            return True
        if code_type in ADDRESS_TYPES and int(pair[2:8], 16) >= 0x200000:
            return True
        if code_type in {"50", "C2"}:
            skip = 1
    return False


def curate(blocks: list[dict[str, object]], existing: set[str]):
    kept: list[dict[str, object]] = []
    labels: set[str] = set()
    excluded: dict[str, list[int]] = {k: [] for k in ("incomplete", "unsupported", "existing", "duplicate", "ambiguousLabel")}
    for block in blocks:
        index = int(block["index"])
        pairs = list(block["pairs"])
        if not block["complete"] or not block["label"]:
            excluded["incomplete"].append(index)
            continue
        if unsupported(pairs):
            excluded["unsupported"].append(index)
            continue
        code_set = set(pairs)
        if code_set <= existing:
            excluded["existing"].append(index)
            continue
        if any(len(code_set & set(k["pairs"])) / len(code_set | set(k["pairs"])) >= 0.95 for k in kept):
            excluded["duplicate"].append(index)
            continue
        key = str(block["label"]).casefold()
        if key in labels:
            excluded["ambiguousLabel"].append(index)
            continue
        labels.add(key)
        kept.append(block)
    return kept, excluded


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    catalog_path = ROOT / "cheats.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    entries: list[dict[str, object]] = catalog["entries"]
    titles = json.loads((ROOT / "scripts" / "ps1_titles.json").read_text(encoding="utf-8"))
    code_cache: dict[str, set[str]] = {}
    new_entries: list[dict[str, object]] = []
    audit_records: list[dict[str, object]] = []
    for source_file, serials, revision_note in SELECTION:
        source_path = SOURCE_DIR + source_file
        encoded = urllib.parse.quote(source_path, safe="/")
        body = fetch(f"https://raw.githubusercontent.com/{SOURCE_REPO}/{REVISION}/{encoded}")
        text = body.decode("utf-8")
        existing: set[str] = set()
        same_serial = [e for e in entries if set(e.get("serials", [])) & set(serials)]
        for entry in same_serial:
            url = str(entry["downloadUrl"])
            if url not in code_cache:
                code_cache[url] = catalog_codes(entry)
            existing |= code_cache[url]
        kept, excluded = curate(parse_source(text), existing)
        if not kept:
            print(f"SKIP {source_file}: nothing novel")
            continue
        primary = serials[0]
        existing_titles = Counter(str(e["title"]) for e in same_serial)
        title = (existing_titles.most_common(1)[0][0] if existing_titles
                 else titles.get(primary.replace("-", ""), source_file.split(" (")[0]))
        lines = [
            f"# {title} ({', '.join(serials)})",
            f"# Source: https://github.com/{SOURCE_REPO}/blob/{REVISION}/{encoded}",
            f"# Authors: {', '.join(AUTHORS)}",
            "# License: CC-BY-SA-4.0; see LICENSES/CC-BY-SA-4.0.txt.",
            "# Adaptation: retain complete novel blocks; omit incomplete, unsupported and already cataloged blocks.",
            "# Code addresses, values and line order are unchanged.",
        ]
        if revision_note:
            lines.append(f"# The source lists these codes for the {revision_note} disc.")
        for block in kept:
            lines.append("")
            lines.append(f"[{block['label']}]")
            lines.extend(block["pairs"])
        content = ("\n".join(lines) + "\n").encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        relative = f"files/libretro-ps1/curated/{primary}-{digest[:8]}.cht"
        sample = ", ".join(str(b["label"]) for b in kept[:3])
        rev_text = f" Codes target the {revision_note} disc." if revision_note else ""
        description = (
            f"{len(kept)} extra GameShark codes not in other catalog packs for "
            f"{', '.join(serials)}, e.g. {sample}.{rev_text}"
        )
        entry_id = f"libretro-ps1-novel-{primary.lower()}-{digest[:8]}"
        new_entries.append({
            "id": entry_id,
            "title": title,
            "serials": serials,
            "authors": AUTHORS,
            "description": description,
            "downloadUrl": MIRROR_PREFIX + relative,
            "sourceUrl": f"https://github.com/{SOURCE_REPO}/blob/{REVISION}/{encoded}",
            "sourceName": "libretro PlayStation 1 Cheats",
            "license": "CC-BY-SA-4.0",
            "blockCount": len(kept),
        })
        audit_records.append({
            "kind": "generated",
            "path": relative,
            "source": SOURCE_REPO,
            "revision": REVISION,
            "sizeBytes": len(content),
            "sha256": digest.upper(),
            "serials": serials,
            "blockCount": len(kept),
            "titleOverride": title,
            "serialEvidenceUrl": SERIAL_EVIDENCE_URL,
            "sourcePath": source_path,
            "sourceSizeBytes": len(body),
            "sourceSha256": hashlib.sha256(body).hexdigest().upper(),
            "retainedSourceBlockIndices": [int(b["index"]) for b in kept],
            "excludedIncompleteSourceBlockIndices": excluded["incomplete"],
            "excludedUnsupportedSourceBlockIndices": excluded["unsupported"],
            "excludedExistingSourceBlockIndices": excluded["existing"],
            "excludedDuplicateSourceBlockIndices": excluded["duplicate"],
            "excludedAmbiguousLabelSourceBlockIndices": excluded["ambiguousLabel"],
            "license": "CC-BY-SA-4.0",
            "transformation": (
                "Keep whole source cheatN blocks only when every address/value pair is complete, "
                "uses a supported GameShark code type and, for RAM code types, an address below 0x200000. "
                "Omit a block when its code set is already contained in catalog codes for the target "
                "serials, when it is at least 95 percent Jaccard-equivalent to a retained block, or when "
                "it reuses a retained label. Preserve code text and order; render [Title] sections, "
                "collapse label whitespace, repair UTF-8-as-Latin1 labels, replace square brackets in "
                "labels with parentheses, and add source/author/license/adaptation comments."
            ),
            "deduplicatedAgainstCatalogCommit": DEDUP_COMMIT,
            "codeEvidenceNotes": (
                "Serials come from the redump DAT entry whose name matches the source file name "
                f"(minus the cheat-device tag) at the same libretro-database revision.{rev_text} "
                "Upstream commit 0f7b60f9 synced these PS1 lists with GameHacking.org."
            ),
        })
        print(f"{len(kept):5d} blocks {len(content):8d} B  {title} {serials}")
        if args.write:
            target = ROOT / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    print(f"{len(new_entries)} new entries")
    if not args.write:
        return
    known_ids = {str(e["id"]) for e in entries}
    for entry in new_entries:
        if entry["id"] in known_ids:
            raise SystemExit(f"duplicate id {entry['id']}")
    entries.extend(new_entries)
    entries.sort(key=lambda e: (str(e["title"]).casefold(), str(e["id"])))
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    catalog["generatedAt"] = now
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    audit = {"batchId": BATCH_ID, "verifiedAt": now, "entries": audit_records}
    (ROOT / "audits" / f"{BATCH_ID}.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
