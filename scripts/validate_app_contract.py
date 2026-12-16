#!/usr/bin/env python3
"""Check cheats.json against the rules EmuCoreR's parser applies.

Mirrors RemoteContentCatalogRepository.parseCheatCatalog / parseCheatText:
an entry the app would silently drop is reported as an error here.

    python scripts/validate_app_contract.py                 # offline
    python scripts/validate_app_contract.py --remote        # also download every external file
    python scripts/validate_app_contract.py --catalog-url URL [URL ...]  # parse published copies
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_CATALOG_BYTES = 8 * 1024 * 1024
CATALOG_WARN_BYTES = 6 * 1024 * 1024
MAX_CHEAT_BYTES = 2 * 1024 * 1024
MIRROR_PREFIX = "https://raw.githubusercontent.com/sashkinbro/EmuCoreR-Cheat/main/"
RAW_CHEAT_CODE = re.compile(r"[0-9A-Fa-f]{8}[\s:+-]+[0-9A-Fa-f]{1,8}")
LIBRETRO_CHEAT_CODE = re.compile(r"^cheat\d+_code\s*=", re.IGNORECASE)
CRC = re.compile(r"[0-9A-F]{8}")
SERIAL = re.compile(r"[A-Z]{4}[0-9]{5}")


def app_string(item: dict, name: str) -> str:
    value = item.get(name)
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        raise ValueError(f"{name} is not a primitive")
    return value if isinstance(value, str) else json.dumps(value)


def app_required(item: dict, name: str) -> str:
    value = app_string(item, name).strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def app_int(item: dict, name: str) -> int:
    try:
        return int(app_string(item, name))
    except ValueError:
        return 0


def normalize_serial(value: str) -> str | None:
    compact = re.sub(r"[-_ ]", "", value.strip().upper())
    return f"{compact[:4]}-{compact[4:]}" if SERIAL.fullmatch(compact) else None


def parse_entry(item: dict) -> dict:
    """Raises when parseCheatCatalog's runCatching would drop the entry."""
    if not isinstance(item, dict):
        raise ValueError("entry is not an object")
    entry_id = app_required(item, "id")
    app_required(item, "title")
    for name in ("downloadUrl", "sourceUrl"):
        if not app_required(item, name).lower().startswith("https://"):
            raise ValueError(f"{name} is not HTTPS")
    app_required(item, "sourceName")
    crc = app_string(item, "crc").upper()
    if crc and not CRC.fullmatch(crc):
        raise ValueError("crc is not 8 hex characters")
    authors = [str(a).strip() for a in item.get("authors") or [] if str(a).strip()]
    if not authors:
        raise ValueError("authors is empty")
    if app_int(item, "blockCount") <= 0:
        raise ValueError("blockCount must be positive")
    serials = [str(s) for s in item.get("serials") or []]
    dropped = [s for s in serials if normalize_serial(s) is None]
    if dropped:
        raise ValueError(f"serials the app ignores: {dropped}")
    return {"id": entry_id}


def cheat_text_ok(body: bytes) -> bool:
    """parseCheatText: at least one supported active code line."""
    text = body.decode("utf-8", errors="replace").removeprefix("﻿")
    for line in text.splitlines():
        trimmed = line.strip()
        if not trimmed or trimmed.startswith("//") or trimmed.startswith("#"):
            continue
        candidate = trimmed.split("//", 1)[0].split("#", 1)[0].strip()
        if not candidate:
            continue
        if (candidate.lower().startswith(("patch=", "dpatch="))
                or RAW_CHEAT_CODE.fullmatch(candidate)
                or LIBRETRO_CHEAT_CODE.search(candidate)):
            return True
    return False


def validate(raw: bytes, label: str) -> tuple[list[str], list[dict]]:
    errors: list[str] = []
    if len(raw) > MAX_CATALOG_BYTES:
        errors.append(f"{label}: {len(raw)} bytes exceeds the app's 8 MiB catalog limit")
    elif len(raw) > CATALOG_WARN_BYTES:
        print(f"warning: {label} is {len(raw)} bytes, close to the 8 MiB limit")
    root = json.loads(raw.decode("utf-8"))
    if app_int(root, "schemaVersion") != 1:
        errors.append(f"{label}: schemaVersion must be 1")
    entries = root.get("entries") or []
    seen: set[str] = set()
    for index, item in enumerate(entries):
        try:
            parse_entry(item)
        except Exception as error:  # noqa: BLE001 - mirrors runCatching
            errors.append(f"{label}: entries[{index}] ({item.get('id') if isinstance(item, dict) else '?'}) dropped by app: {error}")
            continue
        entry_id = item["id"].strip()
        if entry_id in seen:
            errors.append(f"{label}: duplicate id {entry_id} (app keeps only the first)")
        seen.add(entry_id)
    if not entries:
        errors.append(f"{label}: catalog is empty")
    return errors, entries


def fetch(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "EmuCoreR-Android"})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("response is too large")
    return body


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--remote", action="store_true", help="download every non-mirrored cheat file")
    parser.add_argument("--catalog-url", nargs="*", default=[], help="published catalog URLs to parse")
    args = parser.parse_args()

    errors, entries = validate((ROOT / "cheats.json").read_bytes(), "cheats.json")
    for entry in entries:
        url = str(entry.get("downloadUrl", ""))
        if url.startswith(MIRROR_PREFIX):
            path = ROOT / urllib.parse.unquote(url.removeprefix(MIRROR_PREFIX))
            if not path.is_file():
                errors.append(f"{entry.get('id')}: mirrored file missing: {path.relative_to(ROOT)}")
                continue
            body = path.read_bytes()
            if len(body) > MAX_CHEAT_BYTES:
                errors.append(f"{entry.get('id')}: mirrored file exceeds 2 MiB")
            elif not cheat_text_ok(body):
                errors.append(f"{entry.get('id')}: mirrored file has no supported code lines")

    if args.remote:
        external = [e for e in entries if not str(e.get("downloadUrl", "")).startswith(MIRROR_PREFIX)]

        def check(entry: dict) -> str | None:
            try:
                body = fetch(str(entry["downloadUrl"]), MAX_CHEAT_BYTES)
                return None if cheat_text_ok(body) else f"{entry['id']}: no supported code lines"
            except Exception as error:  # noqa: BLE001
                return f"{entry['id']}: {entry['downloadUrl']}: {error}"

        with ThreadPoolExecutor(max_workers=16) as pool:
            errors += [message for message in pool.map(check, external) if message]
        print(f"remote: checked {len(external)} external files")

    for url in args.catalog_url:
        try:
            published_errors, published = validate(fetch(url, MAX_CATALOG_BYTES), url)
            errors += published_errors
            print(f"{url}: {len(published)} entries")
        except Exception as error:  # noqa: BLE001
            errors.append(f"{url}: {error}")

    if errors:
        print("\n".join(errors))
        sys.exit(1)
    print(f"App contract valid: {len(entries)} entries")


if __name__ == "__main__":
    main()
