#!/usr/bin/env python3
"""
AIM // MEDIA LIBRARY & STYLE RESOLVER
Flache Album-Ordner-Verwaltung (1 Ebene unter music/library & music/inbox)
sowie Dateinamens-Zuordnung für Stil (1) CONSTRUCT und Stil (2) IBPV.
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "music" / "inbox"
LIBRARY = ROOT / "music" / "library"
RENDERS = ROOT / "renders"
CACHE = ROOT / "cache"
SHADERS = ROOT / "shaders"

AUDIO_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}

STYLE_CONSTRUCT = "1"
STYLE_IBPV = "2"
STYLE_LABELS = {
    STYLE_CONSTRUCT: "(1) CONSTRUCT",
    STYLE_IBPV: "(2) IBPV",
}

ALL_FOLDERS_KEY = "__ALL__"
ROOT_FOLDER_LABEL = "[UNSORTIERT / ROOT]"


def normalize_style(style: str | int | None) -> str:
    s = str(style or "1").strip().lower()
    if s in ("2", "ibpv", "pm"):
        return STYLE_IBPV
    return STYLE_CONSTRUCT


def render_filename(stem: str, res_key: str = "4k", style: str = "1", slice_tag: str = "_FULL") -> str:
    st = normalize_style(style)
    if st == STYLE_IBPV:
        return f"{stem}_ibpv_{res_key}60{slice_tag}.mp4"
    return f"{stem}_{res_key}60{slice_tag}.mp4"


def iter_audio_entries() -> list[tuple[Path, str, str]]:
    """
    Liefert sortierte Tupel (audio_path, album_folder, rel_key).
    album_folder == "" steht für Dateien direkt auf Root-Ebene von library/inbox.
    Tiefer verschachtelte Unterordner werden flach dem obersten Album-Ordner zugeordnet.
    """
    seen: set[tuple[str, str]] = set()
    entries: list[tuple[Path, str, str]] = []

    for base in (LIBRARY, INBOX):
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in AUDIO_EXTS:
                continue
            rel = p.relative_to(base)
            album = rel.parts[0] if len(rel.parts) > 1 else ""
            dedup_key = (album.lower(), p.stem.lower())
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            rel_key = f"{album}/{p.name}" if album else p.name
            entries.append((p, album, rel_key))

    entries.sort(key=lambda x: (x[1].lower(), x[0].stem.lower()))
    return entries


def resolve_audio_input(query: str) -> tuple[Path, str]:
    """Findet einen Track per Pfad, 'Album/Datei', Dateiname, Stem oder Teilstring."""
    q_path = Path(query)
    if q_path.is_file():
        for base in (LIBRARY, INBOX):
            try:
                rel = q_path.resolve().relative_to(base.resolve())
                return q_path, (rel.parts[0] if len(rel.parts) > 1 else "")
            except ValueError:
                pass
        return q_path, ""

    for base in (INBOX, LIBRARY):
        candidate = base / query
        if candidate.is_file():
            rel = candidate.relative_to(base)
            return candidate, (rel.parts[0] if len(rel.parts) > 1 else "")

    entries = iter_audio_entries()
    q_low = query.strip().lower()

    for p, album, rel_key in entries:
        if q_low in (rel_key.lower(), p.name.lower(), p.stem.lower()):
            return p, album

    for p, album, rel_key in entries:
        if q_low in rel_key.lower() or q_low in p.stem.lower():
            return p, album

    raise FileNotFoundError(f"Kein Audio-Track für '{query}' in music/inbox oder music/library gefunden.")


def move_from_inbox(audio_path: Path) -> Path:
    """Verschiebt einen Track nach dem Rendern aus inbox/ nach library/ und erhält den Album-Ordner."""
    try:
        rel = audio_path.resolve().relative_to(INBOX.resolve())
    except ValueError:
        return audio_path

    album = rel.parts[0] if len(rel.parts) > 1 else ""
    dest_dir = (LIBRARY / album) if album else LIBRARY
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / audio_path.name

    shutil.move(str(audio_path), str(dest_path))

    # Leere Inbox-Unterordner sauber aufräumen
    parent = audio_path.parent
    while parent != INBOX and parent.exists():
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent

    return dest_path