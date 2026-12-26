#!/usr/bin/env python3
"""Export Stage World stages from a Discord forum channel.

It reads stage posts from a channel through the Discord API, downloads each map and image, and writes the data used by the private server.

  PrivateServer/data/stages.json
  PrivateServer/data/maps/<thread_id>.sfmb_map
  PrivateServer/data/img/<file>

It never contacts the original game server. It only uses discord.com.

Config (arguments override config file, config file overrides environment):

  Environment: DISCORD_BOT_TOKEN, DISCORD_GUILD_ID, DISCORD_FORUM_CHANNEL_ID
               (optional: SFMB_PUBLIC_URL)
  Config file: PrivateServer/discord_export.json (or --config PATH)
    {
      "token": "...",
      "guild_id": "...",
      "channel_id": "...",
      "public_url": "http://127.0.0.1:20000"
    }

Each forum post is one stage:
  - thread name        -> title
  - thread owner       -> author_name, author_id, author_avatar_url
  - starter message    -> description, reactions
  - first image        -> main_image_url
  - .sfmb_map attached -> main_map_file_url
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
MAP_DIR = DATA_DIR / "maps"
IMG_DIR = DATA_DIR / "img"
CONFIG_PATH = HERE / "discord_export.json"

API_BASE = "https://discord.com/api/v10"
USER_AGENT = "SFMBPrivateExporter/1.0 (offline private server)"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
MAP_EXTS = (".sfmb_map",)


class DiscordError(Exception):
    def __init__(self, status, message):
        super().__init__("Discord API error %s: %s" % (status, message))
        self.status = status
        self.message = message


class DiscordAPI:
    def __init__(self, token):
        self.token = token

    def _open(self, url, headers=None):
        request = urllib.request.Request(url, headers=headers or {})
        return urllib.request.urlopen(request, timeout=60)

    def request(self, path, query=None):
        url = API_BASE + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {
            "Authorization": "Bot " + self.token,
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        for attempt in range(6):
            try:
                with self._open(url, headers) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                if exc.code == 429:
                    retry = 1.0
                    try:
                        retry = float(json.loads(body).get("retry_after", retry))
                    except Exception:
                        pass
                    time.sleep(min(retry + 0.1, 30.0))
                    continue
                if exc.code >= 500 and attempt < 5:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                try:
                    detail = json.loads(body).get("message", body)
                except Exception:
                    detail = body
                raise DiscordError(exc.code, detail)
            except urllib.error.URLError as exc:
                if attempt < 5:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise DiscordError("network", str(exc.reason))
        raise DiscordError("429", "rate limit retries exhausted")

    def get(self, path, query=None):
        return self.request(path, query)

    def download(self, url, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        headers = {"User-Agent": USER_AGENT}
        for attempt in range(4):
            try:
                with self._open(url, headers) as response:
                    data = response.read()
                temp = dest.with_suffix(dest.suffix + ".part")
                temp.write_bytes(data)
                temp.replace(dest)
                return len(data)
            except urllib.error.HTTPError as exc:
                if exc.code == 429 or exc.code >= 500:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise DiscordError(exc.code, "download failed for %s" % url)
            except urllib.error.URLError:
                if attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise DiscordError("network", "download failed for %s" % url)
        raise DiscordError("network", "download retries exhausted for %s" % url)


def load_config(args):
    config = {}
    path = Path(args.config) if args.config else CONFIG_PATH
    if args.config and not path.is_file():
        raise SystemExit("Config file not found: %s" % path)
    if path.is_file():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise SystemExit("Could not read config file %s: %s" % (path, exc))

    def pick(value, key, env_name):
        return value or config.get(key) or os.environ.get(env_name) or ""

    token = pick(args.token, "token", "DISCORD_BOT_TOKEN")
    guild_id = pick(args.guild_id, "guild_id", "DISCORD_GUILD_ID")
    channel_id = pick(args.channel_id, "channel_id", "DISCORD_FORUM_CHANNEL_ID")
    public_url = pick(args.public_url, "public_url", "SFMB_PUBLIC_URL") or "http://127.0.0.1:20000"
    public_url = public_url.rstrip("/")
    if not token or not guild_id or not channel_id:
        raise SystemExit(
            "Missing config. Set DISCORD_BOT_TOKEN, DISCORD_GUILD_ID and "
            "DISCORD_FORUM_CHANNEL_ID in the environment, or write "
            "%s (see README.md)." % CONFIG_PATH
        )
    return {
        "token": token,
        "guild_id": str(guild_id),
        "channel_id": str(channel_id),
        "public_url": public_url,
    }


def list_forum_threads(api, guild_id, channel_id):
    threads = {}
    active = api.get("/guilds/%s/threads/active" % guild_id)
    for thread in active.get("threads", []):
        if str(thread.get("parent_id")) == channel_id:
            threads[thread["id"]] = thread

    before = None
    while True:
        query = {"limit": 100}
        if before:
            query["before"] = before
        page = api.get("/channels/%s/threads/archived/public" % channel_id, query)
        batch = page.get("threads", [])
        for thread in batch:
            threads[thread["id"]] = thread
        if not page.get("has_more") or not batch:
            break
        stamp = (batch[-1].get("thread_metadata") or {}).get("archive_timestamp")
        if not stamp:
            break
        before = stamp

    def sort_key(thread):
        meta = thread.get("thread_metadata") or {}
        return (meta.get("create_timestamp") or "", int(thread["id"]))

    # Newest stages first so the newest level is at the top of stages.json.
    return sorted(threads.values(), key=sort_key, reverse=True)


def get_starter_message(api, thread_id):
    try:
        return api.get("/channels/%s/messages/%s" % (thread_id, thread_id))
    except DiscordError as exc:
        if exc.status not in (400, 404):
            raise
    messages = api.get("/channels/%s/messages" % thread_id, {"after": 0, "limit": 1})
    if messages:
        return messages[0]
    return {}


def get_author(api, guild_id, owner_id):
    user = None
    name = None
    try:
        member = api.get("/guilds/%s/members/%s" % (guild_id, owner_id))
        user = member.get("user") or {}
        name = member.get("nick")
    except DiscordError:
        pass
    if not user or not user.get("id"):
        user = api.get("/users/%s" % owner_id)
    if not name:
        name = user.get("global_name") or user.get("username") or "Unknown"
    avatar = user.get("avatar")
    if avatar:
        ext = "gif" if avatar.startswith("a_") else "png"
        url = "https://cdn.discordapp.com/avatars/%s/%s.%s?size=128" % (user["id"], avatar, ext)
    else:
        index = (int(user["id"]) >> 22) % 6
        url = "https://cdn.discordapp.com/embed/avatars/%d.png" % index
    return name, str(user["id"]), url


def url_suffix(url, allowed, default=""):
    path = urllib.parse.urlparse(url).path.lower()
    for ext in allowed:
        if path.endswith(ext):
            return ext
    return default


def is_image_attachment(attachment):
    content_type = (attachment.get("content_type") or "").lower()
    if content_type.startswith("image/"):
        return True
    return url_suffix(attachment.get("url", ""), IMAGE_EXTS) != ""


def parse_stage(thread, message):
    """Pull the stage fields out of one forum thread and its starter message."""
    attachments = message.get("attachments") or []
    embeds = message.get("embeds") or []

    title = (thread.get("name") or "").strip()

    description = (message.get("content") or "").strip()
    if not description:
        for embed in embeds:
            text = (embed.get("description") or "").strip()
            if text:
                description = text
                break

    map_attachment = None
    for attachment in attachments:
        filename = (attachment.get("filename") or "").lower()
        if filename.endswith(MAP_EXTS) or url_suffix(attachment.get("url", ""), MAP_EXTS):
            map_attachment = attachment
            break

    thumb_url = None
    for attachment in attachments:
        if is_image_attachment(attachment):
            thumb_url = attachment.get("url")
            break
    if not thumb_url:
        for embed in embeds:
            for key in ("image", "thumbnail"):
                value = embed.get(key)
                if isinstance(value, dict) and value.get("url"):
                    thumb_url = value["url"]
                    break
            if thumb_url:
                break

    reactions = 0
    for reaction in message.get("reactions") or []:
        try:
            reactions += int(reaction.get("count") or 0)
        except (TypeError, ValueError):
            pass

    return {
        "title": title,
        "description": description,
        "map_attachment": map_attachment,
        "thumb_url": thumb_url,
        "reactions": str(reactions),
    }


def clean_text(text):
    return re.sub(r"[ \t]+\n", "\n", text).strip()


def export(config, data_dir=DATA_DIR):
    api = DiscordAPI(config["token"])
    map_dir = Path(data_dir) / "maps"
    img_dir = Path(data_dir) / "img"
    map_dir.mkdir(parents=True, exist_ok=True)
    img_dir.mkdir(parents=True, exist_ok=True)
    public_url = config["public_url"]

    me = api.get("/users/@me")
    print("Bot: %s" % me.get("username"), flush=True)

    threads = list_forum_threads(api, config["guild_id"], config["channel_id"])
    print("Forum threads: %d" % len(threads), flush=True)

    author_cache = {}
    stages = []
    skipped = 0

    for thread in threads:
        thread_id = str(thread["id"])
        try:
            message = get_starter_message(api, thread_id)
        except DiscordError as exc:
            print("Skip %s: starter message: %s" % (thread_id, exc), flush=True)
            skipped += 1
            continue
        info = parse_stage(thread, message)

        if not info["map_attachment"]:
            print("Skip %s (%s): no .sfmb_map attachment" % (thread_id, info["title"]), flush=True)
            skipped += 1
            continue

        try:
            map_name = "%s.sfmb_map" % thread_id
            api.download(info["map_attachment"]["url"], map_dir / map_name)
        except DiscordError as exc:
            print("Skip %s: map download: %s" % (thread_id, exc), flush=True)
            skipped += 1
            continue

        owner_id = str(thread.get("owner_id") or message.get("author", {}).get("id") or "")
        if owner_id and owner_id in author_cache:
            author_name, author_id, avatar_url = author_cache[owner_id]
        elif owner_id:
            try:
                author_name, author_id, avatar_url = get_author(api, config["guild_id"], owner_id)
            except DiscordError as exc:
                print("  %s: author lookup failed (%s), using message author" % (thread_id, exc), flush=True)
                msg_author = message.get("author") or {}
                author_name = msg_author.get("global_name") or msg_author.get("username") or "Unknown"
                author_id = str(msg_author.get("id") or owner_id)
                avatar_url = ""
            author_cache[owner_id] = (author_name, author_id, avatar_url)
        else:
            author_name, author_id, avatar_url = "Unknown", "", ""

        image_url = public_url + "/img/thumb.png"
        if info["thumb_url"]:
            suffix = url_suffix(info["thumb_url"], IMAGE_EXTS, ".png")
            thumb_name = "thumb_%s%s" % (thread_id, suffix)
            try:
                api.download(info["thumb_url"], img_dir / thumb_name)
                image_url = public_url + "/data/img/" + thumb_name
            except DiscordError as exc:
                print("  %s: thumbnail download failed (%s), using placeholder" % (thread_id, exc), flush=True)

        avatar_out = public_url + "/img/author.png"
        if avatar_url:
            suffix = url_suffix(avatar_url, IMAGE_EXTS, ".png")
            avatar_name = "avatar_%s%s" % (author_id or thread_id, suffix)
            try:
                api.download(avatar_url, img_dir / avatar_name)
                avatar_out = public_url + "/data/img/" + avatar_name
            except DiscordError as exc:
                print("  %s: avatar download failed (%s), using placeholder" % (thread_id, exc), flush=True)

        stages.append(
            {
                "thread_id": thread_id,
                "title": info["title"],
                "author_name": author_name,
                "author_id": author_id,
                "author_avatar_url": avatar_out,
                "description": clean_text(info["description"]),
                "main_image_url": image_url,
                "main_map_file_url": public_url + "/data/maps/" + map_name,
                "reactions": info["reactions"],
            }
        )
        print("Stage %d: %s (%s)" % (len(stages), info["title"], thread_id), flush=True)

    out = Path(data_dir) / "stages.json"
    temp = out.with_suffix(".json.part")
    temp.write_text(json.dumps(stages, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(out)
    print("Wrote %s (%d stage(s), %d skipped)" % (out, len(stages), skipped), flush=True)
    return stages


def main():
    parser = argparse.ArgumentParser(
        description="Export Stage World stages from a Discord forum channel (offline private server)"
    )
    parser.add_argument("--config", help="path to JSON config file (default: PrivateServer/discord_export.json)")
    parser.add_argument("--token", help="Discord bot token (or DISCORD_BOT_TOKEN)")
    parser.add_argument("--guild-id", help="Discord server ID (or DISCORD_GUILD_ID)")
    parser.add_argument("--channel-id", help="forum channel ID (or DISCORD_FORUM_CHANNEL_ID)")
    parser.add_argument("--public-url", help="base URL used in stages.json (default: http://127.0.0.1:20000)")
    args = parser.parse_args()
    config = load_config(args)
    try:
        export(config)
    except DiscordError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
