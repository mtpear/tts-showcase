# -*- coding: utf-8 -*-
"""Local Web App + Tabletop Simulator Showcase Bridge (Scenes + Dynamic L/M/R Portraits)."""
import base64
import colorsys
import hashlib
import http.server
import io
import json
import math
import mimetypes
import os
import random
import re
import socket
import string
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
import zlib

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_ROOT = os.path.dirname(TOOL_DIR)
URLS_JSON = os.path.join(TOOL_DIR, "urls.json")
SETTINGS_JSON = os.path.join(TOOL_DIR, "settings.json")
GITHUB_JSON = os.path.join(TOOL_DIR, "github.json")
VERSION_JSON = os.path.join(TOOL_DIR, "version.json")
INDEX_HTML = os.path.join(TOOL_DIR, "index.html")

UPDATE_REPO = "mtpear/tts-showcase"
UPDATE_BRANCH = "main"
UPDATE_ALLOWED_FILES = {
    "server.py",
    "index.html",
    "Start_Showcase.bat",
    "showcase.ico",
    "version.json",
    "README.md",
    "LICENSE",
}
MAX_JSON_BODY_BYTES = 2 * 1024 * 1024

SCAN_DIRS = ["Scenes", "Portraits"]
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

TTS_HOST = "127.0.0.1"
TTS_IN_PORT = 39999
TTS_OUT_PORT = 39998
SERVER_HOST = os.environ.get("TTS_SHOWCASE_HOST", "127.0.0.1")
SERVER_PORT = int(os.environ.get("TTS_SHOWCASE_PORT", "8765"))

SCENE_SCALE = 19.70
SCENE_POS_Y = 0.8

PORTRAIT_BASE_SCALE = 3.5
PORTRAIT_POS_Y = 1.1
SIDE_X = 26.0
MAX_PER_SIDE = 4
SIDE_Z_BAND = 34.0
SIDE_MIN_GAP = 1.5

STATE_LOCK = threading.Lock()
ACTIVE_PORTRAITS = {
    "left": [],    # list of {"id": str, "url": str, "title": str}
    "center": None,
    "right": [],
}
ACTIVE_SCENE = None  # {"rel_path": str | None, "title": str} | None
ACTIVE_INI_DICE = set()  # set of enemy tracker IDs currently spawned as Ini Dice


def normalize_cloud_url(url):
    u = (url or "").strip()
    if not u:
        return ""
    if "dropbox.com" in u:
        u = re.sub(r"([?&])dl=[01]\b", r"\1raw=1", u)
        if "raw=1" not in u:
            u += ("&" if "?" in u else "?") + "raw=1"
    return u


def read_image_dimensions(path):
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
                w, h = struct.unpack(">II", head[16:24])
                return int(w), int(h)
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    marker = f.read(2)
                    while marker and marker[0] == 0xFF and marker[1] == 0xFF:
                        marker = b"\xff" + f.read(1)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        break
                    m = marker[1]
                    if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        data = f.read(7)
                        if len(data) == 7:
                            h, w = struct.unpack(">HH", data[3:7])
                            return int(w), int(h)
                        break
                    elif m in (0xD8, 0xD9, 0x01) or (0xD0 <= m <= 0xD7):
                        continue
                    else:
                        seg = f.read(2)
                        if len(seg) < 2:
                            break
                        (length,) = struct.unpack(">H", seg)
                        f.seek(length - 2, os.SEEK_CUR)
    except Exception:
        pass
    return 1920, 1080


def _extract_xmp_title(xml_bytes):
    try:
        text = xml_bytes.decode("utf-8", errors="ignore").strip("\x00 \r\n\t")
        if not text:
            return ""
        root = ET.fromstring(text)
        dc_ns = "{http://purl.org/dc/elements/1.1/}title"
        rdf_li = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}li"
        for title_el in root.iter(dc_ns):
            for li in title_el.iter(rdf_li):
                if li.text and li.text.strip():
                    return li.text.strip()
            if title_el.text and title_el.text.strip():
                return title_el.text.strip()
    except Exception:
        pass
    try:
        text = xml_bytes.decode("utf-8", errors="ignore")
        m = re.search(r"<dc:title[^>]*>.*?<rdf:li[^>]*>(.*?)</rdf:li>", text, re.DOTALL | re.IGNORECASE)
        if m and m.group(1).strip():
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def _extract_exif_title(tiff):
    try:
        if len(tiff) < 8:
            return ""
        endian = "<" if tiff[:2] == b"II" else (">" if tiff[:2] == b"MM" else "")
        if not endian or struct.unpack(endian + "H", tiff[2:4])[0] != 42:
            return ""
        ifd0 = struct.unpack(endian + "I", tiff[4:8])[0]
        if ifd0 + 2 > len(tiff):
            return ""
        count = struct.unpack(endian + "H", tiff[ifd0:ifd0 + 2])[0]
        type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}
        xp_title = ""
        img_desc = ""
        for i in range(count):
            off = ifd0 + 2 + i * 12
            if off + 12 > len(tiff):
                break
            tag, typ, cnt, val_off = struct.unpack(endian + "HHII", tiff[off:off + 12])
            if tag not in (0x9C9B, 0x010E):
                continue
            total = cnt * type_sizes.get(typ, 1)
            raw = tiff[off + 8:off + 8 + total] if total <= 4 else tiff[val_off:val_off + total]
            if tag == 0x9C9B:
                val = raw.decode("utf-16le", errors="ignore").rstrip("\x00").strip()
                if val:
                    xp_title = val
            elif tag == 0x010E:
                val = raw.decode("utf-8", errors="ignore").rstrip("\x00").strip()
                if val:
                    img_desc = val
        return xp_title or img_desc
    except Exception:
        return ""


def read_image_title(path):
    """Read embedded Title metadata from PNG (XMP/tEXt/zTXt/iTXt/eXIf) or JPEG (XMP/EXIF)."""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
            if head == b"\x89PNG\r\n\x1a\n":
                xmp_title = ""
                text_title = ""
                exif_title = ""
                while True:
                    hdr = f.read(8)
                    if len(hdr) < 8:
                        break
                    length, ctype = struct.unpack(">I4s", hdr)
                    if ctype == b"IEND":
                        break
                    if ctype not in (b"tEXt", b"zTXt", b"iTXt", b"eXIf"):
                        f.seek(length + 4, os.SEEK_CUR)
                        continue
                    data = f.read(length)
                    f.seek(4, os.SEEK_CUR)
                    if len(data) != length:
                        break
                    if ctype == b"tEXt":
                        sep = data.find(b"\x00")
                        if sep > 0:
                            key = data[:sep].decode("latin-1", errors="ignore").strip().lower()
                            if key == "title":
                                text_title = data[sep + 1:].decode("utf-8", errors="ignore").strip() or data[sep + 1:].decode("latin-1", errors="ignore").strip()
                    elif ctype == b"zTXt":
                        sep = data.find(b"\x00")
                        if sep > 0 and sep + 2 <= len(data):
                            key = data[:sep].decode("latin-1", errors="ignore").strip().lower()
                            if key == "title":
                                try:
                                    raw = zlib.decompress(data[sep + 2:])
                                    text_title = raw.decode("utf-8", errors="ignore").strip()
                                except Exception:
                                    pass
                    elif ctype == b"iTXt":
                        sep = data.find(b"\x00")
                        if sep > 0 and sep + 3 <= len(data):
                            key = data[:sep].decode("utf-8", errors="ignore").strip()
                            comp_flag = data[sep + 1]
                            rest = data[sep + 3:]
                            lang_end = rest.find(b"\x00")
                            if lang_end >= 0:
                                rest2 = rest[lang_end + 1:]
                                tr_end = rest2.find(b"\x00")
                                if tr_end >= 0:
                                    payload = rest2[tr_end + 1:]
                                    if comp_flag == 1:
                                        try:
                                            payload = zlib.decompress(payload)
                                        except Exception:
                                            payload = b""
                                    if key == "XML:com.adobe.xmp":
                                        xmp_title = _extract_xmp_title(payload) or xmp_title
                                    elif key.lower() == "title":
                                        text_title = payload.decode("utf-8", errors="ignore").strip() or text_title
                    elif ctype == b"eXIf":
                        exif_title = _extract_exif_title(data) or exif_title
                return xmp_title or text_title or exif_title

            if head[:2] == b"\xff\xd8":
                f.seek(2)
                xmp_title = ""
                exif_title = ""
                while True:
                    marker = f.read(2)
                    while marker and marker[0] == 0xFF and marker[1] == 0xFF:
                        marker = b"\xff" + f.read(1)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        break
                    m = marker[1]
                    if m in (0xDA, 0xD9):
                        break
                    if m in (0xD8, 0x01) or (0xD0 <= m <= 0xD7):
                        continue
                    seg = f.read(2)
                    if len(seg) < 2:
                        break
                    (length,) = struct.unpack(">H", seg)
                    if length < 2:
                        break
                    if m == 0xE1:
                        data = f.read(length - 2)
                        if data.startswith(b"Exif\x00\x00"):
                            exif_title = _extract_exif_title(data[6:]) or exif_title
                        elif data.startswith(b"http://ns.adobe.com/xap/1.0/\x00"):
                            xmp_title = _extract_xmp_title(data[29:]) or xmp_title
                    else:
                        f.seek(length - 2, os.SEEK_CUR)
                return xmp_title or exif_title
    except Exception:
        pass
    return ""


def load_urls():
    if not os.path.exists(URLS_JSON):
        return {}
    try:
        with open(URLS_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_urls(data):
    with open(URLS_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def load_settings():
    if not os.path.exists(SETTINGS_JSON):
        return {}
    try:
        with open(SETTINGS_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(data):
    with open(SETTINGS_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def get_show_name(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    return bool(st.get(rel_path, {}).get("show_name", True))


def is_private_rel_path(rel_path):
    parts = [p.strip().lower() for p in str(rel_path or "").replace("\\", "/").split("/") if p]
    return "privat" in parts or "private" in parts


def get_no_github(rel_path, settings=None):
    if is_private_rel_path(rel_path):
        return True
    st = settings if settings is not None else load_settings()
    return bool(st.get(rel_path, {}).get("no_github", False))


def get_scene_cast(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    cast = st.get(rel_path, {}).get("cast", [])
    return list(cast) if isinstance(cast, list) else []


def get_scene_hidden(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    return bool(st.get(rel_path, {}).get("hidden", False))


def sanitize_portrait_preset(raw_preset):
    """Normalize a per-scene L/M/R portrait preset dict, or return None if empty."""
    if not isinstance(raw_preset, dict):
        return None
    seen = set()
    left = []
    for k in (raw_preset.get("left") or []):
        ks = str(k or "").strip()
        if ks and ks not in seen and len(left) < MAX_PER_SIDE:
            seen.add(ks)
            left.append(ks)
    center_raw = str(raw_preset.get("center") or "").strip()
    center = center_raw if (center_raw and center_raw not in seen) else None
    if center:
        seen.add(center)
    right = []
    for k in (raw_preset.get("right") or []):
        ks = str(k or "").strip()
        if ks and ks not in seen and len(right) < MAX_PER_SIDE:
            seen.add(ks)
            right.append(ks)
    if not left and not center and not right:
        return None
    return {"left": left, "center": center, "right": right}


def get_scene_portrait_preset(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    return sanitize_portrait_preset(st.get(rel_path, {}).get("portrait_preset"))


def sanitize_scene_music(raw):
    if not isinstance(raw, dict):
        return {"tracks": [], "auto_track": "", "auto_play": False}
    seen = set()
    tracks = []
    for t in (raw.get("tracks") or []):
        ts = str(t or "").strip()
        if ts and ts not in seen:
            seen.add(ts)
            tracks.append(ts)
    auto_track = str(raw.get("auto_track") or "").strip()
    if auto_track and auto_track not in seen:
        auto_track = ""
    auto_play = bool(raw.get("auto_play", False)) and bool(auto_track)
    return {"tracks": tracks, "auto_track": auto_track, "auto_play": auto_play}


def get_scene_music(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    return sanitize_scene_music(st.get(rel_path, {}).get("music"))


def get_music_cast_cfg(settings=None):
    st = settings if settings is not None else load_settings()
    raw = st.get("_music_cast")
    if not isinstance(raw, dict):
        return {"url": "", "token": ""}
    url = str(raw.get("url") or "").strip().rstrip("/")
    token = str(raw.get("token") or "").strip()
    return {"url": url, "token": token}


def _music_cast_request(method, endpoint, payload=None, cfg=None, timeout=3.5):
    mc = cfg if cfg is not None else get_music_cast_cfg()
    if not mc["url"] or not mc["token"]:
        raise ValueError("Music Cast ist nicht konfiguriert.")
    target_url = f"{mc['url']}{endpoint}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"x-auth-token": mc["token"], "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(target_url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {"ok": True}
    except urllib.error.HTTPError as e:
        err_txt = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Music Cast HTTP {e.code}: {err_txt}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Music Cast nicht erreichbar: {e.reason}")


def _play_music_track_looped(filename, cfg=None):
    res = _music_cast_request("POST", "/api/host/local/play", {"filename": filename, "mode": "now"}, cfg=cfg)
    try:
        _music_cast_request("POST", "/api/host/loop-current", {"loop": True}, cfg=cfg)
    except Exception:
        pass
    return res


def get_scene_order(settings=None):
    st = settings if settings is not None else load_settings()
    order = st.get("_scene_order", [])
    return list(order) if isinstance(order, list) else []


def get_saved_active_scene(settings=None):
    st = settings if settings is not None else load_settings()
    sc = st.get("_active_scene")
    if isinstance(sc, dict) and (sc.get("rel_path") or sc.get("title")):
        return {"rel_path": sc.get("rel_path"), "title": sc.get("title") or ""}
    return None


def save_active_scene_state(scene_dict):
    settings = load_settings()
    if scene_dict:
        settings["_active_scene"] = {
            "rel_path": scene_dict.get("rel_path"),
            "title": scene_dict.get("title") or "",
        }
        if scene_dict.get("rel_path"):
            settings["_selected_scene"] = scene_dict["rel_path"]
    else:
        settings.pop("_active_scene", None)
    save_settings(settings)


def get_saved_selected_scene(settings=None):
    st = settings if settings is not None else load_settings()
    val = st.get("_selected_scene")
    return str(val) if isinstance(val, str) and val.strip() else None


def save_selected_scene_state(rel_path):
    settings = load_settings()
    clean = str(rel_path or "").strip()
    if clean:
        settings["_selected_scene"] = clean
    else:
        settings.pop("_selected_scene", None)
    save_settings(settings)
    return clean or None


def _parse_int(val, default):
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _parse_num(val):
    try:
        n = int(val)
        return n if n >= 1 else None
    except (TypeError, ValueError):
        return None


def _parse_hex_color(val):
    s = str(val or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s.lower()
    return ""


def sanitize_scene_enemies(raw_list):
    if not isinstance(raw_list, list):
        return []
    used_nums = set()
    used_group_nums = set()
    all_trackers = []
    all_groups = []
    clean = []

    def make_tracker(item, include_init=True):
        max_hp = max(0, _parse_int(item.get("max_hp", 10), 10))
        hp = _parse_int(item.get("hp", max_hp), max_hp)
        num = _parse_num(item.get("num"))
        if num is not None:
            used_nums.add(num)
        row = {
            "id": str(item.get("id") or uuid.uuid4().hex[:8]),
            "num": num,
            "label": str(item.get("label") if item.get("label") is not None else ""),
            "hp": hp,
            "max_hp": max_hp,
        }
        if include_init:
            row["initiative"] = _parse_int(item.get("initiative", 10), 10)
            row["dice_color"] = _parse_hex_color(item.get("dice_color"))
        all_trackers.append(row)
        return row

    for item in raw_list:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "group":
            raw_items = item.get("items", [])
            members = [make_tracker(m, include_init=False) for m in raw_items if isinstance(m, dict)] if isinstance(raw_items, list) else []
            gnum = _parse_num(item.get("num"))
            if gnum is not None:
                used_group_nums.add(gnum)
            grp = {
                "id": str(item.get("id") or uuid.uuid4().hex[:8]),
                "type": "group",
                "num": gnum,
                "label": str(item.get("label") if item.get("label") is not None else ""),
                "initiative": _parse_int(item.get("initiative", 10), 10),
                "dice_color": _parse_hex_color(item.get("dice_color")),
                "collapsed": bool(item.get("collapsed", False)),
                "items": members,
            }
            all_groups.append(grp)
            clean.append(grp)
        else:
            clean.append(make_tracker(item, include_init=True))

    nxt = 1
    for row in all_trackers:
        if row["num"] is None:
            while nxt in used_nums:
                nxt += 1
            row["num"] = nxt
            used_nums.add(nxt)

    gnxt = 1
    for grp in all_groups:
        if grp["num"] is None:
            while gnxt in used_group_nums:
                gnxt += 1
            grp["num"] = gnxt
            used_group_nums.add(gnxt)
    return clean


def get_scene_enemies(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    enemies = st.get(rel_path, {}).get("enemies", [])
    return sanitize_scene_enemies(enemies)


def get_scene_show_hp(rel_path, settings=None):
    st = settings if settings is not None else load_settings()
    return bool(st.get(rel_path, {}).get("show_hp", True))


def get_debug_mode(settings=None):
    st = settings if settings is not None else load_settings()
    return bool(st.get("_debug", False))


def get_configured_folders(settings=None):
    st = settings if settings is not None else load_settings()
    raw = st.get("_folders", {})
    if not isinstance(raw, dict):
        raw = {}
    return {
        "Scenes": str(raw.get("Scenes") or "Scenes").strip() or "Scenes",
        "Portraits": str(raw.get("Portraits") or "Portraits").strip() or "Portraits",
    }


def resolve_folder_path(folder_cfg):
    p = os.path.expanduser(str(folder_cfg or "").strip())
    if not p:
        return os.path.abspath(WORKSPACE_ROOT)
    if os.path.isabs(p):
        return os.path.abspath(p)
    return os.path.abspath(os.path.join(WORKSPACE_ROOT, p))


def resolve_logical_rel_path(rel_path, settings=None):
    norm = str(rel_path or "").replace("\\", "/").lstrip("/")
    if "/" not in norm:
        return None
    prefix, sub = norm.split("/", 1)
    if prefix not in SCAN_DIRS or not sub:
        return None
    parts = [p for p in sub.split("/") if p]
    if any(p in (".", "..") for p in parts):
        return None
    folders = get_configured_folders(settings)
    base_dir = resolve_folder_path(folders[prefix])
    target = os.path.abspath(os.path.join(base_dir, *parts))
    base_cmp = os.path.normcase(base_dir.rstrip(os.sep) + os.sep)
    if not os.path.normcase(target).startswith(base_cmp):
        return None
    return target


def format_folder_choice(abs_path):
    ws_abs = os.path.abspath(WORKSPACE_ROOT)
    chosen = os.path.abspath(abs_path)
    try:
        if os.path.commonpath([ws_abs, chosen]) == ws_abs:
            rel = os.path.relpath(chosen, ws_abs).replace("\\", "/")
            return "." if rel == "." else rel
    except ValueError:
        pass
    return chosen


def list_browse_dirs(path_str=""):
    raw = str(path_str or "").strip()
    if raw == "__DRIVES__":
        drives = []
        for letter in string.ascii_uppercase:
            dp = f"{letter}:\\"
            if os.path.isdir(dp):
                drives.append({"name": dp, "path": dp})
        return {
            "ok": True,
            "current": "__DRIVES__",
            "formatted": "",
            "parent": None,
            "dirs": drives,
        }
    cur = resolve_folder_path(raw) if raw else os.path.abspath(WORKSPACE_ROOT)
    while cur and not os.path.isdir(cur):
        nxt = os.path.dirname(cur)
        if nxt == cur:
            cur = os.path.abspath(WORKSPACE_ROOT)
            break
        cur = nxt
    parent = os.path.dirname(cur)
    if parent == cur:
        parent = "__DRIVES__" if os.name == "nt" else None
    dirs = []
    try:
        with os.scandir(cur) as it:
            entries = [e for e in it if e.is_dir(follow_symlinks=True)]
        entries.sort(key=lambda e: e.name.lower())
        for e in entries:
            dirs.append({"name": e.name, "path": os.path.abspath(e.path)})
    except OSError as e:
        return {"ok": False, "error": str(e)}
    return {
        "ok": True,
        "current": cur,
        "formatted": format_folder_choice(cur),
        "parent": parent,
        "dirs": dirs,
    }


def load_github_cfg():
    default = {"owner": "", "repo": "", "branch": "main", "token": ""}
    if not os.path.exists(GITHUB_JSON):
        return default
    try:
        with open(GITHUB_JSON, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            default.update({k: str(v) for k, v in data.items() if k in default and v is not None})
    except Exception:
        pass
    return default


def save_github_cfg(data):
    with open(GITHUB_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _gh_request(method, url, token, payload=None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Symbaroum-ShowcaseTool",
    }
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}


def github_sync_images(rel_paths=None):
    cfg = load_github_cfg()
    owner = cfg["owner"].strip()
    repo = cfg["repo"].strip()
    branch = cfg["branch"].strip() or "main"
    token = cfg["token"].strip()
    if not token:
        raise ValueError("Kein GitHub-Token konfiguriert.")
    if not owner or not repo:
        raise ValueError("GitHub Owner und Repo müssen gesetzt sein.")

    remote_tree = {}
    tree_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{urllib.parse.quote(branch)}?recursive=1"
    try:
        tree_data = _gh_request("GET", tree_url, token)
        for item in tree_data.get("tree", []):
            if item.get("type") == "blob" and item.get("path") and item.get("sha"):
                remote_tree[item["path"]] = item["sha"]
    except urllib.error.HTTPError as e:
        if e.code not in (404, 409):
            err_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"GitHub HTTP {e.code}: {err_body}")

    targets = rel_paths if rel_paths else [im["rel_path"] for im in list_workspace_images()]
    settings = load_settings()
    urls = load_urls()
    uploaded = 0
    skipped = 0

    for rel_p in targets:
        if get_no_github(rel_p, settings):
            skipped += 1
            continue
        existing_url = str(urls.get(rel_p, "") or "").strip()
        if existing_url and "raw.githubusercontent.com" not in existing_url:
            skipped += 1
            continue
        abs_p = resolve_logical_rel_path(rel_p, settings)
        if not abs_p or not os.path.isfile(abs_p):
            continue
        with open(abs_p, "rb") as f:
            raw = f.read()
        local_sha = hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{urllib.parse.quote(branch)}/{urllib.parse.quote(rel_p, safe='/')}?v={local_sha[:8]}"

        if remote_tree.get(rel_p) == local_sha:
            urls[rel_p] = raw_url
            skipped += 1
            continue

        put_url = f"https://api.github.com/repos/{owner}/{repo}/contents/{urllib.parse.quote(rel_p, safe='/')}"
        payload = {
            "message": f"Sync {rel_p}",
            "content": base64.b64encode(raw).decode("ascii"),
            "branch": branch,
        }
        if rel_p in remote_tree:
            payload["sha"] = remote_tree[rel_p]
        try:
            _gh_request("PUT", put_url, token, payload)
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Upload fehlgeschlagen ({rel_p}, HTTP {e.code}): {err_body}")
        urls[rel_p] = raw_url
        uploaded += 1

    save_urls(urls)
    return {"uploaded": uploaded, "skipped": skipped, "total": uploaded + skipped}


def list_workspace_images():
    urls = load_urls()
    settings = load_settings()
    folders = get_configured_folders(settings)
    items = []
    for folder in SCAN_DIRS:
        abs_dir = resolve_folder_path(folders[folder])
        if not os.path.isdir(abs_dir):
            continue
        for root, dirs, files in os.walk(abs_dir):
            dirs.sort(key=str.lower)
            for fname in sorted(files, key=str.lower):
                ext = os.path.splitext(fname)[1].lower()
                if ext not in IMG_EXTS:
                    continue
                abs_p = os.path.join(root, fname)
                if not os.path.isfile(abs_p):
                    continue
                sub_rel = os.path.relpath(abs_p, abs_dir).replace("\\", "/")
                rel_p = f"{folder}/{sub_rel}"
                w, h = read_image_dimensions(abs_p)
                meta_title = read_image_title(abs_p)
                display_name = meta_title or os.path.splitext(fname)[0]
                c_url = urls.get(rel_p, "")
                items.append({
                    "id": rel_p,
                    "name": display_name,
                    "filename": fname,
                    "folder": folder,
                    "kind": "scene" if folder == "Scenes" else "portrait",
                    "rel_path": rel_p,
                    "abs_path": os.path.normpath(abs_p),
                    "width": w,
                    "height": h,
                    "cloud_url": c_url,
                    "is_online": bool(c_url),
                    "show_name": get_show_name(rel_p, settings),
                    "no_github": get_no_github(rel_p, settings),
                    "cast": get_scene_cast(rel_p, settings) if folder == "Scenes" else [],
                    "hidden": get_scene_hidden(rel_p, settings) if folder == "Scenes" else False,
                    "enemies": get_scene_enemies(rel_p, settings) if folder == "Scenes" else [],
                    "show_hp": get_scene_show_hp(rel_p, settings) if folder == "Scenes" else True,
                    "portrait_preset": get_scene_portrait_preset(rel_p, settings) if folder == "Scenes" else None,
                    "music": get_scene_music(rel_p, settings) if folder == "Scenes" else None,
                })

    order = get_scene_order(settings)
    if order:
        rank = {p: idx for idx, p in enumerate(order)}
        scenes = [it for it in items if it["kind"] == "scene"]
        portraits = [it for it in items if it["kind"] != "scene"]
        scenes.sort(key=lambda it: (rank.get(it["rel_path"], len(rank)), it["name"].lower()))
        items = scenes + portraits
    return items


def check_tts_reachable():
    try:
        with socket.create_connection((TTS_HOST, TTS_IN_PORT), timeout=0.6):
            return True
    except OSError:
        return False


def send_tts_lua(lua_script, timeout=3.5, wait_reply=False):
    srv = None
    if wait_reply:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((TTS_HOST, TTS_OUT_PORT))
            srv.listen(1)
            srv.settimeout(timeout)
        except OSError:
            srv = None

    with socket.create_connection((TTS_HOST, TTS_IN_PORT), timeout=timeout) as s:
        payload = json.dumps({"messageID": 3, "guid": "-1", "script": lua_script})
        s.sendall(payload.encode("utf-8"))

    reply_text = ""
    if srv is not None:
        try:
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(2.0)
                chunks = []
                while True:
                    try:
                        d = conn.recv(4096)
                        if not d:
                            break
                        chunks.append(d)
                    except socket.timeout:
                        break
                reply_text = b"".join(chunks).decode("utf-8", errors="replace")
        except socket.timeout:
            pass
        finally:
            srv.close()
    return reply_text


def lua_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r").replace("\n", "\\n")


def compute_side_layout(count, size_mult=1.0):
    if count <= 0:
        return 0.0, []
    desired_scale = PORTRAIT_BASE_SCALE * float(size_mult)
    max_span_per_card = (SIDE_Z_BAND - (count - 1) * SIDE_MIN_GAP) / float(count)
    max_scale = max(1.0, max_span_per_card / 2.0)
    eff_scale = round(min(desired_scale, max_scale), 3)
    if count == 1:
        return eff_scale, [0.0]
    card_h = 2.0 * eff_scale
    total_span = min(SIDE_Z_BAND - card_h, (count - 1) * (card_h + 2.2))
    step = total_span / float(count - 1)
    start_z = -total_span / 2.0
    zs = [round(start_z + i * step, 3) for i in range(count)]
    return eff_scale, zs


def show_scene_on_tts(image_url):
    u_esc = lua_escape(image_url)
    lua = f"""
for _, o in ipairs(getAllObjects()) do
  if o.getGMNotes() == "ANTIGRAVITY_SHOWCASE_SCENE" or o.getName() == "Antigravity_Showcase_Board" then
    o.destruct()
  end
end

local data = {{
  Name = "Custom_Token",
  Nickname = "",
  Description = "",
  GMNotes = "ANTIGRAVITY_SHOWCASE_SCENE",
  Locked = true,
  GridProjection = true,
  DragSelectable = false,
  Tooltip = false,
  Autoraise = false,
  Hands = false,
  Snap = false,
  MeasureMovement = false,
  LuaScript = "function onLoad() self.interactable = false end",
  CustomImage = {{
    ImageURL = "{u_esc}",
    ImageSecondaryURL = "",
    ImageScalar = 1,
    WidthScale = 0,
    CustomToken = {{
      Thickness = 0.1,
      MergeDistancePixels = 15,
      Stackable = false,
      StandUp = false,
    }},
  }},
  Transform = {{
    posX = 0, posY = {SCENE_POS_Y}, posZ = 0,
    rotX = 0, rotY = 0, rotZ = 0,
    scaleX = {SCENE_SCALE}, scaleY = 1, scaleZ = {SCENE_SCALE},
  }},
}}

local obj = spawnObjectData({{ data = data }})
{ 'printToColor("[Showcase] Szene aktiv (" .. obj.getGUID() .. ")", "Black", {0.7, 0.9, 1.0})' if get_debug_mode() else '' }
"""
    return send_tts_lua(lua)


def _build_portrait_entry(rel_path, urls=None, force_id=None):
    """Resolve a portrait rel_path into an ACTIVE_PORTRAITS entry dict, or None if missing."""
    abs_path = resolve_logical_rel_path(rel_path)
    if not abs_path or not os.path.isfile(abs_path):
        return None
    urls_map = urls if urls is not None else load_urls()
    cloud_url = urls_map.get(rel_path, "")
    title = read_image_title(abs_path) or os.path.splitext(os.path.basename(rel_path))[0]
    url = cloud_url if cloud_url else abs_path
    return {
        "id": force_id if force_id is not None else uuid.uuid4().hex[:8],
        "key": rel_path,
        "url": url,
        "title": title,
    }


def _scale_for_target_z(target_scale, ent):
    """Adjust uniform token scale so TTS Custom_Token Z-height stays constant regardless of aspect ratio.

    TTS normalizes Custom_Token area (~sqrt(w/h) width, ~sqrt(h/w) height), so multiplying
    scale by sqrt(w/h) keeps the resulting Z-axis height equal to target_scale.
    """
    rel_key = ent.get("key") if isinstance(ent, dict) else None
    abs_path = resolve_logical_rel_path(rel_key) if rel_key else None
    if abs_path and os.path.isfile(abs_path):
        w, h = read_image_dimensions(abs_path)
        if w > 0 and h > 0:
            factor = max(0.4, min(math.sqrt(w / float(h)), 2.5))
            return round(target_scale * factor, 3)
    return round(target_scale, 3)


def sync_portraits_to_tts(size_mult=1.0):
    settings = load_settings()
    spawn_specs = []

    for side_key, x_pos, rot_y in (("left", SIDE_X, -15.0), ("right", -SIDE_X, 15.0)):
        entries = ACTIVE_PORTRAITS[side_key]
        eff_scale, zs = compute_side_layout(len(entries), size_mult)
        for idx, (ent, z_pos) in enumerate(zip(entries, zs)):
            show_nm = get_show_name(ent["key"], settings)
            spawn_specs.append({
                "url": ent["url"],
                "title": ent["title"] if show_nm else "",
                "tooltip": "true" if show_nm else "false",
                "x": x_pos,
                "y": round(PORTRAIT_POS_Y + idx * 0.1, 2),
                "z": z_pos,
                "rot_y": rot_y,
                "scale": _scale_for_target_z(eff_scale, ent),
                "tag": f"ANTIGRAVITY_SHOWCASE_PORTRAIT_{side_key.upper()}_{ent['id']}",
            })

    if ACTIVE_PORTRAITS["center"] is not None:
        ent = ACTIVE_PORTRAITS["center"]
        c_scale = _scale_for_target_z(PORTRAIT_BASE_SCALE * 2.0 * float(size_mult), ent)
        show_nm = get_show_name(ent["key"], settings)
        spawn_specs.append({
            "url": ent["url"],
            "title": ent["title"] if show_nm else "",
            "tooltip": "true" if show_nm else "false",
            "x": 0.0,
            "y": PORTRAIT_POS_Y,
            "z": 0.0,
            "rot_y": 0.0,
            "scale": c_scale,
            "tag": "ANTIGRAVITY_SHOWCASE_PORTRAIT_CENTER",
        })

    items_lua = []
    for sp in spawn_specs:
        items_lua.append(
            f'  {{ url="{lua_escape(sp["url"])}", title="{lua_escape(sp["title"])}", tooltip={sp["tooltip"]}, '
            f'x={sp["x"]}, y={sp["y"]}, z={sp["z"]}, rotY={sp["rot_y"]}, scale={sp["scale"]}, tag="{sp["tag"]}" }}'
        )

    lua = f"""
for _, o in ipairs(getAllObjects()) do
  if string.sub(o.getGMNotes(), 1, 29) == "ANTIGRAVITY_SHOWCASE_PORTRAIT" then
    o.destruct()
  end
end

local items = {{
{",\n".join(items_lua)}
}}

for _, it in ipairs(items) do
  spawnObjectData({{
    data = {{
      Name = "Custom_Token",
      Nickname = it.title,
      Description = "",
      GMNotes = it.tag,
      Locked = true,
      Tooltip = it.tooltip,
      CustomImage = {{
        ImageURL = it.url,
        ImageSecondaryURL = "",
        ImageScalar = 1,
        WidthScale = 0,
        CustomToken = {{
          Thickness = 0.1,
          MergeDistancePixels = 5,
          Stackable = false,
          StandUp = false,
        }},
      }},
      Transform = {{
        posX = it.x, posY = it.y, posZ = it.z,
        rotX = 0, rotY = it.rotY, rotZ = 0,
        scaleX = it.scale, scaleY = 1, scaleZ = it.scale,
      }},
    }}
  }})
end

{ 'printToColor("[Showcase] Portraits aktualisiert (" .. tostring(#items) .. " aktiv)", "Black", {0.7, 0.9, 1.0})' if get_debug_mode(settings) else '' }
"""
    return send_tts_lua(lua)


def hide_scene_on_tts():
    dbg_line = 'printToColor("[Showcase] Szene ausgeblendet (" .. tostring(removed) .. ")", "Black", {0.7, 0.9, 1.0})' if get_debug_mode() else ""
    lua = f"""
local removed = 0
for _, o in ipairs(getAllObjects()) do
  if o.getGMNotes() == "ANTIGRAVITY_SHOWCASE_SCENE" or o.getName() == "Antigravity_Showcase_Board" then
    o.destruct()
    removed = removed + 1
  end
end
{dbg_line}
"""
    return send_tts_lua(lua)


def clear_all_portraits(size_mult=1.0):
    ACTIVE_PORTRAITS["left"] = []
    ACTIVE_PORTRAITS["center"] = None
    ACTIVE_PORTRAITS["right"] = []
    return sync_portraits_to_tts(size_mult)


ALLOWED_DICE_COLORS = [
    "#ffffff",  # Weiß
    "#e7e52c",  # Gelb
    "#21b19b",  # Türkis
    "#808080",  # Grau
    "#713b17",  # Braun
]


def _hex_to_rgb01(hex_color):
    h = _parse_hex_color(hex_color)
    if not h:
        h = random.choice(ALLOWED_DICE_COLORS)
    r = int(h[1:3], 16) / 255.0
    g = int(h[3:5], 16) / 255.0
    b = int(h[5:7], 16) / 255.0
    return round(r, 3), round(g, 3), round(b, 3)


def collect_scene_dice_items(rel_path):
    enemies = get_scene_enemies(rel_path)
    items = []
    standalone_seq = 0
    for item in enemies:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "group":
            members = item.get("items") or []
            has_alive = any(_parse_int(m.get("hp", 0), 0) > 0 for m in members if isinstance(m, dict))
            if not has_alive:
                continue
            items.append({
                "id": item.get("id"),
                "name": str(item.get("label") or "").strip() or "Gruppe",
                "initiative": item.get("initiative", 10),
                "dice_color": item.get("dice_color") or "",
            })
        else:
            lbl = str(item.get("label") or "").strip()
            if not lbl:
                standalone_seq += 1
            if _parse_int(item.get("hp", 0), 0) <= 0:
                continue
            items.append({
                "id": item.get("id"),
                "name": lbl or str(standalone_seq or 1),
                "initiative": item.get("initiative", 10),
                "dice_color": item.get("dice_color") or "",
            })
    return items


def spawn_all_ini_dice(entries, clear_existing=False):
    if not entries and not clear_existing:
        return ""
    lua_entries = []
    for ent in entries or []:
        eid_esc = lua_escape(str(ent.get("id") or ""))
        name_esc = lua_escape(str(ent.get("name") or "NPC"))
        try:
            init_val = int(ent.get("initiative", 10))
        except (TypeError, ValueError):
            init_val = 10
        face_val = max(1, min(20, init_val))
        explicit_hex = _parse_hex_color(ent.get("dice_color"))
        r_col, g_col, b_col = _hex_to_rgb01(explicit_hex)
        apply_color_on_update = "true" if explicit_hex else "false"
        lua_entries.append(
            f'{{ id = "{eid_esc}", name = "{name_esc}", face = {face_val}, '
            f'r = {r_col}, g = {g_col}, b = {b_col}, recolor = {apply_color_on_update} }}'
        )
    entries_lua = ",\n  ".join(lua_entries)
    clear_flag = "true" if clear_existing else "false"
    dbg = get_debug_mode()
    lua = f"""
local items = {{
  {entries_lua}
}}
local defaultRots = {{
  {{x=0,y=90,z=217}}, {{x=35,y=143,z=13}}, {{x=339,y=120,z=148}}, {{x=339,y=120,z=328}}, {{x=35,y=218,z=283}},
  {{x=291,y=300,z=58}}, {{x=35,y=143,z=193}}, {{x=0,y=270,z=79}}, {{x=291,y=300,z=238}}, {{x=35,y=218,z=103}},
  {{x=325,y=323,z=283}}, {{x=69,y=240,z=58}}, {{x=0,y=270,z=259}}, {{x=325,y=38,z=13}}, {{x=69,y=240,z=238}},
  {{x=325,y=323,z=103}}, {{x=21,y=60,z=148}}, {{x=21,y=60,z=328}}, {{x=325,y=38,z=193}}, {{x=0,y=90,z=37}}
}}

local function applyDiceFace(obj, val, yawOffset)
  local rv = obj.getRotationValues()
  if type(rv) ~= "table" or #rv < 20 then
    rv = {{}}
    for i = 1, 20 do
      rv[i] = {{ rotation = defaultRots[i], value = i }}
    end
  else
    for i = 1, #rv do
      rv[i].value = i
    end
  end
  obj.setRotationValues(rv)
  if rv[val] and rv[val].rotation then
    local baseRot = rv[val].rotation
    local finalRot = {{ x = baseRot.x, y = (baseRot.y + (yawOffset or 0)) % 360, z = baseRot.z }}
    obj.setRotation(finalRot)
  end
  obj.setValue(val)
end

local clearExisting = {clear_flag}
local existingMap = {{}}
local tmpl = nil
local anchor = nil
local diceCount = 0
for _, o in ipairs(getAllObjects()) do
  local gm = o.getGMNotes() or ""
  if string.sub(gm, 1, 21) == "ANTIGRAVITY_INI_DICE:" then
    if clearExisting then
      o.destruct()
    else
      existingMap[gm] = o
      diceCount = diceCount + 1
    end
  end
  if o.getGUID() == "4829d6" or o.getName() == "Ini Dice Monster Symbaroum" then
    tmpl = o
  end
  if string.find(gm, "_Upload", 1, true) ~= nil then
    anchor = o
  elseif anchor == nil and o.getName() == "Antigravity_Upload" then
    anchor = o
  end
end

if anchor == nil and {len(entries or [])} > 0 then
  anchor = spawnObjectData({{
    data = {{
      Name = "Custom_Token",
      Nickname = "",
      Description = "",
      GMNotes = "_Upload",
      Locked = false,
      Grid = true,
      Snap = true,
      DragSelectable = true,
      Autoraise = true,
      Sticky = true,
      Tooltip = false,
      GridProjection = false,
      Hands = false,
      CustomImage = {{
        ImageURL = "https://steamusercontent-a.akamaihd.net/ugc/10021064844784054182/4D38D3CB34E2C9C3AB1B7278F5A652C75CBB2E63/",
        ImageSecondaryURL = "",
        ImageScalar = 1.0,
        WidthScale = 0.0,
        CustomToken = {{
          Thickness = 0.200875163,
          MergeDistancePixels = 15.0,
          StandUp = false,
          Stackable = false,
        }},
      }},
      Transform = {{
        posX = 0.0, posY = 2.0, posZ = 0.0,
        rotX = 0.0, rotY = 0.0, rotZ = 0.0,
        scaleX = 3.675, scaleY = 1.0, scaleZ = 3.675,
      }},
    }}
  }})
end

local yaw = 0
if anchor ~= nil then
  yaw = (anchor.getRotation().y + 90) % 360
end

local reservedSpots = {{}}

local function isSpotFree(cx, cy, cz)
  local diceClearance = 1.45
  for _, sp in ipairs(reservedSpots) do
    local dx = sp.x - cx
    local dz = sp.z - cz
    local minDist = diceClearance + 0.75
    if (dx * dx + dz * dz) < (minDist * minDist) then
      return false
    end
  end
  for _, o in ipairs(getAllObjects()) do
    local ogm = o.getGMNotes() or ""
    if not (clearExisting and string.sub(ogm, 1, 21) == "ANTIGRAVITY_INI_DICE:") and (anchor == nil or o ~= anchor) and o.tag ~= "Board" then
      local oname = o.getName() or ""
      if oname ~= "The Kraken Table" and not string.find(oname, "Board", 1, true) then
        local op = o.getPosition()
        local b = o.getBounds()
        local topObjY = op.y
        local objR = 0.75
        if b and b.center and b.size then
          topObjY = b.center.y + (b.size.y * 0.5)
          objR = math.min(4.0, math.max(b.size.x, b.size.z) * 0.5)
        end
        if not (o.getLock() and topObjY < cy - 0.35) and math.abs(op.y - cy) < 2.2 then
          local minDist = diceClearance + objR
          local dx = op.x - cx
          local dz = op.z - cz
          if (dx * dx + dz * dz) < (minDist * minDist) then
            return false
          end
        end
      end
    end
  end
  return true
end

local function findFreeSpot()
  local step = 2.2
  if anchor ~= nil then
    local ap = anchor.getPosition()
    local bounds = anchor.getBounds()
    local topY = ap.y + 0.6
    if bounds and bounds.center and bounds.size then
      topY = bounds.center.y + (bounds.size.y * 0.5) + 0.55
    end
    local anchorRad = math.rad(anchor.getRotation().y)
    local rightX = math.cos(anchorRad)
    local rightZ = -math.sin(anchorRad)
    local fwdX = math.sin(anchorRad)
    local fwdZ = math.cos(anchorRad)
    for slot = 0, 59 do
      local col = (slot % 5) - 2
      local row = math.floor(slot / 5)
      local cx = ap.x + rightX * (col * step) + fwdX * (row * step)
      local cz = ap.z + rightZ * (col * step) + fwdZ * (row * step)
      if isSpotFree(cx, topY, cz) then
        return {{ x = cx, y = topY, z = cz }}
      end
    end
    local col = (diceCount % 5) - 2
    local row = math.floor(diceCount / 5)
    return {{
      x = ap.x + rightX * (col * step) + fwdX * (row * step),
      y = topY,
      z = ap.z + rightZ * (col * step) + fwdZ * (row * step),
    }}
  elseif tmpl ~= nil then
    local tp = tmpl.getPosition()
    for slot = 1, 40 do
      local cx = tp.x + slot * step
      if isSpotFree(cx, tp.y, tp.z) then
        return {{ x = cx, y = tp.y, z = tp.z }}
      end
    end
    return {{ x = tp.x + (diceCount + 1) * step, y = tp.y, z = tp.z }}
  else
    for slot = 1, 40 do
      local cx = -2.5 + slot * step
      if isSpotFree(cx, 2.29, 30.5) then
        return {{ x = cx, y = 2.29, z = 30.5 }}
      end
    end
    return {{ x = -2.5 + (diceCount + 1) * step, y = 2.29, z = 30.5 }}
  end
end

local spawnedN = 0
local updatedN = 0
for _, it in ipairs(items) do
  local targetNote = "ANTIGRAVITY_INI_DICE:" .. it.id
  local existing = existingMap[targetNote]
  if existing ~= nil then
    existing.setName(it.name)
    existing.setDescription("0")
    if it.recolor then
      existing.setColorTint({{ r = it.r, g = it.g, b = it.b }})
    end
    applyDiceFace(existing, it.face, yaw)
    updatedN = updatedN + 1
  else
    local pos = findFreeSpot()
    table.insert(reservedSpots, pos)
    diceCount = diceCount + 1
    local rot = {{ x = defaultRots[it.face].x, y = (defaultRots[it.face].y + yaw) % 360, z = defaultRots[it.face].z }}
    if tmpl ~= nil then
      local trv = tmpl.getRotationValues()
      if type(trv) == "table" and trv[it.face] and trv[it.face].rotation then
        rot = {{ x = trv[it.face].rotation.x, y = (trv[it.face].rotation.y + yaw) % 360, z = trv[it.face].rotation.z }}
      end
      local cloned = tmpl.clone({{ position = pos }})
      if cloned ~= nil then
        cloned.setName(it.name)
        cloned.setDescription("0")
        cloned.setGMNotes(targetNote)
        cloned.setLuaScript("")
        cloned.addTag("_iniDice")
        cloned.setColorTint({{ r = it.r, g = it.g, b = it.b }})
        applyDiceFace(cloned, it.face, yaw)
      end
    else
      local rvData = {{}}
      for i = 1, 20 do
        rvData[i] = {{ Rotation = defaultRots[i], Value = i }}
      end
      spawnObjectData({{
        data = {{
          Name = "Custom_Model",
          Nickname = it.name,
          Description = "0",
          GMNotes = targetNote,
          Tags = {{ "_iniDice" }},
          Value = it.face,
          RotationValues = rvData,
          ColorDiffuse = {{ r = it.r, g = it.g, b = it.b, a = 1 }},
          Transform = {{
            posX = pos.x, posY = pos.y, posZ = pos.z,
            rotX = rot.x, rotY = rot.y, rotZ = rot.z,
            scaleX = 0.75, scaleY = 0.75, scaleZ = 0.75,
          }},
          CustomMesh = {{
            MeshURL = "https://www.dropbox.com/s/0v7h6y4t6bm74f7/D20.obj?dl=1",
            DiffuseURL = "https://www.dropbox.com/s/7ikazv5ogz2qgxb/D20.tex.white.figures.png?dl=1",
            ColliderURL = "https://www.dropbox.com/s/a2jks3n093v279d/D20.collider.obj?dl=1",
            Convex = true,
            MaterialIndex = 1,
            TypeIndex = 2,
            CastShadows = true,
          }},
        }}
      }})
    end
    spawnedN = spawnedN + 1
  end
end
{ 'printToColor("[Showcase] Ini-Würfel: " .. tostring(spawnedN) .. " gespawnt, " .. tostring(updatedN) .. " aktualisiert", "Black", {0.7, 0.9, 1.0})' if dbg else '' }
"""
    return send_tts_lua(lua)


def spawn_or_update_ini_dice(enemy_id, dice_name, initiative=10, dice_color=""):
    return spawn_all_ini_dice([{
        "id": enemy_id,
        "name": dice_name,
        "initiative": initiative,
        "dice_color": dice_color,
    }])


def remove_all_ini_dice():
    dbg = get_debug_mode()
    lua = f"""
for _, o in ipairs(getAllObjects()) do
  local gm = o.getGMNotes() or ""
  if string.sub(gm, 1, 21) == "ANTIGRAVITY_INI_DICE:" then
    o.destruct()
  end
end
{ 'printToColor("[Showcase] Alle Ini-Würfel entfernt", "Black", {0.7, 0.9, 1.0})' if dbg else '' }
"""
    return send_tts_lua(lua)


def remove_ini_dice(enemy_id):
    eid_esc = lua_escape(str(enemy_id))
    dbg = get_debug_mode()
    lua = f"""
local targetNote = "ANTIGRAVITY_INI_DICE:{eid_esc}"
for _, o in ipairs(getAllObjects()) do
  if o.getGMNotes() == targetNote then
    o.destruct()
  end
end
{ 'printToColor("[Showcase] Ini-Würfel entfernt", "Black", {0.7, 0.9, 1.0})' if dbg else '' }
"""
    return send_tts_lua(lua)


def get_local_version():
    """Read local version string from version.json."""
    try:
        if os.path.isfile(VERSION_JSON):
            with open(VERSION_JSON, "r", encoding="utf-8") as f:
                data = json.load(f)
            ver = str(data.get("version") or "").strip()
            if ver:
                return ver
    except Exception:
        pass
    return "1.0.0"


def _parse_semver(ver_str):
    parts = re.findall(r"\d+", str(ver_str or ""))
    nums = [int(p) for p in parts[:4]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def check_for_updates():
    """Check version.json on GitHub main branch for a newer version."""
    local_ver = get_local_version()
    url = f"https://raw.githubusercontent.com/{UPDATE_REPO}/{UPDATE_BRANCH}/version.json?t={int(time.time())}"
    req = urllib.request.Request(url, headers={"User-Agent": "TTS-Showcase-Updater"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        remote = json.loads(raw)
        remote_ver = str(remote.get("version") or "").strip()
        if not remote_ver:
            return {"ok": False, "current_version": local_ver, "error": "Ungültige version.json auf GitHub."}
        return {
            "ok": True,
            "current_version": local_ver,
            "latest_version": remote_ver,
            "update_available": _parse_semver(remote_ver) > _parse_semver(local_ver),
            "notes": str(remote.get("notes") or "").strip(),
            "repo_url": f"https://github.com/{UPDATE_REPO}",
        }
    except urllib.error.HTTPError as e:
        return {"ok": False, "current_version": local_ver, "error": f"GitHub HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "current_version": local_ver, "error": str(e)}


def perform_self_update():
    """Download main branch ZIP from GitHub and atomically update allowed app files."""
    zip_url = f"https://github.com/{UPDATE_REPO}/archive/refs/heads/{UPDATE_BRANCH}.zip"
    req = urllib.request.Request(zip_url, headers={"User-Agent": "TTS-Showcase-Updater"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        zip_bytes = resp.read()

    updated = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
            if len(parts) < 2 or any(p in (".", "..") for p in parts):
                continue
            rel = "/".join(parts[1:])
            if rel not in UPDATE_ALLOWED_FILES:
                continue
            dest = os.path.abspath(os.path.join(TOOL_DIR, rel))
            if not dest.startswith(os.path.abspath(TOOL_DIR) + os.sep):
                continue
            data = zf.read(info.filename)
            tmp_dest = dest + ".upd_tmp"
            with open(tmp_dest, "wb") as f:
                f.write(data)
            os.replace(tmp_dest, dest)
            updated.append(rel)

    if not updated:
        raise RuntimeError("Keine Update-Dateien im GitHub-Archiv gefunden.")

    return {"ok": True, "updated_files": updated, "new_version": get_local_version()}


def public_state():
    gh = load_github_cfg()
    settings = load_settings()
    mc = get_music_cast_cfg(settings)
    return {
        "version": get_local_version(),
        "left": ACTIVE_PORTRAITS["left"],
        "center": ACTIVE_PORTRAITS["center"],
        "right": ACTIVE_PORTRAITS["right"],
        "max_per_side": MAX_PER_SIDE,
        "active_scene": ACTIVE_SCENE,
        "selected_scene": get_saved_selected_scene(settings),
        "ini_dice": sorted(ACTIVE_INI_DICE),
        "debug": get_debug_mode(settings),
        "folders": get_configured_folders(settings),
        "music_cast": {
            "enabled": bool(mc["url"] and mc["token"]),
            "url": mc["url"],
            "has_token": bool(mc["token"]),
        },
        "github": {
            "owner": gh["owner"],
            "repo": gh["repo"],
            "branch": gh["branch"],
            "has_token": bool(gh["token"]),
        },
    }


class ShowcaseHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > MAX_JSON_BODY_BYTES:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _is_same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        req_host = host_hdr.split(":")[0] if host_hdr else ""
        try:
            orig_host = (urllib.parse.urlparse(origin).hostname or "").strip().lower()
        except Exception:
            return False
        return bool(orig_host and req_host and orig_host == req_host)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            with open(INDEX_HTML, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif parsed.path == "/api/images":
            with STATE_LOCK:
                st = public_state()
            self._send_json(200, {"images": list_workspace_images(), "state": st})
        elif parsed.path == "/api/status":
            self._send_json(200, {"tts_connected": check_tts_reachable()})
        elif parsed.path == "/api/update-check":
            self._send_json(200, check_for_updates())
        elif parsed.path == "/api/music/state":
            try:
                data = _music_cast_request("GET", "/api/host/state")
                self._send_json(200, {"ok": True, **data})
            except Exception as e:
                self._send_json(200, {"ok": False, "error": str(e)})
        elif parsed.path == "/api/music/stream":
            mc = get_music_cast_cfg()
            if not mc["url"] or not mc["token"]:
                self.send_error(400, "Music Cast nicht konfiguriert")
                return
            stream_url = f"{mc['url']}/stream"
            req = urllib.request.Request(stream_url, headers={"x-auth-token": mc["token"]})
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with urllib.request.urlopen(req, timeout=10) as upstream:
                    self.send_response(200)
                    self.send_header("Content-Type", upstream.headers.get("Content-Type") or "audio/mpeg")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.end_headers()
                    read_fn = getattr(upstream, "read1", upstream.read)
                    while True:
                        chunk = read_fn(2048)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (ConnectionAbortedError, BrokenPipeError):
                pass
            except Exception:
                try:
                    self.send_error(502, "Music Cast Stream nicht erreichbar")
                except Exception:
                    pass
        elif parsed.path == "/api/browse-dirs":
            qs = urllib.parse.parse_qs(parsed.query)
            p = (qs.get("path") or [""])[0]
            self._send_json(200, list_browse_dirs(p))
        elif parsed.path == "/api/thumb":
            qs = urllib.parse.parse_qs(parsed.query)
            rel = (qs.get("path") or [""])[0]
            target = resolve_logical_rel_path(rel)
            if not target or not os.path.isfile(target):
                self.send_error(404)
                return
            ctype, _ = mimetypes.guess_type(target)
            with open(target, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif parsed.path == "/favicon.ico":
            ico_path = os.path.join(TOOL_DIR, "showcase.ico")
            if not os.path.isfile(ico_path):
                self.send_error(404)
                return
            with open(ico_path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/x-icon")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)

    def do_POST(self):
        global ACTIVE_SCENE
        if not self._is_same_origin():
            self._send_json(403, {"ok": False, "error": "Ungültiger Origin-Header"})
            return
        parsed = urllib.parse.urlparse(self.path)
        try:
            body = self._read_json()
            if parsed.path == "/api/url":
                rel_path = body["rel_path"]
                norm_url = normalize_cloud_url(body.get("cloud_url", ""))
                urls = load_urls()
                if norm_url:
                    urls[rel_path] = norm_url
                else:
                    urls.pop(rel_path, None)
                save_urls(urls)
                self._send_json(200, {"ok": True, "cloud_url": norm_url})
            elif parsed.path == "/api/no-github":
                rel_path = body["rel_path"]
                no_gh = bool(body.get("no_github", False))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["no_github"] = no_gh
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "no_github": no_gh})
            elif parsed.path == "/api/toggle-name":
                rel_path = body["rel_path"]
                show_name = bool(body.get("show_name", True))
                size_mult = float(body.get("size", 1.0))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["show_name"] = show_name
                settings[rel_path] = entry
                save_settings(settings)

                with STATE_LOCK:
                    is_active = (
                        any(x.get("key") == rel_path for x in ACTIVE_PORTRAITS["left"])
                        or any(x.get("key") == rel_path for x in ACTIVE_PORTRAITS["right"])
                        or (ACTIVE_PORTRAITS["center"] is not None and ACTIVE_PORTRAITS["center"].get("key") == rel_path)
                    )
                    reply = sync_portraits_to_tts(size_mult) if is_active else ""
                    st = public_state()
                self._send_json(200, {"ok": True, "show_name": show_name, "synced": is_active, "state": st, "reply": reply})
            elif parsed.path == "/api/debug":
                debug_on = bool(body.get("debug", False))
                settings = load_settings()
                settings["_debug"] = debug_on
                save_settings(settings)
                with STATE_LOCK:
                    st = public_state()
                self._send_json(200, {"ok": True, "debug": debug_on, "state": st})
            elif parsed.path == "/api/scene-cast":
                rel_path = body["rel_path"]
                cast_raw = body.get("cast", [])
                cast = [str(x) for x in cast_raw if isinstance(x, str)] if isinstance(cast_raw, list) else []
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["cast"] = cast
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "cast": cast})
            elif parsed.path == "/api/show":
                kind = body.get("kind")
                size_mult = float(body.get("size", 1.0))
                side = body.get("side", "center")
                if body.get("direct_url"):
                    url = normalize_cloud_url(body["direct_url"])
                    key = url
                    rel_path_for_scene = None
                    title = body.get("title") or "Portrait"
                    kind = kind or "scene"
                    mode = "url"
                else:
                    rel_path = body["rel_path"]
                    key = rel_path
                    rel_path_for_scene = rel_path
                    urls = load_urls()
                    cloud_url = urls.get(rel_path, "")
                    abs_path = resolve_logical_rel_path(rel_path)
                    if not abs_path:
                        self._send_json(400, {"ok": False, "error": f"Ungültiger Bildpfad: {rel_path}"})
                        return
                    kind = kind or ("scene" if rel_path.startswith("Scenes/") else "portrait")
                    title = body.get("title") or read_image_title(abs_path) or os.path.splitext(os.path.basename(rel_path))[0]
                    if body.get("force_local"):
                        url = abs_path
                        mode = "local"
                    elif cloud_url:
                        url = cloud_url
                        mode = "online"
                    else:
                        url = abs_path
                        mode = "local"

                if kind == "scene":
                    reply = show_scene_on_tts(url)
                    dice_items = collect_scene_dice_items(rel_path_for_scene) if rel_path_for_scene else []
                    spawn_all_ini_dice(dice_items, clear_existing=True)
                    with STATE_LOCK:
                        ACTIVE_SCENE = {"rel_path": rel_path_for_scene, "title": title}
                        save_active_scene_state(ACTIVE_SCENE)
                        ACTIVE_INI_DICE.clear()
                        for it in dice_items:
                            if it.get("id"):
                                ACTIVE_INI_DICE.add(it["id"])
                        if ACTIVE_PORTRAITS["left"] or ACTIVE_PORTRAITS["center"] or ACTIVE_PORTRAITS["right"]:
                            clear_all_portraits(size_mult)
                        st = public_state()
                    if rel_path_for_scene:
                        sc_music = get_scene_music(rel_path_for_scene)
                        mc_cfg = get_music_cast_cfg()
                        auto_track = sc_music["auto_track"]
                        if sc_music["auto_play"] and auto_track and mc_cfg["url"] and mc_cfg["token"]:
                            def _auto_play_music(fn=auto_track, cfg=mc_cfg):
                                try:
                                    _play_music_track_looped(fn, cfg=cfg)
                                except Exception:
                                    pass
                            threading.Thread(target=_auto_play_music, daemon=True).start()
                    self._send_json(200, {"ok": True, "kind": "scene", "mode": mode, "state": st, "reply": reply})
                else:
                    with STATE_LOCK:
                        if side in ("left", "right"):
                            already_on_target = any(x.get("key") == key for x in ACTIVE_PORTRAITS[side])
                            if not already_on_target and len(ACTIVE_PORTRAITS[side]) >= MAX_PER_SIDE:
                                self._send_json(400, {"ok": False, "error": f"Maximal {MAX_PER_SIDE} Portraits auf Seite '{side}' erreicht."})
                                return

                        # Remove from any previous slot so each portrait exists at most once on table
                        ACTIVE_PORTRAITS["left"] = [x for x in ACTIVE_PORTRAITS["left"] if x.get("key") != key]
                        ACTIVE_PORTRAITS["right"] = [x for x in ACTIVE_PORTRAITS["right"] if x.get("key") != key]
                        if ACTIVE_PORTRAITS["center"] and ACTIVE_PORTRAITS["center"].get("key") == key:
                            ACTIVE_PORTRAITS["center"] = None

                        entry = {"id": uuid.uuid4().hex[:8], "key": key, "url": url, "title": title}
                        if side in ("left", "right"):
                            ACTIVE_PORTRAITS[side].append(entry)
                        else:
                            entry["id"] = "center"
                            ACTIVE_PORTRAITS["center"] = entry
                        reply = sync_portraits_to_tts(size_mult)
                        st = public_state()
                    self._send_json(200, {"ok": True, "kind": "portrait", "side": side, "mode": mode, "state": st, "reply": reply})
            elif parsed.path == "/api/relayout":
                size_mult = float(body.get("size", 1.0))
                with STATE_LOCK:
                    reply = sync_portraits_to_tts(size_mult)
                    st = public_state()
                self._send_json(200, {"ok": True, "state": st, "reply": reply})
            elif parsed.path == "/api/hide":
                target = body.get("target", "all")
                side = body.get("side")
                pid = body.get("id")
                size_mult = float(body.get("size", 1.0))
                if target == "scene":
                    reply = hide_scene_on_tts()
                    remove_all_ini_dice()
                    with STATE_LOCK:
                        ACTIVE_SCENE = None
                        save_active_scene_state(None)
                        ACTIVE_INI_DICE.clear()
                        if ACTIVE_PORTRAITS["left"] or ACTIVE_PORTRAITS["center"] or ACTIVE_PORTRAITS["right"]:
                            clear_all_portraits(size_mult)
                        st = public_state()
                elif target == "portrait_item":
                    with STATE_LOCK:
                        if side == "center":
                            ACTIVE_PORTRAITS["center"] = None
                        elif side in ("left", "right"):
                            ACTIVE_PORTRAITS[side] = [x for x in ACTIVE_PORTRAITS[side] if x["id"] != pid]
                        reply = sync_portraits_to_tts(size_mult)
                        st = public_state()
                elif target == "portraits":
                    with STATE_LOCK:
                        reply = clear_all_portraits(size_mult)
                        st = public_state()
                else:
                    hide_scene_on_tts()
                    with STATE_LOCK:
                        ACTIVE_SCENE = None
                        save_active_scene_state(None)
                        reply = clear_all_portraits(size_mult)
                        st = public_state()
                self._send_json(200, {"ok": True, "state": st, "reply": reply})
            elif parsed.path == "/api/github-config":
                cfg = load_github_cfg()
                if "owner" in body:
                    cfg["owner"] = str(body["owner"]).strip()
                if "repo" in body:
                    cfg["repo"] = str(body["repo"]).strip()
                if "branch" in body:
                    cfg["branch"] = str(body["branch"]).strip() or "main"
                if body.get("clear_token"):
                    cfg["token"] = ""
                elif body.get("token"):
                    cfg["token"] = str(body["token"]).strip()
                save_github_cfg(cfg)
                with STATE_LOCK:
                    st = public_state()
                self._send_json(200, {"ok": True, "state": st})
            elif parsed.path == "/api/github-sync":
                rel_paths = body.get("rel_paths")
                res = github_sync_images(rel_paths if isinstance(rel_paths, list) else None)
                with STATE_LOCK:
                    st = public_state()
                self._send_json(200, {"ok": True, **res, "state": st})
            elif parsed.path == "/api/selected-scene":
                rel_path = save_selected_scene_state(body.get("rel_path"))
                self._send_json(200, {"ok": True, "selected_scene": rel_path})
            elif parsed.path == "/api/scene-order":
                order_raw = body.get("order", [])
                order = [str(x) for x in order_raw if isinstance(x, str)] if isinstance(order_raw, list) else []
                settings = load_settings()
                settings["_scene_order"] = order
                save_settings(settings)
                self._send_json(200, {"ok": True, "order": order})
            elif parsed.path == "/api/scene-hidden":
                rel_path = body["rel_path"]
                hidden = bool(body.get("hidden", False))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["hidden"] = hidden
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "hidden": hidden})
            elif parsed.path == "/api/scene-enemies":
                rel_path = body["rel_path"]
                clean = sanitize_scene_enemies(body.get("enemies", []))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["enemies"] = clean
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "enemies": clean})
            elif parsed.path == "/api/scene-show-hp":
                rel_path = body["rel_path"]
                show_hp = bool(body.get("show_hp", True))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["show_hp"] = show_hp
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "show_hp": show_hp})
            elif parsed.path == "/api/scene-music":
                rel_path = str(body.get("rel_path") or "").strip()
                if not rel_path:
                    self._send_json(400, {"ok": False, "error": "Szenen-Pfad fehlt."})
                    return
                clean = sanitize_scene_music(body.get("music"))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                entry["music"] = clean
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "music": clean})
            elif parsed.path == "/api/music/config":
                settings = load_settings()
                mc = get_music_cast_cfg(settings)
                if "url" in body:
                    mc["url"] = str(body.get("url") or "").strip().rstrip("/")
                if body.get("clear_token"):
                    mc["token"] = ""
                elif body.get("token"):
                    mc["token"] = str(body.get("token") or "").strip()
                settings["_music_cast"] = mc
                save_settings(settings)
                with STATE_LOCK:
                    st = public_state()
                self._send_json(200, {"ok": True, "state": st})
            elif parsed.path == "/api/music/play":
                filename = str(body.get("filename") or "").strip()
                if not filename:
                    self._send_json(400, {"ok": False, "error": "Dateiname fehlt."})
                    return
                res = _play_music_track_looped(filename)
                self._send_json(200, {"ok": True, **res})
            elif parsed.path == "/api/music/control":
                action = str(body.get("action") or "").strip().lower()
                if action not in ("pause", "resume", "stop"):
                    self._send_json(400, {"ok": False, "error": "Ungültige Aktion."})
                    return
                res = _music_cast_request("POST", f"/api/host/{action}", {})
                self._send_json(200, {"ok": True, **res})
            elif parsed.path == "/api/music/settings":
                payload = {}
                for k in ("fadeInSec", "fadeOutSec", "crossfadeSec"):
                    if k in body and body[k] is not None:
                        try:
                            payload[k] = max(0.0, min(20.0, float(body[k])))
                        except (TypeError, ValueError):
                            pass
                res = _music_cast_request("POST", "/api/host/settings", payload)
                self._send_json(200, {"ok": True, **res})
            elif parsed.path == "/api/scene-portrait-preset":
                rel_path = str(body.get("rel_path") or "").strip()
                if not rel_path:
                    self._send_json(400, {"ok": False, "error": "Szenen-Pfad fehlt."})
                    return
                clean = sanitize_portrait_preset(body.get("preset"))
                settings = load_settings()
                entry = settings.get(rel_path, {})
                if clean is None:
                    entry.pop("portrait_preset", None)
                else:
                    entry["portrait_preset"] = clean
                settings[rel_path] = entry
                save_settings(settings)
                self._send_json(200, {"ok": True, "rel_path": rel_path, "portrait_preset": clean})
            elif parsed.path == "/api/apply-portrait-preset":
                rel_path = str(body.get("rel_path") or "").strip()
                size_mult = float(body.get("size", 1.0))
                preset = get_scene_portrait_preset(rel_path) if rel_path else None
                if not preset:
                    self._send_json(400, {"ok": False, "error": "Kein Portrait-Preset für diese Szene gespeichert."})
                    return
                urls = load_urls()
                left_entries = []
                skipped = 0
                for key in preset["left"]:
                    ent = _build_portrait_entry(key, urls=urls)
                    if ent:
                        left_entries.append(ent)
                    else:
                        skipped += 1
                center_entry = None
                if preset["center"]:
                    center_entry = _build_portrait_entry(preset["center"], urls=urls, force_id="center")
                    if center_entry is None:
                        skipped += 1
                right_entries = []
                for key in preset["right"]:
                    ent = _build_portrait_entry(key, urls=urls)
                    if ent:
                        right_entries.append(ent)
                    else:
                        skipped += 1
                if not left_entries and not center_entry and not right_entries:
                    self._send_json(400, {"ok": False, "error": "Keine gültigen Portraits im Preset gefunden."})
                    return
                with STATE_LOCK:
                    ACTIVE_PORTRAITS["left"] = left_entries
                    ACTIVE_PORTRAITS["center"] = center_entry
                    ACTIVE_PORTRAITS["right"] = right_entries
                    reply = sync_portraits_to_tts(size_mult)
                    st = public_state()
                applied = len(left_entries) + (1 if center_entry else 0) + len(right_entries)
                self._send_json(200, {"ok": True, "state": st, "applied": applied, "skipped": skipped, "reply": reply})
            elif parsed.path == "/api/ini-dice/spawn":
                enemy_id = str(body.get("id") or "").strip()
                if not enemy_id:
                    self._send_json(400, {"ok": False, "error": "NPC-ID fehlt."})
                    return
                num = body.get("num")
                label = str(body.get("label") or "").strip()
                dice_name = label or (f"#{num}" if num else "NPC")
                initiative = body.get("initiative", 10)
                dice_color = _parse_hex_color(body.get("dice_color"))
                spawn_or_update_ini_dice(enemy_id, dice_name, initiative, dice_color)
                with STATE_LOCK:
                    ACTIVE_INI_DICE.add(enemy_id)
                    st = public_state()
                self._send_json(200, {"ok": True, "name": dice_name, "state": st})
            elif parsed.path == "/api/ini-dice/remove":
                enemy_id = str(body.get("id") or "").strip()
                if not enemy_id:
                    self._send_json(400, {"ok": False, "error": "NPC-ID fehlt."})
                    return
                remove_ini_dice(enemy_id)
                with STATE_LOCK:
                    ACTIVE_INI_DICE.discard(enemy_id)
                    st = public_state()
                self._send_json(200, {"ok": True, "state": st})
            elif parsed.path == "/api/ini-dice/spawn-all":
                raw_items = body.get("items", [])
                clean_items = []
                if isinstance(raw_items, list):
                    for it in raw_items:
                        if not isinstance(it, dict):
                            continue
                        eid = str(it.get("id") or "").strip()
                        if not eid:
                            continue
                        clean_items.append({
                            "id": eid,
                            "name": str(it.get("name") or "NPC").strip() or "NPC",
                            "initiative": it.get("initiative", 10),
                            "dice_color": _parse_hex_color(it.get("dice_color")),
                        })
                spawn_all_ini_dice(clean_items)
                with STATE_LOCK:
                    for it in clean_items:
                        ACTIVE_INI_DICE.add(it["id"])
                    st = public_state()
                self._send_json(200, {"ok": True, "count": len(clean_items), "state": st})
            elif parsed.path == "/api/ini-dice/remove-all":
                remove_all_ini_dice()
                with STATE_LOCK:
                    ACTIVE_INI_DICE.clear()
                    st = public_state()
                self._send_json(200, {"ok": True, "state": st})
            elif parsed.path == "/api/folders":
                scenes_dir = str(body.get("Scenes") or "Scenes").strip() or "Scenes"
                portraits_dir = str(body.get("Portraits") or "Portraits").strip() or "Portraits"
                settings = load_settings()
                settings["_folders"] = {"Scenes": scenes_dir, "Portraits": portraits_dir}
                save_settings(settings)
                with STATE_LOCK:
                    st = public_state()
                self._send_json(200, {"ok": True, "folders": st["folders"], "state": st})
            elif parsed.path == "/api/pick-folder":
                kind = str(body.get("kind") or "Scenes")
                current = str(body.get("current") or kind)
                title = f"Ordner für {kind} wählen"
                picked = pick_windows_folder(title, current)
                if picked is None:
                    self._send_json(200, {"ok": True, "cancelled": True})
                else:
                    self._send_json(200, {"ok": True, "cancelled": False, "path": picked})
            elif parsed.path == "/api/update-apply":
                res = perform_self_update()
                self._send_json(200, res)
                def _restart():
                    time.sleep(0.25)
                    args = [a for a in sys.argv if a not in ("--open", "--restarted")] + ["--restarted"]
                    subprocess.Popen([sys.executable] + args)
                    if _HTTP_SERVER is not None:
                        try:
                            _HTTP_SERVER.socket.close()
                        except Exception:
                            pass
                    os._exit(0)
                threading.Thread(target=_restart, daemon=True).start()
            elif parsed.path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                threading.Thread(target=lambda: (time.sleep(0.15), os._exit(0)), daemon=True).start()
            else:
                self.send_error(404)
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})


def _get_lan_ip():
    """Return the primary LAN IPv4 address for display, or None if unavailable."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return None


_HTTP_SERVER = None


def main():
    global ACTIVE_SCENE, SERVER_HOST, _HTTP_SERVER
    ACTIVE_SCENE = get_saved_active_scene()
    if "--lan" in sys.argv:
        SERVER_HOST = "0.0.0.0"
    open_browser = "--open" in sys.argv
    restarted = "--restarted" in sys.argv
    url = f"http://127.0.0.1:{SERVER_PORT}"
    server = None
    attempts = 15 if restarted else 1
    for attempt in range(attempts):
        try:
            server = http.server.ThreadingHTTPServer((SERVER_HOST, SERVER_PORT), ShowcaseHandler)
            break
        except OSError:
            if attempt < attempts - 1:
                time.sleep(0.2)
                continue
            if open_browser:
                webbrowser.open(url)
                return
            raise
    _HTTP_SERVER = server

    if sys.stdout:
        print(f"TTS Showcase running at {url}")
        if SERVER_HOST == "0.0.0.0":
            lan_ip = _get_lan_ip()
            if lan_ip:
                print(f"LAN access: http://{lan_ip}:{SERVER_PORT}")
        sys.stdout.flush()
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
