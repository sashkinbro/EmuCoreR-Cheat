#!/usr/bin/env python3
"""Sweep every libretro PS1 cheat list for codes the catalog still lacks.

Batch 011 hand-picked 50 libretro-database lists; this sweep applies the same
rules to every ``cht/Sony - PlayStation`` file at the same pinned revision
(its PS1 lists and redump DAT are byte-identical at the newer cfa99372):

- the list's file name, minus the cheat-device tag, must name exactly one
  redump DAT game (an exact match, or a unique match once DAT language tags
  such as ``(En,Fr,De)`` are ignored); a name without a disc tag also covers
  every ``(Disc N)`` entry of that game. The DAT serials become the pack's
  serials; lists whose name matches no DAT game or several are skipped;
- whole ``cheatN`` blocks are kept only when complete, of supported GameShark
  code types with in-RAM addresses, and not already contained in the codes of
  the catalog packs for those serials (see curate_libretro_batch.py);
- the resulting pack is skipped if it is a >= 90 percent Jaccard look-alike
  of an existing pack for the same serials.

Kept blocks are mirrored under files/libretro-ps1/curated/ (CC-BY-SA-4.0)
with unchanged code text and order, appended to cheats.json and recorded in
audits/<batch>.json in the batch 011 format.

Usage:
    python scripts/curate_libretro_sweep.py --batch batch-014           # dry run
    python scripts/curate_libretro_sweep.py --batch batch-014 --write
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import urllib.parse
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from curate_libretro_batch import (
    AUTHORS, MIRROR_PREFIX, REVISION, SERIAL_EVIDENCE_URL, SOURCE_DIR, SOURCE_REPO,
    catalog_codes, curate, fetch, parse_source,
)

ROOT = Path(__file__).resolve().parents[1]
DAT_PATH = "metadat/redump/Sony - PlayStation.dat"
DEVICE_TAG = re.compile(
    r"\s*\((?:GameShark|Game Buster|Xploder|Action Replay|Pro Action Replay|Code Breaker|CodeBreaker|"
    r"GameShark Pro|Equalizer|Caetla|GoldFinger)[^)]*\)|\s*\(diff\)", re.I)
LANGUAGE_TAG = re.compile(r"\s*\((?:[A-Z][a-z])(?:,[A-Z][a-z])*\)")
DISC_TAG = re.compile(r"\s*\(Disc \d+\)")
REV_TAG = re.compile(r"\((Rev \d+|v\d[\d.]*)\)")

# Batches split the sweep by the kind of cheat device list for reviewable commits.
BATCHES = {
    "batch-014": {"label": "GameShark lists", "pattern": re.compile(r"\(GameShark[^)]*\)", re.I)},
    "batch-015": {"label": "Game Buster, Xploder and other device lists",
                  "pattern": re.compile(r"^(?!.*\(GameShark[^)]*\)).*$", re.I)},
}


def dat_games() -> dict[str, list[str]]:
    body = fetch(
        f"https://raw.githubusercontent.com/{SOURCE_REPO}/{REVISION}/" + urllib.parse.quote(DAT_PATH)
    ).decode("utf-8")
    games: dict[str, list[str]] = {}
    for match in re.finditer(r'^game \(\s*\n\s*name "(.*?)"\s*\n(.*?)^\)', body, re.M | re.S):
        field = re.search(r'^\s*serial "(.*?)"', match.group(2), re.M)
        serials = games.setdefault(match.group(1), [])
        for serial in re.findall(r"[A-Z]{4}-\d{5}", (field.group(1) if field else "").upper()):
            if serial not in serials:
                serials.append(serial)
    return games


def resolve(base: str, games: dict[str, list[str]], by_key: dict[str, list[str]]) -> tuple[list[str], str] | None:
    """Return (serials, evidence) for a list name, or None when unmatched or ambiguous."""
    if base in games:
        names = [base]
    else:
        names = by_key.get(LANGUAGE_TAG.sub("", base), [])
        if len(names) != 1:
            names = []
    if not names:
        discs = by_key.get("\0disc\0" + LANGUAGE_TAG.sub("", base), [])
        if not discs or len({LANGUAGE_TAG.sub("", DISC_TAG.sub("", n)) for n in discs}) != 1:
            return None
        names = sorted(discs)
    serials: list[str] = []
    for name in names:
        serials += [s for s in games[name] if s not in serials]
    return (serials, "; ".join(names)) if serials else None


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
    games = dat_games()
    by_key: dict[str, list[str]] = {}
    for name in games:
        key = LANGUAGE_TAG.sub("", name)
        by_key.setdefault(key, []).append(name)
        if DISC_TAG.search(name):
            by_key.setdefault("\0disc\0" + DISC_TAG.sub("", key), []).append(name)
    known_hashes = {
        str(record["sha256"]).upper()
        for audit_file in (ROOT / "audits").glob("batch-*.json")
        for record in json.loads(audit_file.read_text(encoding="utf-8"))["entries"]
    }

    archive = zipfile.ZipFile(io.BytesIO(fetch(f"https://codeload.github.com/{SOURCE_REPO}/zip/{REVISION}")))
    root = archive.namelist()[0].split("/", 1)[0] + "/"
    sources = sorted(
        (m.filename.removeprefix(root), m) for m in archive.infolist()
        if m.filename.removeprefix(root).startswith(SOURCE_DIR) and m.filename.endswith(".cht")
    )

    code_cache: dict[str, set[str]] = {}
    new_entries: list[dict[str, object]] = []
    audit_records: list[dict[str, object]] = []
    skipped: Counter[str] = Counter()
    for source_path, member in sources:
        source_file = source_path.removeprefix(SOURCE_DIR)
        if not batch["pattern"].search(source_file):
            continue
        base = DEVICE_TAG.sub("", source_file.removesuffix(".cht")).strip()
        resolved = resolve(base, games, by_key)
        if resolved is None:
            skipped["no unique redump DAT match"] += 1
            continue
        serials, dat_names = resolved
        body = archive.read(member)
        text = body.decode("utf-8", errors="replace")
        same_serial = [e for e in entries + new_entries if set(e.get("serials", [])) & set(serials)]
        existing: set[str] = set()
        for entry in same_serial:
            url = str(entry["downloadUrl"])
            if url not in code_cache:
                code_cache[url] = catalog_codes(entry)
            existing |= code_cache[url]
        kept, excluded = curate(parse_source(text), existing)
        if not kept:
            skipped["no novel complete supported blocks"] += 1
            continue
        codes = {pair for block in kept for pair in block["pairs"]}
        if any(len(codes & code_cache[str(e["downloadUrl"])]) / len(codes | code_cache[str(e["downloadUrl"])]) >= 0.9
               for e in same_serial if code_cache[str(e["downloadUrl"])]):
            skipped["look-alike of an existing pack"] += 1
            continue
        primary = serials[0]
        existing_titles = Counter(str(e["title"]) for e in same_serial)
        title = (existing_titles.most_common(1)[0][0] if existing_titles
                 else titles.get(primary.replace("-", "")) or re.sub(r"\s*\([^)]*\)", "", dat_names.split(";")[0]).strip())
        rev = REV_TAG.search(base)
        revision_note = rev.group(1) if rev else ""
        encoded = urllib.parse.quote(source_path, safe="/")
        source_url = f"https://github.com/{SOURCE_REPO}/blob/{REVISION}/{encoded}"
        lines = [
            f"# {title} ({', '.join(serials)})",
            f"# Source: {source_url}",
            f"# Authors: {', '.join(AUTHORS)}",
            "# License: CC-BY-SA-4.0; see LICENSES/CC-BY-SA-4.0.txt.",
            "# Adaptation: retain complete novel blocks; omit incomplete, unsupported and already cataloged blocks.",
            "# Code addresses, values and line order are unchanged.",
        ]
        if revision_note:
            lines.append(f"# The source lists these codes for the {revision_note} disc.")
        for block in kept:
            lines += ["", f"[{block['label']}]", *block["pairs"]]
        content = ("\n".join(lines) + "\n").encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        if digest.upper() in known_hashes:
            skipped["identical generated file"] += 1
            continue
        known_hashes.add(digest.upper())
        relative = f"files/libretro-ps1/curated/{primary}-{digest[:8]}.cht"
        sample = ", ".join(str(b["label"]) for b in kept[:3])
        rev_text = f" Codes target the {revision_note} disc." if revision_note else ""
        list_name = source_file.removesuffix(".cht")
        if len(same_serial) > 1:
            how = f"none of them in the other {len(same_serial)} catalog packs for this game"
        elif same_serial:
            how = "none of them in the other catalog pack for this game"
        else:
            how = "the first pack for this game"
        description = (
            f"{len(kept)} GameShark code{'s' if len(kept) > 1 else ''} from the libretro list \"{list_name}\" (synced from "
            f"GameHacking.org), {how}, e.g. {sample}.{rev_text}"
        )
        entry = {
            "id": f"libretro-ps1-novel-{primary.lower()}-{digest[:8]}",
            "title": title,
            "serials": serials,
            "authors": AUTHORS,
            "description": description,
            "downloadUrl": MIRROR_PREFIX + relative,
            "sourceUrl": source_url,
            "sourceName": "libretro PlayStation 1 Cheats",
            "license": "CC-BY-SA-4.0",
            "blockCount": len(kept),
        }
        new_entries.append(entry)
        code_cache[str(entry["downloadUrl"])] = codes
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
            "deduplicatedAgainstCatalogCommit": "catalog state before this batch, including earlier packs of the batch",
            "codeEvidenceNotes": (
                f"Serials come from the redump DAT entr{'ies' if ';' in dat_names else 'y'} {dat_names} matched to the "
                f"source file name (minus the cheat-device tag) at the same libretro-database revision.{rev_text} "
                "Upstream commit 0f7b60f9 synced these PS1 lists with GameHacking.org."
            ),
        })
        if args.write:
            target = ROOT / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    total_blocks = sum(int(e["blockCount"]) for e in new_entries)
    new_games = sum(1 for e in new_entries if "the first pack" in str(e["description"]))
    for reason, count in sorted(skipped.items()):
        print(f"skip {count:5d} {reason}")
    print(f"{len(new_entries)} new entries ({new_games} for games without a pack), {total_blocks} blocks, "
          f"{len({s for e in new_entries for s in e['serials']})} serials")
    if not args.write or not new_entries:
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
    audit = {"batchId": args.batch, "verifiedAt": now, "entries": audit_records}
    (ROOT / "audits" / f"{args.batch}.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
