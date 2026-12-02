"""Il layout e' la sorgente di verita' del deck.

Il pannello e' 320x480 e l'AXS15231B non supporta lo scambio degli assi, ma
LVGL ha una propria rotazione software che ruota anche le coordinate del
touch. Con `lvgl: rotation: 90` lo spazio utile diventa 480x320 landscape,
ed e' in quello spazio che questo modulo calcola tutto. Griglia di default
3x3, tile 154x80.

Due proprieta' che i test bloccano deliberatamente:

- la geometria delle tile si calcola qui, non nel firmware, perche' e' il Mac
  a decidere dove vanno;
- un file malformato non spegne il deck: lo store mantiene in memoria
  l'ultimo layout valido e riporta l'errore a parte.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

from .actions import known_types

DISPLAY_W = 480
DISPLAY_H = 320
# Nessuna fascia fissa in alto: le informazioni che ci stavano (volume, brano,
# CPU) sono decorazione su un aggeggio che serve a lanciare cose, e costavano
# 36 px permanenti. Gli avvisi che invece contano davvero — Mac irraggiungibile,
# permesso Accessibilita' mancante — li disegna LVGL come sovrapposizione, che
# occupa spazio solo quando c'e' qualcosa che non va.
HEADER_H = 0
GUTTER = 4
# Quanta altezza il pannello mostra DAVVERO. Nominalmente 320, ma su questo
# esemplare gli ultimi pixel in fondo stanno sotto la cornice: se l'ultima
# riga di icone risulta tagliata si abbassa questo numero e basta, la
# griglia si ricentra da sola.
USABLE_H = DISPLAY_H
MAX_SLOTS = 12
# Ogni cambio di pagina e' un PNG scaricato e decodificato dal display, un
# secondo abbondante di lavoro: una giostra piu' svelta di cosi' lo terrebbe
# occupato a ridisegnare invece che a rispondere al dito.
ROTATE_MIN_S = 5

DEFAULT_GRID: dict[str, int] = {"cols": 3, "rows": 3}

DEFAULT_THEME: dict[str, str] = {
    "background": "#12141A",
    "tile": "#1E222B",
    "text": "#E8EAF0",
    "accent": "#4A9EFF",
    "font": "SFNS",
    # Moltiplicatore della dimensione dell'icona. 1.0 = tutto lo spazio che
    # l'etichetta lascia libero. Su griglie con poche righe conviene alzarlo.
    "icon_scale": 1.0,
}

DEFAULT_LAYOUT: dict[str, Any] = {
    "schema": 1,
    "grid": dict(DEFAULT_GRID),
    "theme": dict(DEFAULT_THEME),
    "pages": [
        {
            "name": "Dev",
            "slots": [
                {"pos": [0, 0], "label": "VS Code",
                 "icon": "app:/Applications/Visual Studio Code.app",
                 "action": {"type": "app", "target": "Visual Studio Code"}},
                {"pos": [1, 0], "label": "DataGrip",
                 "icon": "app:/Applications/DataGrip.app",
                 "action": {"type": "app", "target": "DataGrip"}},
                {"pos": [2, 0], "label": "iTerm",
                 "icon": "app:/Applications/iTerm.app",
                 "action": {"type": "app", "target": "iTerm"}},
                {"pos": [0, 1], "label": "Sourcetree",
                 "icon": "app:/Applications/Sourcetree.app",
                 "action": {"type": "app", "target": "Sourcetree"}},
                {"pos": [1, 1], "label": "Chrome",
                 "icon": "app:/Applications/Google Chrome.app",
                 "action": {"type": "app", "target": "Google Chrome"}},
                {"pos": [2, 1], "label": "Postman",
                 "icon": "app:/Applications/Postman.app",
                 "action": {"type": "app", "target": "Postman"}},

                {"pos": [0, 2], "label": "Slack",
                 "icon": "app:/Applications/Slack.app",
                 "action": {"type": "app", "target": "Slack"}},
                {"pos": [1, 2], "label": "Spotify",
                 "icon": "app:/Applications/Spotify.app",
                 "action": {"type": "app", "target": "Spotify"}},
                {"pos": [2, 2], "label": "Screenshot", "icon": "mdi:camera",
                 "action": {"type": "keys", "keys": "cmd+shift+4"}},

                #     lo slot condizionale soddisfatto vince su quello sotto.
            ],
        },

        # --- cruscotto di Claude Code: pagina fissa, a uno swipe dalla home.
        #     Tre dati in alto e tre barre: contesto, finestra di cinque ore,
        #     settimana. Senza `when:`: a sessione chiusa le barre restano
        #     vuote invece di far sparire la pagina.
        {
            "name": "Utilizzo",
            "grid": {"cols": 3, "rows": 4},
            "slots": [
                {"pos": [0, 0], "kind": "info", "icon": "mdi:robot-outline",
                 "label": "{claude.model}", "caption": "modello"},
                {"pos": [1, 0], "kind": "info", "icon": "mdi:timer-outline",
                 "label": "{claude.duration}", "caption": "durata sessione"},
                {"pos": [2, 0], "kind": "info",
                 "icon": "mdi:file-document-edit-outline",
                 "label": "{claude.lines}", "caption": "righe"},
                {"pos": [0, 1], "kind": "meter", "span": 3, "icon": "mdi:gauge",
                 "label": "{claude.used}", "caption": "contesto usato"},
                {"pos": [0, 2], "kind": "meter", "span": 3, "icon": "mdi:timer-sand",
                 "label": "{claude.session_used}",
                 "caption": "sessione 5h · reset {claude.session_resets}"},
                {"pos": [0, 3], "kind": "meter", "span": 3,
                 "icon": "mdi:calendar-week",
                 "label": "{claude.week_used}",
                 "caption": "settimana · reset {claude.week_resets}"},
            ],
        },

        # --- pagine per app: compaiono, e il deck ci salta, quando l'app e'
        #     in primo piano. Soprattutto informative: i dati in alto, i
        #     comandi nella riga in basso. Le scorciatoie sono quelle di
        #     default delle app: si correggono dalla GUI se una versione le
        #     cambia.
        {
            "name": "WhatsApp",
            "app": "net.whatsapp.WhatsApp",
            "grid": {"cols": 3, "rows": 2},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{whatsapp.badge}",
                 "caption": "non letti", "icon": "mdi:whatsapp"},
                {"pos": [1, 0], "kind": "info", "label": "{window.title}",
                 "caption": "chat aperta", "icon": "mdi:message-text-outline", "span": 2},
                {"pos": [0, 1], "label": "Cerca", "icon": "mdi:magnify",
                 "action": {"type": "keys", "keys": "cmd+f"}},
                {"pos": [1, 1], "label": "Nuova chat",
                 "icon": "mdi:message-plus-outline", "action": {"type": "keys", "keys": "cmd+n"}},
                {"pos": [2, 1], "label": "Archivia",
                 "icon": "mdi:archive-arrow-down", "action": {"type": "keys", "keys": "cmd+e"}},
            ],
        },
        {
            "name": "Mail",
            "app": "com.apple.mail",
            "grid": {"cols": 3, "rows": 3},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{mail.unread}",
                 "caption": "non lette", "icon": "mdi:email"},
                {"pos": [1, 0], "kind": "info", "label": "{mail.drafts}",
                 "caption": "bozze", "icon": "mdi:email-edit-outline"},
                {"pos": [2, 0], "kind": "info", "label": "{window.title}",
                 "caption": "casella", "icon": "mdi:inbox"},
                {"pos": [0, 1], "kind": "info", "span": 3,
                 "label": "{mail.latest_subject}", "caption": "ultimo arrivato · da {mail.latest_sender}", "icon": "mdi:email-newsletter"},
                {"pos": [0, 2], "label": "Nuovo", "icon": "mdi:email-plus",
                 "action": {"type": "keys", "keys": "cmd+n"}},
                {"pos": [1, 2], "label": "Rispondi", "icon": "mdi:reply",
                 "action": {"type": "keys", "keys": "cmd+r"}},
                {"pos": [2, 2], "label": "Archivia",
                 "icon": "mdi:archive-arrow-down", "action": {"type": "keys", "keys": "ctrl+cmd+a"}},
            ],
        },
        {
            "name": "Slack",
            "app": "com.tinyspeck.slackmacgap",
            "grid": {"cols": 3, "rows": 2},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{slack.badge}",
                 "caption": "non letti", "icon": "mdi:slack"},
                {"pos": [1, 0], "kind": "info", "label": "{window.title}",
                 "caption": "canale corrente", "icon": "mdi:pound", "span": 2},
                {"pos": [0, 1], "label": "Non letti",
                 "icon": "mdi:email-mark-as-unread", "action": {"type": "keys", "keys": "shift+cmd+a"}},
                {"pos": [1, 1], "label": "Cerca", "icon": "mdi:magnify",
                 "action": {"type": "keys", "keys": "cmd+k"}},
                {"pos": [2, 1], "label": "Thread", "icon": "mdi:forum",
                 "action": {"type": "keys", "keys": "shift+cmd+t"}},
            ],
        },
        {
            "name": "DataGrip",
            "app": "com.jetbrains.datagrip",
            "grid": {"cols": 3, "rows": 2},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{window.title}",
                 "caption": "progetto e console", "icon": "mdi:database", "span": 3},
                {"pos": [0, 1], "label": "Esegui", "icon": "mdi:play",
                 "action": {"type": "keys", "keys": "cmd+return"}},
                {"pos": [1, 1], "label": "Cerca azione",
                 "icon": "mdi:magnify", "action": {"type": "keys", "keys": "shift+cmd+a"}},
                {"pos": [2, 1], "label": "File recenti",
                 "icon": "mdi:history", "action": {"type": "keys", "keys": "cmd+e"}},
            ],
        },
        {
            "name": "Claude",
            "app": "com.anthropic.claudefordesktop",
            "grid": {"cols": 3, "rows": 2},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{window.title}",
                 "caption": "conversazione corrente", "icon": "mdi:chat-outline", "span": 2},
                {"pos": [2, 0], "kind": "info", "icon": "mdi:timer-sand",
                 "label": "{claude.session_used|int}%", "caption": "sessione · reset {claude.session_resets}"},
                {"pos": [0, 1], "label": "Nuova chat",
                 "icon": "mdi:chat-plus-outline", "action": {"type": "keys", "keys": "cmd+n"}},
                {"pos": [1, 1], "label": "Cerca", "icon": "mdi:magnify",
                 "action": {"type": "keys", "keys": "cmd+k"}},
                {"pos": [2, 1], "label": "Invio",
                 "icon": "mdi:keyboard-return", "action": {"type": "keys", "keys": "return"}},
            ],
        },
        {
            "name": "Calendar",
            "app": "com.apple.iCal",
            "grid": {"cols": 3, "rows": 3},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{calendar.next}",
                 "caption": "prossimo evento", "icon": "mdi:calendar-clock", "span": 2},
                {"pos": [2, 0], "kind": "info", "label": "{calendar.next_at}",
                 "caption": "alle", "icon": "mdi:clock-outline"},
                {"pos": [0, 1], "kind": "info", "caption": "eventi oggi",
                 "label": "{calendar.count_today}", "icon": "mdi:calendar-today"},
                {"pos": [1, 1], "kind": "info", "label": "{window.title}",
                 "caption": "vista", "icon": "mdi:calendar-month", "span": 2},
                {"pos": [0, 2], "label": "Oggi", "icon": "mdi:calendar-today",
                 "action": {"type": "keys", "keys": "cmd+t"}},
                {"pos": [1, 2], "label": "Settimana",
                 "icon": "mdi:calendar-week", "action": {"type": "keys", "keys": "cmd+2"}},
                {"pos": [2, 2], "label": "Nuovo", "icon": "mdi:calendar-plus",
                 "action": {"type": "keys", "keys": "cmd+n"}},
            ],
        },
        {
            "name": "Spotify",
            "app": "com.spotify.client",
            "grid": {"cols": 3, "rows": 4},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{media.title}",
                 "caption": "{media.artist}", "icon": "mdi:music", "span": 3},
                {"pos": [0, 1], "kind": "info", "label": "{media.album}",
                 "caption": "album", "icon": "mdi:album", "span": 2},
                {"pos": [2, 1], "kind": "info", "label": "{media.duration}",
                 "caption": "durata", "icon": "mdi:timer-outline"},
                {"pos": [0, 2], "kind": "info", "label": "{media.volume}%",
                 "caption": "volume", "icon": "mdi:volume-high"},
                {"pos": [1, 2], "label": "Shuffle", "state": "media.shuffle",
                 "icon": "mdi:shuffle-variant", "action": {"type": "media", "op": "shuffle_toggle"}},
                {"pos": [2, 2], "label": "Ripeti", "icon": "mdi:repeat",
                 "state": "media.repeat", "action": {"type": "media", "op": "repeat_toggle"}},
                {"pos": [0, 3], "label": "Indietro",
                 "icon": "mdi:skip-previous", "action": {"type": "media", "op": "prev"}},
                {"pos": [1, 3], "label": "Play / Pausa",
                 "icon": "mdi:play-pause", "action": {"type": "media", "op": "play_pause"}},
                {"pos": [2, 3], "label": "Avanti", "icon": "mdi:skip-next",
                 "action": {"type": "media", "op": "next"}},
            ],
        },
        {
            "name": "Chrome",
            "app": "com.google.Chrome",
            "grid": {"cols": 3, "rows": 2},
            "slots": [
                {"pos": [0, 0], "kind": "info", "label": "{chrome.title}",
                 "caption": "{chrome.host}", "icon": "mdi:google-chrome", "span": 2},
                {"pos": [2, 0], "kind": "info", "label": "{chrome.tabs}",
                 "caption": "schede aperte", "icon": "mdi:tab"},
                {"pos": [0, 1], "label": "Nuova scheda",
                 "icon": "mdi:tab-plus", "action": {"type": "keys", "keys": "cmd+t"}},
                {"pos": [1, 1], "label": "Ricarica", "icon": "mdi:refresh",
                 "action": {"type": "keys", "keys": "cmd+r"}},
                {"pos": [2, 1], "label": "Chiudi scheda",
                 "icon": "mdi:tab-remove", "action": {"type": "keys", "keys": "cmd+w"}},
            ],
        },
        {
            "name": "Claude Code",
            "app": ["com.googlecode.iterm2", "com.apple.Terminal"],
            "when": "claude.alive",
            "grid": {"cols": 3, "rows": 3},
            "slots": [
                {"pos": [0, 0], "kind": "info", "icon": "mdi:robot-outline",
                 "label": "{claude.model}", "caption": "modello"},
                {"pos": [1, 0], "kind": "info", "icon": "mdi:gauge",
                 "label": "{claude.remaining|int}%", "caption": "contesto rimanente"},
                # Utilizzo del piano: la finestra di cinque ore e' quella che
                # si esaurisce lavorando; il reset dice quando si riparte.
                {"pos": [2, 0], "kind": "info", "icon": "mdi:timer-sand",
                 "label": "{claude.session_used|int}%",
                 "caption": "sessione · reset {claude.session_resets} · "
                            "settimana {claude.week_used|int}%"},
                {"pos": [0, 1], "kind": "info", "icon": "mdi:folder-outline",
                 "label": "{claude.dir}", "caption": "{claude.branch}"},
                {"pos": [1, 1], "label": "Esc", "icon": "mdi:keyboard-esc",
                 "action": {"type": "keys", "keys": "escape"}},
                {"pos": [2, 1], "label": "Invio", "icon": "mdi:keyboard-return",
                 "action": {"type": "keys", "keys": "return"}},
                {"pos": [0, 2], "label": "Modalità", "icon": "mdi:swap-horizontal",
                 "action": {"type": "keys", "keys": "shift+tab"}},
                {"pos": [1, 2], "label": "/compact", "icon": "mdi:arrow-collapse",
                 "action": {"type": "sequence", "steps": [
                     {"type": "text", "text": "/compact"},
                     {"type": "keys", "keys": "return"}]}},
                {"pos": [2, 2], "label": "/clear", "icon": "mdi:broom",
                 "action": {"type": "sequence", "steps": [
                     {"type": "text", "text": "/clear"},
                     {"type": "keys", "keys": "return"}]}},
            ],
        },
    ],
}


class LayoutError(ValueError):
    pass


def slot_boxes(grid: dict) -> dict[int, dict]:
    """Indice dello slot -> rettangolo in pixel sul display.

    Le tile prendono tutto lo schermo: si cambia pagina con lo swipe, quindi
    non c'e' nessuna barra da riservare in fondo e il risultato dipende solo
    dalla griglia.

    L'avanzo della divisione intera si divide fra i due bordi invece di
    accumularsi in fondo e a destra. Con l'origine fissa a GUTTER la 3x3
    lasciava 4 px a sinistra e 6 a destra, e in basso una fascia vuota molto
    piu' larga degli spazi fra le tile: si notava, e sembrava che mancasse
    qualcosa.
    """
    cols, rows = int(grid["cols"]), int(grid["rows"])
    w = (DISPLAY_W - (cols + 1) * GUTTER) // cols
    h = (USABLE_H - HEADER_H - (rows + 1) * GUTTER) // rows
    x0 = (DISPLAY_W - (cols * w + (cols - 1) * GUTTER)) // 2
    y0 = HEADER_H + (USABLE_H - HEADER_H - (rows * h + (rows - 1) * GUTTER)) // 2
    boxes = {}
    for row in range(rows):
        for col in range(cols):
            boxes[row * cols + col] = {
                "x": x0 + col * (w + GUTTER),
                "y": y0 + row * (h + GUTTER),
                "w": w,
                "h": h,
            }
    return boxes


def slot_index(pos: list[int], grid: dict) -> int:
    col, row = int(pos[0]), int(pos[1])
    return row * int(grid["cols"]) + col


def span_box(boxes: dict[int, dict], index: int, span: int) -> dict:
    """Il rettangolo di uno slot che occupa `span` colonne a partire da `index`."""
    b = boxes[index]
    if span <= 1:
        return dict(b)
    return {**b, "w": span * b["w"] + (span - 1) * GUTTER}


def normalize_app(value) -> list[str]:
    """`app:` accetta nome, bundle id o percorso, singolo o in lista.

    Si riduce tutto a minuscolo, e un percorso al solo nome del bundle senza
    `.app`, cosi' "/Applications/iTerm.app" e "iTerm" sono la stessa cosa.
    """
    items = value if isinstance(value, list) else [value]
    out = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise LayoutError("'app' deve essere una stringa o una lista di stringhe")
        s = item.strip()
        if "/" in s:
            s = s.rstrip("/").rsplit("/", 1)[-1]
        s = s.removesuffix(".app").lower()
        out.append(s)
    return out


def app_matches(apps: list[str] | None, front: dict | None) -> bool:
    """Vero se l'app davanti corrisponde a una voce di `app:`.

    Tre nomi perche' non coincidono (iTerm2 / iTerm / com.googlecode.iterm2):
    qualunque dei tre basta.
    """
    if not apps or not front:
        return False
    nomi = {
        str(v).lower() for v in (front.get("app"), front.get("name"), front.get("bundle"))
        if v
    }
    return any(a in nomi for a in apps)


def normalize_grid(grid: dict, where: str = "griglia") -> dict:
    """Valida e normalizza una griglia. Pubblica: la usa anche l'anteprima."""
    return _check_grid(grid, where)


def _check_grid(grid: dict, where: str) -> dict:
    try:
        cols, rows = int(grid["cols"]), int(grid["rows"])
    except (KeyError, TypeError, ValueError) as e:
        raise LayoutError(f"{where}: griglia malformata ({e})") from e
    if cols < 1 or rows < 1:
        raise LayoutError(f"{where}: la griglia deve avere almeno 1x1")
    if cols * rows > MAX_SLOTS:
        raise LayoutError(
            f"{where}: griglia {cols}x{rows} = {cols * rows} slot, "
            f"il firmware ne gestisce {MAX_SLOTS}"
        )
    return {"cols": cols, "rows": rows}


def _check_action(spec: Any, where: str) -> dict:
    if not isinstance(spec, dict):
        raise LayoutError(f"{where}: l'azione deve essere una mappa")
    kind = spec.get("type")
    if kind not in known_types():
        raise LayoutError(f"{where}: tipo di azione ignoto: {kind!r}")
    if kind == "sequence":
        steps = spec.get("steps") or []
        if not isinstance(steps, list):
            raise LayoutError(f"{where}: 'steps' deve essere una lista")
        for i, step in enumerate(steps, start=1):
            _check_action(step, f"{where}, passo {i}")
    return spec


def content_version(layout: dict) -> int:
    """Versione derivata dal CONTENUTO, non da un contatore.

    Un contatore che riparte da capo a ogni avvio dell'agent fa credere al
    display che nulla sia cambiato quando invece il layout e' diverso: e'
    successo, e la pagina 1 e' rimasta ferma alla griglia vecchia. Un hash
    del contenuto cambia se e solo se cambia qualcosa, e sopravvive ai
    riavvii.
    """
    payload = json.dumps(layout, sort_keys=True, ensure_ascii=False)
    return int(hashlib.sha256(payload.encode()).hexdigest()[:8], 16)


def validate(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise LayoutError("il layout deve essere una mappa")
    schema = raw.get("schema", 1)
    if schema != 1:
        raise LayoutError(f"schema non supportato: {schema!r} (atteso 1)")

    grid = _check_grid(raw.get("grid") or DEFAULT_GRID, "griglia globale")
    theme = {**DEFAULT_THEME, **(raw.get("theme") or {})}

    pages_raw = raw.get("pages") or []
    if not isinstance(pages_raw, list) or not pages_raw:
        raise LayoutError("serve almeno una pagina")

    pages = []
    for pi, page in enumerate(pages_raw):
        where_page = f"pagina {pi + 1}"
        if not isinstance(page, dict):
            raise LayoutError(f"{where_page}: deve essere una mappa")
        name = page.get("name")
        if not name or not isinstance(name, str):
            raise LayoutError(f"{where_page}: manca 'name'")
        when = page.get("when")
        if when is not None and not isinstance(when, str):
            raise LayoutError(f"{where_page}: 'when' deve essere una stringa")
        app_raw = page.get("app")
        try:
            app = normalize_app(app_raw) if app_raw is not None else None
        except LayoutError as e:
            raise LayoutError(f"{where_page}: {e}") from e
        page_grid = _check_grid(page.get("grid") or grid, f"{where_page}, griglia")
        rotate = page.get("rotate")
        if rotate is not None:
            if isinstance(rotate, bool) or not isinstance(rotate, (int, float)) \
                    or rotate < ROTATE_MIN_S:
                raise LayoutError(
                    f"{where_page}: 'rotate' deve essere un numero di secondi, "
                    f"almeno {ROTATE_MIN_S}")
            rotate = float(rotate)

        slots = []
        occupati: dict[int, str] = {}
        for slot in page.get("slots") or []:
            if not isinstance(slot, dict):
                raise LayoutError(f"{where_page}: ogni slot deve essere una mappa")
            pos = slot.get("pos")
            if (
                not isinstance(pos, (list, tuple))
                or len(pos) != 2
                or not all(isinstance(v, int) for v in pos)
            ):
                raise LayoutError(f"{where_page}: 'pos' deve essere [colonna, riga]")
            col, row = pos
            if not (0 <= col < page_grid["cols"] and 0 <= row < page_grid["rows"]):
                raise LayoutError(
                    f"{where_page}: posizione {list(pos)} fuori dalla griglia "
                    f"{page_grid['cols']}x{page_grid['rows']}"
                )
            index = slot_index(list(pos), page_grid)
            slot_when = slot.get("when")
            if slot_when is not None and not isinstance(slot_when, str):
                raise LayoutError(
                    f"{where_page}, slot {list(pos)}: 'when' deve essere una stringa"
                )
            where_slot = f"{where_page}, slot {list(pos)}"

            kind = slot.get("kind", "button")
            if kind not in ("button", "info", "meter"):
                raise LayoutError(
                    f"{where_slot}: 'kind' deve essere button, info o meter, non {kind!r}")
            caption = slot.get("caption")
            if caption is not None and not isinstance(caption, str):
                raise LayoutError(f"{where_slot}: 'caption' deve essere una stringa")
            span = slot.get("span", 1)
            if isinstance(span, bool) or not isinstance(span, int) or span < 1:
                raise LayoutError(f"{where_slot}: 'span' deve essere un intero >= 1")
            if col + span > page_grid["cols"]:
                raise LayoutError(
                    f"{where_slot}: span {span} esce dalla griglia "
                    f"{page_grid['cols']}x{page_grid['rows']}"
                )
            coperte = range(index, index + span)

            # Piu' slot possono condividere una posizione, purche' al massimo
            # uno sia incondizionato: e' cosi' che la riga in basso diventa i
            # comandi multimediali quando un player e' attivo, e torna alle
            # app quando non lo e'. Due slot incondizionati sulla stessa
            # casella sarebbero invece un errore di battitura. Le caselle
            # coperte da uno span contano come occupate.
            if slot_when is None:
                for i in coperte:
                    if i in occupati:
                        raise LayoutError(
                            f"{where_page}: slot {list(pos)} occupato da "
                            f"{occupati[i]!r} e nessuno dei due ha 'when'"
                        )
                for i in coperte:
                    occupati[i] = slot.get("label", "")

            action_raw = slot.get("action")
            if action_raw is None and kind in ("info", "meter"):
                action = None
            else:
                action = _check_action(action_raw, where_slot)

            icon = slot.get("icon")
            if not icon and kind == "button":
                icon = "text:?"

            slots.append(
                {
                    "pos": [col, row],
                    "index": index,
                    "when": slot_when,
                    "kind": kind,
                    "label": slot.get("label", ""),
                    "caption": caption,
                    "span": span,
                    "icon": icon or None,
                    "color": slot.get("color"),
                    "state": slot.get("state"),
                    "timeout_ms": slot.get("timeout_ms"),
                    "action": action,
                }
            )
        pages.append({"name": name, "grid": page_grid, "when": when, "app": app,
                      "rotate": rotate, "slots": slots})

    return {"schema": 1, "grid": grid, "theme": theme, "pages": pages}


class LayoutStore:
    """Tiene il layout in memoria e non lo perde mai.

    `version` e' il contatore che il display confronta via /state: cambia a
    ogni salvataggio riuscito, quindi il display sa quando ricaricare.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._layout: dict = copy.deepcopy(validate(DEFAULT_LAYOUT))
        self._version = content_version(self._layout)
        self.error: str | None = None

    @property
    def layout(self) -> dict:
        return self._layout

    @property
    def version(self) -> int:
        return self._version

    def load(self) -> None:
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                yaml.safe_dump(DEFAULT_LAYOUT, sort_keys=False, allow_unicode=True)
            )
            self._layout = copy.deepcopy(validate(DEFAULT_LAYOUT))
            self._version = content_version(self._layout)
            self.error = None
            return
        try:
            raw = yaml.safe_load(self.path.read_text())
        except yaml.YAMLError as e:
            self.error = f"YAML non parsabile in {self.path.name}: {e}"
            return
        try:
            self._layout = validate(raw or {})
        except LayoutError as e:
            self.error = f"layout non valido: {e}"
            return
        self._version = content_version(self._layout)
        self.error = None

    def save(self, raw: dict) -> None:
        validated = validate(raw)          # solleva prima di toccare il disco
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            yaml.safe_dump(raw, sort_keys=False, allow_unicode=True)
        )
        self._layout = validated
        self._version = content_version(validated)
        self.error = None
