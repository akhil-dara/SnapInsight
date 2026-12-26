"""An evidence folder whose Memories database has a My Eyes Only vault.  Every value is invented."""
import os
import sqlite3

from test_vault import (CREATE, HASH_4821, ITEM_IV, ITEM_KEY, MASTER_IV, MASTER_KEY, OTHER_IV, OTHER_KEY, PUT, WRAPPED_IV,
                        WRAPPED_KEY)

T0 = 1_750_000_000_000
BO = "EgkyAQhIAlAcYAE%3D"


def address(object_id: str, bucket: str = "h", host: str = "cf-st.sc-cdn.net") -> str:
    return f"https://{host}/{bucket}/{object_id}?bo={BO}&uc=28"


OBJECTS = {name: f"{name}{'x' * (21 - len(name))}" for name in
           ("plainmedia", "plainthumb", "plainoverlay", "vaultmedia", "vaultthumb", "onlywrapped", "oldoriginal")}


def build(folder: str, vault: bool = True, clear_key_of_copy: str = ITEM_KEY, record=(HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n")) -> str:
    """-> the evidence folder.  Three saved snaps: an ordinary one, one moved to the vault (its original is kept,
    marked deleted, as the app does), and a vault item whose key exists only in wrapped form."""
    root = os.path.join(folder, "evidence", "com.snapchat.android")
    os.makedirs(os.path.join(root, "databases"))
    con = sqlite3.connect(os.path.join(root, "databases", "memories.db"))
    con.executescript("""
        create table memories_entry(_id text primary key, snap_ids blob, create_time integer, status integer, title text,
                                    is_private integer, source integer);
        create table memories_snap(_id text primary key, media_id text, media_type integer, create_time integer,
            snap_capture_time integer, time_zone_id text, width integer, height integer, duration real, memories_entry_id text,
            has_location integer, latitude real, longitude real, has_deleted integer, is_infinite_duration integer,
            copy_from_snap_id text, media_key text, media_iv text, encrypted_media_key text, encrypted_media_iv text,
            thumbnail_download_url text, overlay_download_url text, is_favorite integer);
        create table memories_media(_id text primary key, size integer, format text, download_url text);
    """)
    if vault:
        con.execute(CREATE)
        if record:
            con.execute(PUT, record)
    con.executemany("insert into memories_entry values(?,?,?,?,?,?,?)", [
        ("entry-plain", b"", T0, 4, None, 0, 0), ("entry-vault", b"", T0 + 1000, 4, None, 1, 0), ("entry-wrapped", b"", T0 + 2000, 4, None, 1, 0)])
    snap = ("insert into memories_snap(_id, media_id, media_type, create_time, snap_capture_time, time_zone_id, width, height, duration, "
            "memories_entry_id, has_deleted, is_infinite_duration, copy_from_snap_id, media_key, media_iv, encrypted_media_key, "
            "encrypted_media_iv, thumbnail_download_url, overlay_download_url, is_favorite) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    con.executemany(snap, [
        ("snap-plain", "media-plain", 0, T0, T0 - 500, "Europe/Lisbon", 1080, 1920, 3.0, "entry-plain", 0, 1, None,
         OTHER_KEY, OTHER_IV, None, None, address(OBJECTS["plainthumb"], "u", "bolt-gcdn.sc-cdn.net"), address(OBJECTS["plainoverlay"]), 1),
        ("snap-original", "media-original", 0, T0 + 1000, T0 + 500, "Europe/Lisbon", 1080, 1920, 5.0, "entry-vault", 1, 0, None,
         ITEM_KEY, ITEM_IV, None, None, None, None, 0),
        ("snap-vault", "media-vault", 0, T0 + 1000, T0 + 500, "Europe/Lisbon", 1080, 1920, 5.0, "entry-vault", 0, 0, "snap-original",
         clear_key_of_copy, ITEM_IV, WRAPPED_KEY + "\n", WRAPPED_IV + "\n", address(OBJECTS["vaultthumb"]), None, 1),
        ("snap-wrapped", "media-wrapped", 1, T0 + 2000, T0 + 1500, "Europe/Lisbon", 720, 1280, 9.5, "entry-wrapped", 0, 0, None,
         None, None, WRAPPED_KEY + "\n", WRAPPED_IV + "\n", None, None, 0)])
    con.executemany("insert into memories_media values(?,?,?,?)", [
        ("media-plain", 416, "image_jpeg", address(OBJECTS["plainmedia"])), ("media-original", 416, "image_jpeg", address(OBJECTS["oldoriginal"])),
        ("media-vault", 416, "image_jpeg", address(OBJECTS["vaultmedia"])), ("media-wrapped", 2048, "video_avc", address(OBJECTS["onlywrapped"]))])
    con.commit()
    con.close()
    return os.path.join(folder, "evidence")
