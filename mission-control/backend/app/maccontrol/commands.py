"""Voice commands that need no model: exact phrases, English and Polish.

Only harmless moves (scroll, tabs, back, open an app). A phrase must match as a
whole, so "scroll down" is a command and "write about how to scroll down" is a
question for the model.
"""
import re

FILLER = re.compile(r"^(please|ok|okay|hey|proszę|prosze|hej)\s+|\s+(please|now|proszę|prosze|teraz)$")

# id: (what it does, helper parameters, phrases)
COMMANDS = {
    "scroll_down": ("Scroll down", {"do": "scroll", "direction": "down", "amount": 1},
                    ["scroll down", "down", "go down", "przewiń w dół", "przewiń", "w dół", "niżej", "zjedź w dół",
                     "zjedź niżej"]),
    "scroll_up": ("Scroll up", {"do": "scroll", "direction": "up", "amount": 1},
                  ["scroll up", "up", "go up", "przewiń w górę", "w górę", "do góry", "wyżej", "przewiń do góry"]),
    "scroll_more": ("Scroll down a lot", {"do": "scroll", "direction": "down", "amount": 4},
                    ["scroll down more", "scroll way down", "scroll down a lot", "przewiń dużo niżej", "dużo niżej"]),
    "page_top": ("Go to the top", {"do": "key", "key": "cmd+up"},
                 ["go to the top", "scroll to the top", "scroll to top", "top of the page", "na początek",
                  "na samą górę", "przewiń na górę"]),
    "page_bottom": ("Go to the bottom", {"do": "key", "key": "cmd+down"},
                    ["go to the bottom", "scroll to the bottom", "scroll to bottom", "bottom of the page", "na koniec",
                     "na sam dół", "przewiń na dół"]),
    "back": ("Go back", {"do": "key", "key": "cmd+["}, ["go back", "back", "wstecz", "wróć", "cofnij stronę"]),
    "forward": ("Go forward", {"do": "key", "key": "cmd+]"}, ["go forward", "forward", "naprzód", "dalej"]),
    "reload": ("Reload the page", {"do": "key", "key": "cmd+r"},
               ["reload", "refresh", "reload the page", "refresh the page", "odśwież", "odśwież stronę"]),
    "new_tab": ("New tab", {"do": "key", "key": "cmd+t"},
                ["new tab", "open a new tab", "nowa karta", "otwórz nową kartę"]),
    "next_tab": ("Next tab", {"do": "key", "key": "ctrl+tab"}, ["next tab", "następna karta"]),
    "previous_tab": ("Previous tab", {"do": "key", "key": "ctrl+shift+tab"},
                     ["previous tab", "last tab", "poprzednia karta"]),
    "zoom_in": ("Zoom in", {"do": "key", "key": "cmd+="}, ["zoom in", "bigger", "powiększ", "większe"]),
    "zoom_out": ("Zoom out", {"do": "key", "key": "cmd+-"}, ["zoom out", "smaller", "pomniejsz", "mniejsze"]),
    "stop": ("Stop the agent", {"do": "stop"},
             ["stop", "stop it", "stop the agent", "zatrzymaj", "przestań", "zatrzymaj agenta"]),
}
OPEN = re.compile(r"^(?:open|launch|switch to|show|otwórz|otworz|uruchom|włącz|przełącz na|pokaż)\s+(?:the\s+)?(.{2,40})$")
# spoken names -> real ones; anything else is left to the model
APPS = {
    "safari": "Safari", "chrome": "Google Chrome", "google chrome": "Google Chrome", "firefox": "Firefox",
    "mail": "Mail", "pocztę": "Mail", "calendar": "Calendar", "kalendarz": "Calendar", "notes": "Notes",
    "notatki": "Notes", "reminders": "Reminders", "przypomnienia": "Reminders", "messages": "Messages",
    "wiadomości": "Messages", "finder": "Finder", "findera": "Finder", "music": "Music", "muzykę": "Music",
    "spotify": "Spotify", "slack": "Slack", "slacka": "Slack", "maps": "Maps", "mapy": "Maps", "photos": "Photos",
    "zdjęcia": "Photos", "preview": "Preview", "podgląd": "Preview", "calculator": "Calculator",
    "kalkulator": "Calculator", "word": "Microsoft Word", "worda": "Microsoft Word", "excel": "Microsoft Excel",
    "excela": "Microsoft Excel", "pages": "Pages", "numbers": "Numbers", "keynote": "Keynote",
}
_BY_PHRASE = {p: k for k, (_, _, phrases) in COMMANDS.items() for p in phrases}


def normal(text):
    t = re.sub(r"[.,!?…\"„”“]+", " ", str(text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(3):
        t = FILLER.sub("", t).strip()
    return t


def match(text):
    """-> {"id", "label", ...helper parameters} or None."""
    t = normal(text)
    if not t or len(t) > 60:
        return None
    if t in _BY_PHRASE:
        k = _BY_PHRASE[t]
        label, params, _ = COMMANDS[k]
        return {"id": k, "label": label, **params}
    m = OPEN.match(t)
    if m and m.group(1).strip() in APPS:
        app = APPS[m.group(1).strip()]
        return {"id": "open_app", "label": f"Open {app}", "do": "open", "app": app}
    return None


async def run(cmd):
    """Do it in the app in front. Raises ControlError."""
    from app.maccontrol import control, guard
    if cmd["do"] == "stop":
        stopped = await control.stop("you, by voice")
        return "Stopped" if stopped else "Nothing is running"
    if control.session is not None:
        raise control.ControlError(f"{control.session.who} is controlling {control.session.app}. Say \"stop\" first.")
    if cmd["do"] == "open":
        await control.ask("open_app", name=cmd["app"])
        return cmd["label"]
    params = {k: v for k, v in cmd.items() if k in ("direction", "amount", "key")}
    # keys never go to terminals, password managers and the like; the helper checks the front app
    await control.ask("front", do=cmd["do"], blocked=sorted(guard.BLOCKED), **params)
    return cmd["label"]


def catalog():
    out = [{"id": k, "label": label, "phrases": phrases} for k, (label, _, phrases) in COMMANDS.items()]
    out.append({"id": "open_app", "label": "Open an app", "phrases": ["open Safari", "otwórz kalendarz"]})
    return out
