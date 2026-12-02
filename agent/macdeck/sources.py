"""Le sorgenti dello stato che il display mostra: una funzione decorata per
ciascuna.

Aggiungere una sorgente = una funzione con @source. Nessun altro punto del
codice va toccato: StateProbe le esegue tutte con la loro cadenza, la GUI
elenca le chiavi con known_keys(), lo snapshot vuoto si compone da solo.

Due regole che valgono per tutte:

- una sonda con `app=` gira SOLO se una di quelle app e' in esecuzione.
  `tell application "Mail"` lancerebbe Mail se fosse chiuso, e un deck che
  apre applicazioni per conto suo non e' accettabile;
- una sonda che fallisce restituisce None (o solleva): StateProbe tiene
  l'ultimo valore noto, e dopo tre fallimenti torna al valore vuoto.
"""

from __future__ import annotations

import json
import re
import shlex
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import psutil
import yaml

from . import paths
from .executor import Executor

LSAPPINFO = "/usr/bin/lsappinfo"


@dataclass(frozen=True)
class ProbeContext:
    """Quello che una sonda puo' sapere senza interrogare nulla.

    `running` contiene nomi e bundle id delle app GUI in esecuzione, in
    minuscolo. `last` e' l'ultimo valore restituito da QUESTA sonda.
    """

    running: frozenset[str]
    now: float
    root: Path | None = None
    last: dict = field(default_factory=dict)


Probe = Callable[[Executor, ProbeContext], "dict | None"]


@dataclass(frozen=True)
class Source:
    name: str
    fn: Probe
    empty: dict
    every: float
    app: tuple[str, ...]


REGISTRY: dict[str, Source] = {}


def source(name: str, *, empty: dict, every: float = 1.0,
           app: tuple[str, ...] | list[str] = ()):
    def deco(fn: Probe) -> Probe:
        REGISTRY[name] = Source(
            name=name, fn=fn, empty=dict(empty), every=float(every),
            app=tuple(a.lower() for a in app),
        )
        return fn

    return deco


def known_keys(registry: dict[str, Source] | None = None) -> list[str]:
    reg = REGISTRY if registry is None else registry
    return sorted(f"{s.name}.{k}" for s in reg.values() for k in s.empty)


def empty_snapshot(registry: dict[str, Source] | None = None) -> dict:
    reg = REGISTRY if registry is None else registry
    return {s.name: dict(s.empty) for s in reg.values()}


# --------------------------------------------------------- app in esecuzione

_LIST_NAME = re.compile(r'^\s*\d+\)\s+"([^"]+)"')
_LIST_BUNDLE = re.compile(r'bundleID="([^"]+)"')


def running_apps(ex: Executor) -> frozenset[str]:
    """Nomi e bundle id delle app GUI in esecuzione, in minuscolo.

    `lsappinfo list` costa ~40 ms e non passa da AppleScript ne' dal
    permesso Accessibilita'. I bundle id ci sono perche' i nomi visibili
    sono localizzati ("Calendario") e cambiano con la lingua del Mac.
    """
    r = ex.run([LSAPPINFO, "list"], timeout=3.0)
    if not r.ok:
        return frozenset()
    found: set[str] = set()
    for line in r.out.splitlines():
        m = _LIST_NAME.match(line)
        if m:
            found.add(m.group(1).lower())
        m = _LIST_BUNDLE.search(line)
        if m:
            found.add(m.group(1).lower())
    return frozenset(found)


# ------------------------------------------------------------ sonde di base

MEDIA_PLAYERS = ("Spotify", "Music")

VOLUME_SCRIPT = (
    "set s to (get volume settings)\n"
    "return (output volume of s as text) & linefeed & "
    "(output muted of s as text)"
)


def _media_script() -> str:
    """Nove righe per player: app, playing, titolo, artista, album, durata in
    ms, shuffle, ripeti, volume. Music misura la durata in secondi e chiama
    le cose con altri nomi: si normalizza qui, dentro lo script, cosi' il
    parser vede una forma sola."""
    dettagli = {
        "Spotify": (
            "(album of current track) & linefeed & "
            "(duration of current track) & linefeed & "
            "(shuffling as text) & linefeed & (repeating as text) & linefeed & "
            "(sound volume as text)"
        ),
        "Music": (
            "(album of current track) & linefeed & "
            "(((duration of current track) * 1000) as integer) & linefeed & "
            "(shuffle enabled as text) & linefeed & "
            "((song repeat is not off) as text) & linefeed & "
            "(sound volume as text)"
        ),
    }
    branches = []
    for i, player in enumerate(MEDIA_PLAYERS):
        keyword = "if" if i == 0 else "else if"
        branches.append(
            f'{keyword} running_apps contains "{player}" then\n'
            f'    tell application "{player}"\n'
            f'        set out to "{player}" & linefeed\n'
            "        if player state is playing then\n"
            '            set out to out & "true" & linefeed\n'
            "        else\n"
            '            set out to out & "false" & linefeed\n'
            "        end if\n"
            "        set out to out & (name of current track) & linefeed & "
            "(artist of current track) & linefeed & "
            f"{dettagli[player]}\n"
            "        return out\n"
            "    end tell"
        )
    return (
        'tell application "System Events" to '
        "set running_apps to name of every process\n"
        + "\n".join(branches)
        + '\nelse\n    return "none"\nend if'
    )


MEDIA_SCRIPT = _media_script()


@source("volume", empty={"level": None, "muted": None}, every=1.0)
def volume(ex: Executor, ctx: ProbeContext) -> dict | None:
    r = ex.osascript(VOLUME_SCRIPT)
    if not r.ok:
        return None
    parts = r.out.strip().splitlines()
    if len(parts) < 2:
        return None
    try:
        level = int(float(parts[0].strip()))
    except ValueError:
        return None
    return {"level": level, "muted": parts[1].strip().lower() == "true"}


# Nota sul dominio: su macOS recente MediaRemote e' chiuso, quindi non
# esiste un 'now playing' di sistema leggibile senza helper esterni.
# Si interrogano i player noti. L'audio da browser non e' visibile:
# e' un limite dichiarato, non un bug.
def _mmss(ms) -> str | None:
    try:
        sec = int(float(ms)) // 1000
    except (TypeError, ValueError):
        return None
    return f"{sec // 60}:{sec % 60:02d}"


def _int_or_none(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


@source("media", empty={"app": None, "playing": False, "title": None,
                        "artist": None, "album": None, "duration": None,
                        "shuffle": False, "repeat": False, "volume": None},
        every=2.0)
def media(ex: Executor, ctx: ProbeContext) -> dict | None:
    # Nessun `app=`: lo script controlla da se' quali player sono aperti e
    # non ne lancia nessuno. Niente posizione nel brano: cambierebbe ogni
    # secondo e farebbe ridisegnare lo schermo a ogni poll.
    r = ex.osascript(MEDIA_SCRIPT)
    if not r.ok:
        return None
    lines = r.out.strip().splitlines()
    if not lines or lines[0].strip() == "none":
        return {}
    padded = [x.strip() for x in (lines + [""] * 9)[:9]]
    return {
        "app": padded[0] or None,
        "playing": padded[1].lower() == "true",
        "title": padded[2] or None,
        "artist": padded[3] or None,
        "album": padded[4] or None,
        "duration": _mmss(padded[5]) if padded[5] else None,
        "shuffle": padded[6].lower() == "true",
        "repeat": padded[7].lower() == "true",
        "volume": _int_or_none(padded[8]) if padded[8] else None,
    }


@source("system", empty={"cpu": None, "ram": None, "battery": None,
                         "charging": None}, every=2.0)
def system(ex: Executor, ctx: ProbeContext) -> dict:
    battery = psutil.sensors_battery()
    return {
        "cpu": round(psutil.cpu_percent(interval=None), 1),
        "ram": round(psutil.virtual_memory().percent, 1),
        "battery": round(battery.percent) if battery else None,
        "charging": bool(battery.power_plugged) if battery else None,
    }


# ------------------------------------------------------- app in primo piano

_INFO_PAIR = re.compile(r'^"([^"]+)"="(.*)"\s*$')


def parse_lsappinfo_info(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = _INFO_PAIR.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


@source("front", empty={"app": None, "name": None, "bundle": None,
                        "changed": False}, every=1.0)
def front(ex: Executor, ctx: ProbeContext) -> dict | None:
    """L'app in primo piano, con tre nomi.

    Tre perche' non coincidono: iTerm ha eseguibile `iTerm2`, nome visibile
    `iTerm`, bundle `com.googlecode.iterm2`; Calendar si presenta come
    "Calendario" su un Mac in italiano. `app:` nel layout puo' usare uno
    qualunque dei tre.

    `lsappinfo` invece di System Events: ~10 ms contro ~300, e non passa dal
    permesso Accessibilita'.
    """
    r = ex.run([LSAPPINFO, "front"], timeout=2.0)
    asn = r.out.strip() if r.ok else ""
    if not asn:
        return None
    r = ex.run([LSAPPINFO, "info", "-only", "name,bundleid,executablepath", asn],
               timeout=2.0)
    if not r.ok:
        return None
    info = parse_lsappinfo_info(r.out)
    exe = info.get("CFBundleExecutablePath") or ""
    name = info.get("LSDisplayName") or None
    app = exe.rsplit("/", 1)[-1] or name
    bundle = info.get("CFBundleIdentifier") or None
    if not app and not bundle:
        return None
    return {
        "app": app,
        "name": name,
        "bundle": bundle,
        "changed": (bundle or app) != (ctx.last.get("bundle") or ctx.last.get("app")),
    }


# ------------------------------------------------------------------ Mail

MAIL_SCRIPT = """\
tell application "Mail"
    set n to unread count of inbox
    set s to ""
    set m to ""
    if (count of messages of inbox) > 0 then
        set s to subject of message 1 of inbox
        set m to sender of message 1 of inbox
    end if
    return (n as text) & linefeed & s & linefeed & m & linefeed & (count of messages of drafts mailbox)
end tell"""

_SENDER = re.compile(r"^\s*\"?([^\"<]*?)\"?\s*<([^>]+)>\s*$")


def _sender_name(raw: str) -> str | None:
    """'Nome Cognome <a@b.it>' -> 'Nome Cognome'; senza nome resta l'indirizzo."""
    raw = raw.strip()
    if not raw:
        return None
    m = _SENDER.match(raw)
    if not m:
        return raw
    return m.group(1).strip() or m.group(2).strip()


@source("mail", empty={"unread": None, "latest_subject": None,
                       "latest_sender": None, "drafts": None},
        every=5.0, app=("com.apple.mail",))
def mail(ex: Executor, ctx: ProbeContext) -> dict | None:
    r = ex.osascript(MAIL_SCRIPT)
    if not r.ok:
        return None
    lines = [x.strip() for x in (r.out.split("\n") + [""] * 4)[:4]]
    try:
        unread = int(lines[0])
    except ValueError:
        return None
    return {
        "unread": unread,
        "latest_subject": lines[1] or None,
        "latest_sender": _sender_name(lines[2]),
        "drafts": _int_or_none(lines[3]) if lines[3] else None,
    }


# ----------------------------------------------------------------- Slack

# Slack non ha un dizionario AppleScript per i non letti. Il numero rosso
# sull'icona del Dock e' pero' un attributo di Accessibilita' leggibile:
# "missing value" quando il badge non c'e'. Best effort dichiarato.
SLACK_BADGE_SCRIPT = (
    'tell application "System Events" to tell process "Dock" to '
    'return value of attribute "AXStatusLabel" of UI element "Slack" of list 1'
)


@source("slack", empty={"badge": None}, every=5.0,
        app=("com.tinyspeck.slackmacgap",))
def slack(ex: Executor, ctx: ProbeContext) -> dict | None:
    r = ex.osascript(SLACK_BADGE_SCRIPT)
    if not r.ok:
        return None
    badge = r.out.strip()
    if not badge or badge == "missing value":
        return {"badge": None}
    return {"badge": badge}


# -------------------------------------------------------------- Calendar

# Gira solo con Calendar aperto (app=), e la pagina Calendar si vede solo
# con Calendar davanti: quindi in pratica sempre. Il confronto testuale
# "HH:MM<tab>titolo" trova il primo evento perche' HH:MM ordina bene come
# stringa. Gli eventi in corso e quelli di tutto il giorno (inizio 00:00)
# restano fuori: "prossimo" vuol dire che deve ancora cominciare.
CALENDAR_SCRIPT = """\
tell application "Calendar"
    set adesso to current date
    set fine to adesso - (time of adesso) + 1 * days
    set n to 0
    set primo to ""
    repeat with c in calendars
        set evs to (every event of c whose start date >= adesso and start date < fine)
        repeat with e in evs
            set n to n + 1
            set t to start date of e
            set hh to text -2 thru -1 of ("0" & (hours of t))
            set mm to text -2 thru -1 of ("0" & (minutes of t))
            set riga to hh & ":" & mm & tab & (summary of e)
            if primo is "" or riga < primo then set primo to riga
        end repeat
    end repeat
    return (n as text) & linefeed & primo
end tell"""


@source("calendar", empty={"next": None, "next_at": None, "count_today": None},
        every=60.0, app=("com.apple.ical",))
def calendar(ex: Executor, ctx: ProbeContext) -> dict | None:
    r = ex.osascript(CALENDAR_SCRIPT, timeout=10.0)
    if not r.ok:
        return None
    lines = r.out.split("\n")
    try:
        count = int(lines[0].strip())
    except (IndexError, ValueError):
        return None
    primo = lines[1] if len(lines) > 1 else ""
    if "\t" not in primo:
        return {"next": None, "next_at": None, "count_today": count}
    ora, titolo = primo.split("\t", 1)
    return {"next": titolo.strip() or None, "next_at": ora.strip() or None,
            "count_today": count}


# ----------------------------------------------------------- Claude Code

CLAUDE_STALE_S = 30 * 60      # oltre, la sessione non conta come viva
CLAUDE_PURGE_S = 24 * 3600    # oltre, il file si cancella
PGREP = "/usr/bin/pgrep"
GIT = "/usr/bin/git"


def newest_claude_file(dir_: Path) -> Path | None:
    files = [p for p in dir_.glob("*.json") if p.is_file()]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def _purge_old(dir_: Path, now: float) -> None:
    for p in dir_.glob("*.json"):
        try:
            if now - p.stat().st_mtime > CLAUDE_PURGE_S:
                p.unlink()
        except OSError:
            pass


CLAUDE_EMPTY = {"alive": False, "model": None, "remaining": None, "used": None,
                "dir": None, "branch": None, "session": None,
                "session_used": None, "week_used": None,
                "session_resets": None, "week_resets": None,
                "lines_added": None, "lines_removed": None, "lines": None,
                "duration": None, "api_duration": None}


def _percent(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _local_hhmm(epoch) -> str | None:
    """Un istante Unix come ora locale 'HH:MM', per la didascalia del reset."""
    try:
        return time.strftime("%H:%M", time.localtime(float(epoch)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


_GIORNI = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")


def _local_day_hhmm(epoch) -> str | None:
    """Un istante Unix come 'gio 19:00' in locale: per un reset a giorni di
    distanza, dove la sola ora sarebbe ambigua."""
    try:
        t = time.localtime(float(epoch))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return f"{_GIORNI[t.tm_wday]} {t.tm_hour:02d}:{t.tm_min:02d}"


def _dur(ms) -> str | None:
    """Millisecondi come durata compatta: '1h 23m', '23m', '45s'."""
    try:
        sec = int(float(ms)) // 1000
    except (TypeError, ValueError):
        return None
    if sec < 0:
        return None
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m"
    return f"{s}s"


# ---- limiti dell'account

# La finestra di cinque ore e quella di sette giorni sono dell'ACCOUNT, non
# della sessione: valgono uguali nel terminale, in Orca e nell'app desktop.
# La statusLine pero' esiste solo nel terminale, quindi chi lavora altrove
# lascerebbe le barre vuote. Le chiediamo allo stesso endpoint che usa
# `/usage` di Claude Code, col token che Claude Code tiene nel Portachiavi.
#
# Tre limiti voluti:
# - il token si legge e basta: mai rinnovato (rinnovarlo ruoterebbe il
#   refresh token sotto i piedi di Claude Code) e mai scritto su disco;
# - parte solo verso api.anthropic.com, in un header e non in argv, dove
#   `ps` lo mostrerebbe a chiunque;
# - l'endpoint non e' documentato: se cambia, le chiavi tornano a quelle
#   della statusLine o restano vuote. Nient'altro si rompe.
SECURITY = "/usr/bin/security"
KEYCHAIN_SERVICE = "Claude Code-credentials"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
USAGE_BETA = "oauth-2025-04-20"
USAGE_EVERY_S = 120.0         # un tentativo ogni due minuti, riuscito o no
USAGE_KEEP_S = 15 * 60        # oltre, l'ultima risposta buona non vale piu'

_usage: dict = {"at": -1e12, "ok_at": -1e12, "value": None}


def reset_account_usage() -> None:
    _usage.update(at=-1e12, ok_at=-1e12, value=None)


def http_get_json(url: str, headers: dict, timeout: float = 4.0) -> dict | None:
    """GET che non solleva mai. Unico punto dell'agent che esce dalla LAN."""
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
    except Exception:  # noqa: BLE001 - rete assente, 401, JSON rotto: tutto None
        return None
    return data if isinstance(data, dict) else None


def _oauth_token(ex: Executor, now: float) -> str | None:
    r = ex.run([SECURITY, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
               timeout=3.0)
    if not r.ok:
        return None
    try:
        oauth = json.loads(r.out).get("claudeAiOauth") or {}
    except (ValueError, AttributeError):
        return None
    token = oauth.get("accessToken")
    if not token or not isinstance(token, str):
        return None
    # Scaduto: lo rinnovera' Claude Code alla prossima sessione. Mandarlo
    # comunque sarebbe un 401 garantito ogni due minuti.
    scade = _percent(oauth.get("expiresAt"))
    if scade is not None and scade / 1000.0 <= now:
        return None
    return token


def _iso_epoch(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _fetch_usage(ex: Executor, now: float) -> dict | None:
    token = _oauth_token(ex, now)
    if token is None:
        return None
    data = http_get_json(USAGE_URL, {
        "Authorization": f"Bearer {token}",
        "anthropic-beta": USAGE_BETA,
        "Accept": "application/json",
        "User-Agent": "macdeck",
    })
    if data is None:
        return None
    cinque = data.get("five_hour") if isinstance(data.get("five_hour"), dict) else {}
    sette = data.get("seven_day") if isinstance(data.get("seven_day"), dict) else {}
    out = {
        "session_used": _percent(cinque.get("utilization")),
        "week_used": _percent(sette.get("utilization")),
        "session_resets": _local_hhmm(_iso_epoch(cinque.get("resets_at"))),
        "week_resets": _local_day_hhmm(_iso_epoch(sette.get("resets_at"))),
    }
    # Una risposta 200 senza nessuna delle due finestre e' una forma che non
    # conosciamo: meglio il ripiego che quattro None presi per buoni.
    if out["session_used"] is None and out["week_used"] is None:
        return None
    return out


def account_usage(ex: Executor, now: float) -> dict | None:
    """Utilizzo del piano, o None se non si riesce a sapere.

    La sonda gira ogni cinque secondi ma la rete si tocca ogni due minuti:
    nel mezzo vale l'ultima risposta, che dopo un quarto d'ora di fallimenti
    si butta (un reset passato lascerebbe in mostra un numero falso).
    """
    if now - _usage["at"] >= USAGE_EVERY_S:
        _usage["at"] = now
        fresh = _fetch_usage(ex, now)
        if fresh is not None:
            _usage.update(value=fresh, ok_at=now)
    if _usage["value"] is not None and now - _usage["ok_at"] <= USAGE_KEEP_S:
        return dict(_usage["value"])
    return None


# ---- sessioni senza statusLine: i transcript

# Orca lancia `claude --output-format stream-json`, senza interfaccia e quindi
# senza statusLine: di quelle sessioni l'unica traccia su disco e' il
# transcript in ~/.claude/projects. Se ne legge la coda, e solo i metadati
# dell'ultima risposta (modello, token del prompt, cartella, branch): mai il
# testo. Il contesto usato e' una STIMA: il transcript non dice quanto e'
# grande la finestra, la si impara dalla statusLine quando capita di vederla.
CLAUDE_STICKY_S = 90.0        # una sessione attiva non si lascia per un'altra
STATUS_LAG_S = 120.0          # statusLine piu' vecchia del transcript di cosi' tanto: non fa fede
TRANSCRIPT_TAILS = (256 * 1024, 2 * 1024 * 1024, 16 * 1024 * 1024)
WINDOW_DEFAULT = 200_000
WINDOW_LARGE = 1_000_000

_transcript_cache: dict = {}     # (path, mtime, size) -> metadati, una voce sola
_transcript_start: dict = {}     # path -> istante del primo evento
_MAI = object()
_windows: dict = {"root": _MAI, "map": {}}     # root per cui la mappa e' stata letta


def _files_by_session(paths_: list[Path]) -> dict[str, tuple[float, Path]]:
    out: dict[str, tuple[float, Path]] = {}
    for p in paths_:
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if p.stem not in out or m > out[p.stem][0]:
            out[p.stem] = (m, p)
    return out


def _transcripts(dir_: Path) -> dict[str, tuple[float, Path]]:
    """Un transcript per sessione: <progetto>/<sessione>.jsonl. Quelli dei
    subagenti stanno piu' in profondita' e restano fuori."""
    try:
        return _files_by_session(list(dir_.glob("*/*.jsonl")))
    except OSError:
        return {}


def _windows_file(root: Path | None) -> Path:
    return paths.cache_dir(root) / "claude-windows.json"


def _windows_map(root: Path | None) -> dict:
    if _windows["root"] != root:
        try:
            m = json.loads(_windows_file(root).read_text())
        except (OSError, ValueError):
            m = {}
        _windows.update(root=root, map=m if isinstance(m, dict) else {})
    return _windows["map"]


def _learn_window(root: Path | None, model_id, size) -> None:
    size = _int_or_none(size)
    if not model_id or not size or size <= 0:
        return
    m = _windows_map(root)
    if m.get(model_id) != size:
        m[model_id] = size
        try:
            _windows_file(root).write_text(json.dumps(m))
        except OSError:
            pass


_status_seen: set = set()       # (path, mtime) gia' guardati per la finestra


def _learn_windows_from(stato: dict, root: Path | None) -> None:
    """Ogni JSON della statusLine dice quanto e' grande la finestra del suo
    modello, anche se la sessione in mostra e' un'altra: si guardano tutti,
    una volta per scrittura."""
    for m, f in stato.values():
        key = (str(f), m)
        if key in _status_seen:
            continue
        if len(_status_seen) > 256:
            _status_seen.clear()
        _status_seen.add(key)
        data = _read_status(f)
        if data:
            _learn_window(root, (data.get("model") or {}).get("id"),
                          (data.get("context_window") or {}).get("context_window_size"))


def _window_for(root: Path | None, model_id: str | None, tokens: int) -> int:
    size = _int_or_none(_windows_map(root).get(model_id))
    if size and size >= tokens:
        return size
    return WINDOW_LARGE if tokens > WINDOW_DEFAULT else WINDOW_DEFAULT


def _model_name(model_id) -> str | None:
    """'claude-fable-5-2' -> 'Fable 5.2'; '…-sonnet-20250101' perde la data."""
    if not model_id or not isinstance(model_id, str):
        return None
    parti = [x for x in model_id.split("-") if x and x != "claude"]
    nomi = [x for x in parti if not x.isdigit()]
    numeri = [x for x in parti if x.isdigit() and len(x) < 6]
    if not nomi:
        return model_id
    return (" ".join(n.capitalize() for n in nomi)
            + (" " + ".".join(numeri) if numeri else ""))


def _last_reply(path: Path, size: int) -> dict | None:
    """L'ultima risposta del modello nella coda del file, dal fondo."""
    for tail in TRANSCRIPT_TAILS:
        try:
            with path.open("rb") as f:
                f.seek(max(0, size - tail))
                chunk = f.read()
        except OSError:
            return None
        for line in reversed(chunk.split(b"\n")):
            # Le righe sono anche megabyte (blob delle richieste): si
            # decodifica solo cio' che dichiara di essere una risposta.
            if b'"type":"assistant"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue          # la prima riga della coda e' quasi sempre mozza
            if not isinstance(e, dict) or e.get("type") != "assistant" \
                    or e.get("isSidechain"):
                continue
            msg = e.get("message") or {}
            uso = msg.get("usage")
            modello = msg.get("model")
            if not isinstance(uso, dict) or not modello or modello.startswith("<"):
                continue
            tokens = sum(_int_or_none(uso.get(k)) or 0 for k in (
                "input_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens"))
            return {"model_id": modello, "tokens": tokens,
                    "cwd": e.get("cwd") or None,
                    "branch": e.get("gitBranch") or None,
                    "at": _iso_epoch(e.get("timestamp"))}
        if tail >= size:
            break
    return None


def _first_timestamp(path: Path) -> float | None:
    key = str(path)
    if key not in _transcript_start:
        if len(_transcript_start) > 64:
            _transcript_start.clear()
        inizio = None
        try:
            with path.open("rb") as f:
                testa = f.read(256 * 1024)
        except OSError:
            testa = b""
        m = re.search(rb'"timestamp":"([^"]+)"', testa)
        if m:
            inizio = _iso_epoch(m.group(1).decode("ascii", "replace"))
        _transcript_start[key] = inizio
    return _transcript_start[key]


def read_transcript(path: Path) -> dict | None:
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime, st.st_size)
    if key not in _transcript_cache:
        _transcript_cache.clear()
        _transcript_cache[key] = _last_reply(path, st.st_size)
    return _transcript_cache[key]


def _short_home(cwd: str | None) -> str | None:
    home = str(Path.home())
    if cwd and (cwd == home or cwd.startswith(home + "/")):
        return "~" + cwd[len(home):]
    return cwd


def _from_status(ex: Executor, data: dict, root: Path | None) -> dict:
    """I campi di sessione dal JSON che la statusLine ha lasciato."""
    cwd = ((data.get("workspace") or {}).get("current_dir")
           or data.get("cwd") or None)
    branch = None
    if cwd:
        g = ex.run([GIT, "-C", cwd, "branch", "--show-current"], timeout=2.0)
        if g.ok and g.out.strip():
            branch = g.out.strip()

    finestra = data.get("context_window") or {}
    modello = data.get("model") or {}
    _learn_window(root, modello.get("id"), finestra.get("context_window_size"))
    remaining = _percent(finestra.get("remaining_percentage"))
    # Il contesto "usato" e' il complemento del rimanente: una barra che si
    # riempie lavorando e' piu' immediata di una che si svuota.
    used = round(100.0 - remaining, 1) if remaining is not None else None

    # Il blocco cost della statusLine: costo, righe toccate e tempi. Manca
    # nelle versioni vecchie di Claude Code; allora le chiavi restano vuote.
    costo = data.get("cost") or {}
    la = _int_or_none(costo.get("total_lines_added"))
    lr = _int_or_none(costo.get("total_lines_removed"))
    # Stringa pronta "+482 −091": la formatta la sonda, cosi' la tile resta
    # vuota (e non "+ −") quando non c'e' nessuna sessione.
    lines = f"+{la} −{lr}" if (la is not None or lr is not None) else None

    # Il blocco rate_limits e' l'utilizzo del piano visto dalla sessione:
    # serve da ripiego quando l'endpoint dell'account non risponde.
    limiti = data.get("rate_limits") or {}
    cinque = limiti.get("five_hour") or {}
    sette = limiti.get("seven_day") or {}

    return {
        "model": modello.get("display_name") or None,
        "remaining": remaining,
        "used": used,
        "dir": _short_home(cwd),
        "branch": branch,
        "session": data.get("session_id") or None,
        "session_used": _percent(cinque.get("used_percentage")),
        "week_used": _percent(sette.get("used_percentage")),
        "session_resets": _local_hhmm(cinque.get("resets_at"))
        if cinque.get("resets_at") is not None else None,
        "week_resets": _local_day_hhmm(sette.get("resets_at"))
        if sette.get("resets_at") is not None else None,
        "lines_added": la,
        "lines_removed": lr,
        "lines": lines,
        "duration": _dur(costo.get("total_duration_ms")),
        "api_duration": _dur(costo.get("total_api_duration_ms")),
    }


def _from_transcript(sid: str, path: Path, root: Path | None) -> dict | None:
    """Gli stessi campi, per quel che un transcript sa dire. Righe e tempo
    d'API non ci sono: restano vuoti."""
    r = read_transcript(path)
    if r is None:
        return None
    size = _window_for(root, r["model_id"], r["tokens"])
    used = float(min(100, round(100.0 * r["tokens"] / size)))
    inizio = _first_timestamp(path)
    durata = None
    if inizio is not None and r["at"] is not None and r["at"] >= inizio:
        durata = _dur((r["at"] - inizio) * 1000.0)
    return {
        "model": _model_name(r["model_id"]),
        "remaining": 100.0 - used,
        "used": used,
        "dir": _short_home(r["cwd"]),
        "branch": r["branch"],
        "session": sid,
        "duration": durata,
    }


def _read_status(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pick_session(stato: dict, trans: dict, last: str | None, now: float) -> str | None:
    """La sessione con cui si sta parlando: l'ultima che ha scritto qualcosa.

    Con piu' sessioni al lavoro insieme (in Orca e' la norma) "l'ultima"
    cambia a ogni giro, e ogni cambio ridisegna la pagina: quella gia' in
    mostra resta finche' non tace per un minuto e mezzo.
    """
    attivita: dict[str, float] = {}
    for fonte in (stato, trans):
        for sid, (m, _) in fonte.items():
            attivita[sid] = max(m, attivita.get(sid, m))
    if not attivita:
        return None
    if last in attivita and now - attivita[last] <= CLAUDE_STICKY_S:
        return last
    return max(attivita, key=attivita.get)


@source("claude", empty=CLAUDE_EMPTY, every=5.0)
def claude(ex: Executor, ctx: ProbeContext) -> dict | None:
    """L'ultima sessione di Claude Code con cui si e' parlato, e l'utilizzo
    del piano.

    Tre fonti, in ordine di fiducia:

    - la statusLine, che lascia un JSON per sessione (vedi README, "Il ponte
      con Claude Code"): la piu' ricca, ma esiste solo nel terminale;
    - il transcript, per le sessioni senza interfaccia (Orca) o quando la
      statusLine di quella sessione e' rimasta indietro;
    - l'endpoint dell'account per le due finestre del piano, che non
      dipendono da nessuna sessione e quindi coprono anche l'app desktop.
    """
    dir_ = paths.claude_dir(ctx.root)
    now = time.time()
    _purge_old(dir_, now)

    # Le chiavi sono i NOMI dei file: la statusLine li chiama col session_id,
    # che e' anche il nome del transcript.
    stato = _files_by_session([p for p in dir_.glob("*.json") if p.is_file()])
    trans = _transcripts(paths.claude_projects_dir(ctx.root))
    _learn_windows_from(stato, ctx.root)
    sid = _pick_session(stato, trans, (ctx.last or {}).get("session"), now)

    out = dict(CLAUDE_EMPTY)
    if sid is not None:
        m_stato, f_stato = stato.get(sid, (None, None))
        m_trans, f_trans = trans.get(sid, (None, None))
        campi = None
        # La statusLine fa fede se non e' rimasta indietro rispetto al
        # transcript: succede quando una sessione nata nel terminale viene
        # ripresa altrove.
        fresca = f_stato is not None and (
            m_trans is None or m_stato >= m_trans - STATUS_LAG_S)
        if fresca:
            data = _read_status(f_stato)
            if data is not None:
                campi = _from_status(ex, data, ctx.root)
        if campi is None and f_trans is not None:
            campi = _from_transcript(sid, f_trans, ctx.root)
        if campi is None and f_stato is not None and not fresca:
            data = _read_status(f_stato)
            if data is not None:
                campi = _from_status(ex, data, ctx.root)
        if campi is not None:
            out.update(campi)
            eta = now - max(m for m in (m_stato, m_trans) if m is not None)
            processo = ex.run([PGREP, "-x", "claude"], timeout=2.0)
            out["alive"] = bool(processo.ok and eta <= CLAUDE_STALE_S)

    conto = account_usage(ex, now)
    if conto:
        out.update({k: v for k, v in conto.items() if v is not None})
    return out


# ----------------------------------------------- finestra in primo piano

# "item 1 of (every process whose frontmost is true)" e non "first process
# whose...": la sonda dell'accessibilita' si riconosce dalla frase "first
# process", e due script che la contengono si confonderebbero nei test.
WINDOW_SCRIPT = (
    'tell application "System Events" to return name of front window of '
    "(item 1 of (every process whose frontmost is true))"
)


@source("window", empty={"title": None}, every=2.0)
def window(ex: Executor, ctx: ProbeContext) -> dict | None:
    """Il titolo della finestra davanti: per le app senza dizionario
    AppleScript (DataGrip, Claude, WhatsApp) e' l'unico dato che si legge.
    Un'app senza finestre fa fallire lo script: non e' un guasto, e' un
    titolo assente."""
    r = ex.osascript(WINDOW_SCRIPT)
    if not r.ok:
        return {"title": None}
    return {"title": r.out.strip() or None}


# -------------------------------------------------------------- WhatsApp

WHATSAPP_BADGE_SCRIPT = (
    'tell application "System Events" to tell process "Dock" to '
    'return value of attribute "AXStatusLabel" of UI element "WhatsApp" of list 1'
)


@source("whatsapp", empty={"badge": None}, every=5.0,
        app=("net.whatsapp.WhatsApp",))
def whatsapp(ex: Executor, ctx: ProbeContext) -> dict | None:
    r = ex.osascript(WHATSAPP_BADGE_SCRIPT)
    if not r.ok:
        return None
    badge = r.out.strip()
    if not badge or badge == "missing value":
        return {"badge": None}
    return {"badge": badge}


# ---------------------------------------------------------------- Chrome

# Chrome ha un dizionario AppleScript: la prima lettura fa chiedere a macOS
# il permesso Automazione per l'interprete, una volta sola.
CHROME_SCRIPT = """\
tell application "Google Chrome"
    set n to 0
    repeat with w in windows
        set n to n + (count of tabs of w)
    end repeat
    if (count of windows) > 0 then
        return (title of active tab of front window) & linefeed & (URL of active tab of front window) & linefeed & (n as text)
    end if
    return linefeed & linefeed & "0"
end tell"""


def _host(url: str) -> str | None:
    from urllib.parse import urlsplit
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host[4:] if host.startswith("www.") else host


@source("chrome", empty={"title": None, "host": None, "tabs": None},
        every=2.0, app=("com.google.Chrome",))
def chrome(ex: Executor, ctx: ProbeContext) -> dict | None:
    r = ex.osascript(CHROME_SCRIPT)
    if not r.ok:
        return None
    lines = [x.strip() for x in (r.out.split("\n") + [""] * 3)[:3]]
    return {
        "title": lines[0] or None,
        "host": _host(lines[1]) if lines[1] else None,
        "tabs": _int_or_none(lines[2]) if lines[2] else None,
    }


# ------------------------------------------------------------------- NAS

# Temperature, spazio e ultimo backup di un NAS Linux, con UNA connessione
# ssh ogni due minuti e soli comandi di lettura. Come raggiungerlo sta in
# ~/.config/macdeck/nas.yaml (vedi README): senza quel file la sonda non
# apre nessuna connessione.
#
# Le temperature si leggono da /sys/class/hwmon, che non chiede privilegi:
# gli NVMe ci sono sempre, i dischi SATA solo se sul NAS e' caricato il
# modulo `drivetemp`. smartctl li leggerebbe comunque, ma vuole root, e una
# sonda che gira da sola non deve avere root su niente.
SSH = "/usr/bin/ssh"
NAS_VOLUMES = 3               # quanti volumi hanno una chiave propria
NAS_HDD_HOT = 50              # gradi oltre i quali un disco a piatti e' caldo
NAS_SSD_HOT = 70
NAS_LOW_PCT = 90.0            # volume quasi pieno
NAS_BACKUP_MAX_H = 36.0       # backup piu' vecchio di cosi': da guardare

_MESI = ("gen", "feb", "mar", "apr", "mag", "giu",
         "lug", "ago", "set", "ott", "nov", "dic")

NAS_EMPTY: dict = {
    "online": False,
    "hdd_temps": None, "hdd_max": None,
    "ssd_temps": None, "ssd_max": None,
    "hot": False,
    **{f"vol{i}_{k}": v for i in range(1, NAS_VOLUMES + 1)
       for k, v in (("name", None), ("used", None), ("free", None), ("low", False))},
    "backup_at": None, "backup_status": None, "backup_ok": False,
    "backup_age": None, "backup_stale": False,
}


def nas_config(root: Path | None) -> dict | None:
    try:
        cfg = yaml.safe_load(paths.nas_file(root).read_text())
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(cfg, dict) or not cfg.get("host"):
        return None
    return cfg


def _where(entry: dict) -> str:
    """Frammento di shell che stampa il punto di mount di una voce. Un disco
    USB cambia nome a ogni riattacco (sde, sdf...): l'etichetta no."""
    if entry.get("label"):
        return ("$(findmnt -rn -o TARGET -S LABEL="
                + shlex.quote(str(entry["label"])) + " | head -1)")
    return shlex.quote(str(entry.get("path") or ""))


def nas_script(cfg: dict) -> str:
    """Il comando remoto. Una riga per dato, col tipo in testa:
    `T nome milligradi`, `D indice totale usato libero`, `B riga di stato`."""
    righe = [
        'for h in /sys/class/hwmon/hwmon*; do n=$(cat "$h/name" 2>/dev/null); '
        'case "$n" in drivetemp|nvme) t=$(cat "$h/temp1_input" 2>/dev/null); '
        '[ -n "$t" ] && echo "T $n $t";; esac; done',
    ]
    for i, vol in enumerate((cfg.get("volumes") or [])[:NAS_VOLUMES], 1):
        righe.append(
            f'p={_where(vol)}; [ -n "$p" ] && df -B1 --output=size,used,avail "$p" '
            f'2>/dev/null | tail -n 1 | while read a b c; do echo "D {i} $a $b $c"; done')
    backup = cfg.get("backup") or {}
    if backup.get("file"):
        righe.append(
            f'p={_where(backup)}; [ -n "$p" ] && echo "B $(head -c 400 '
            f'"$p"/{shlex.quote(str(backup["file"]))} 2>/dev/null | head -n 1)"')
    righe.append("echo FINE")
    return "\n".join(righe)


def _size(n: float) -> str:
    """Byte in forma breve, base 1024 come `df -h`: '4.2T', '205G'."""
    for unita in ("B", "K", "M", "G", "T", "P"):
        if n < 1024 or unita == "P":
            break
        n /= 1024.0
    return f"{n:.1f}{unita}" if n < 10 and unita != "B" else f"{round(n)}{unita}"


def _when(epoch: float, now: float) -> str:
    """'oggi 04:00', 'ieri 04:00', '28 nov 04:00'."""
    t, oggi = time.localtime(epoch), time.localtime(now)
    ora = f"{t.tm_hour:02d}:{t.tm_min:02d}"
    giorni = (time.mktime((oggi.tm_year, oggi.tm_mon, oggi.tm_mday, 0, 0, 0, 0, 0, -1))
              - time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))) / 86400.0
    if round(giorni) == 0:
        return f"oggi {ora}"
    if round(giorni) == 1:
        return f"ieri {ora}"
    return f"{t.tm_mday} {_MESI[t.tm_mon - 1]} {ora}"


def _age(seconds: float) -> str:
    ore = max(0.0, seconds) / 3600.0
    return f"{int(ore)}h" if ore < 48 else f"{int(ore // 24)}g"


def parse_nas(out: str, cfg: dict, now: float) -> dict | None:
    """Dalla risposta del NAS alle chiavi di stato. None se la risposta e'
    mozza: senza la riga FINE non si sa cosa manca."""
    righe = out.splitlines()
    if "FINE" not in righe:
        return None
    res = dict(NAS_EMPTY)
    res["online"] = True
    hdd: list[int] = []
    ssd: list[int] = []
    nomi = [str(v.get("name") or v.get("path") or v.get("label") or "")
            for v in (cfg.get("volumes") or [])[:NAS_VOLUMES]]
    for i, nome in enumerate(nomi, 1):
        res[f"vol{i}_name"] = nome or None
    for riga in righe:
        tipo, _, resto = riga.partition(" ")
        campi = resto.split()
        if tipo == "T" and len(campi) == 2:
            gradi = _int_or_none(campi[1])
            if gradi is not None:
                (hdd if campi[0] == "drivetemp" else ssd).append(round(gradi / 1000))
        elif tipo == "D" and len(campi) == 4:
            i, tot, usato, libero = (_int_or_none(c) for c in campi)
            if i and 1 <= i <= NAS_VOLUMES and tot and usato is not None \
                    and libero is not None:
                # usato/(usato+libero), come la colonna Use% di df: il
                # totale comprende i blocchi riservati, che non sono ne'
                # dell'uno ne' dell'altro.
                pct = round(100.0 * usato / max(1, usato + libero), 1)
                res[f"vol{i}_used"] = pct
                res[f"vol{i}_free"] = _size(libero)
                res[f"vol{i}_low"] = pct >= NAS_LOW_PCT
        elif tipo == "B" and campi:
            quando = _iso_epoch(campi[0])
            if quando is not None:
                stato = campi[1] if len(campi) > 1 else None
                eta = now - quando
                limite = _percent((cfg.get("backup") or {}).get("max_age_h")) \
                    or NAS_BACKUP_MAX_H
                res["backup_at"] = _when(quando, now)
                res["backup_status"] = stato
                res["backup_ok"] = stato == "OK"
                res["backup_age"] = _age(eta)
                res["backup_stale"] = eta > limite * 3600.0 or stato != "OK"
    if hdd:
        res["hdd_temps"] = " ".join(f"{g}°" for g in hdd)
        res["hdd_max"] = max(hdd)
    if ssd:
        res["ssd_temps"] = " ".join(f"{g}°" for g in ssd)
        res["ssd_max"] = max(ssd)
    res["hot"] = bool((hdd and max(hdd) >= NAS_HDD_HOT)
                      or (ssd and max(ssd) >= NAS_SSD_HOT))
    return res


@source("nas", empty=NAS_EMPTY, every=120.0)
def nas(ex: Executor, ctx: ProbeContext) -> dict | None:
    cfg = nas_config(ctx.root)
    if cfg is None:
        return dict(NAS_EMPTY)
    dest = f"{cfg['user']}@{cfg['host']}" if cfg.get("user") else str(cfg["host"])
    argv = [SSH, "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
            "-o", "LogLevel=ERROR"]
    if cfg.get("key"):
        argv += ["-i", str(Path(str(cfg["key"])).expanduser()),
                 "-o", "IdentitiesOnly=yes"]
    # Il giro delle sonde e' un thread solo: un NAS spento non deve tenere
    # fermi volume e brano piu' di qualche secondo, e solo ogni due minuti.
    r = ex.run(argv + [dest, nas_script(cfg)], timeout=8.0)
    if not r.ok:
        return None
    return parse_nas(r.out, cfg, time.time())
