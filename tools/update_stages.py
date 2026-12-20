#!/usr/bin/env python3
"""Export Discord forum stages into the GitHub Pages repo (run by GitHub Actions).

Reads credentials from env: DISCORD_BOT_TOKEN, DISCORD_GUILD_ID,
DISCORD_FORUM_CHANNEL_ID (and optional SFMB_PUBLIC_URL).
Writes stages.json, data/maps, data/img, img/thumb.png, img/author.png, .nojekyll.
"""
import argparse
import json
import os
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import discord_export  # noqa: E402

DEFAULT_PUBLIC_URL = "https://idkdik2.github.io"


def make_png(width, height, rgb):
    row = b"\x00" + bytes(rgb) * width
    raw = row * height

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


THUMB_PNG = make_png(128, 72, (40, 120, 200))
AVATAR_PNG = make_png(64, 64, (220, 80, 60))


def main():
    parser = argparse.ArgumentParser(description="Export Discord stages into the site root")
    parser.add_argument("--config", help="path to JSON config file (optional; env vars are used on Actions)")
    parser.add_argument("--out", default=str(HERE.parent), help="site root folder (default: repo root)")
    parser.add_argument("--public-url", help="base URL in stages.json (default: %s)" % DEFAULT_PUBLIC_URL)
    args = parser.parse_args()

    root = Path(args.out).resolve()
    config_path = Path(args.config) if args.config else discord_export.CONFIG_PATH
    config_file = {}
    if config_path.is_file():
        config_file = json.loads(config_path.read_text(encoding="utf-8"))
    public_url = (
        args.public_url
        or config_file.get("public_url")
        or os.environ.get("SFMB_PUBLIC_URL")
        or DEFAULT_PUBLIC_URL
    )

    export_args = argparse.Namespace(
        config=args.config, token=None, guild_id=None, channel_id=None, public_url=public_url
    )
    config = discord_export.load_config(export_args)

    temp = Path(tempfile.mkdtemp(prefix="sfmb_export_", dir=str(root)))
    try:
        stages = discord_export.export(config, data_dir=temp)
        if not stages:
            print("Export found 0 stages. Site files were not changed.", file=sys.stderr)
            return 1

        # stages.json at the root, maps and images under data/.
        shutil.copy2(temp / "stages.json", root / "stages.json")
        new_data = root / "data.new"
        if new_data.exists():
            shutil.rmtree(new_data)
        new_data.mkdir()
        for sub in ("maps", "img"):
            src = temp / sub
            if src.is_dir():
                shutil.copytree(src, new_data / sub)
        old_data = root / "data"
        if old_data.exists():
            shutil.rmtree(old_data)
        if new_data.exists():
            new_data.rename(old_data)

        (root / "img").mkdir(exist_ok=True)
        (root / "img" / "thumb.png").write_bytes(THUMB_PNG)
        (root / "img" / "author.png").write_bytes(AVATAR_PNG)
        (root / ".nojekyll").write_text("", encoding="utf-8")
        print("Updated site in %s (%d stage(s))." % (root, len(stages)), flush=True)
        return 0
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
