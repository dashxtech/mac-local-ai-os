"""What Mac control never does, decided here and not by the model.

* Some apps are off limits: password managers, System Settings, terminals and
  code editors (a shell there would escape the agents' sandbox) and this app
  itself (an agent must not press its own Approve button).
* Sign-in and payment pages: the agent stops and the user takes over.
* Sending, deleting, publishing, buying: asked one by one, also when the user
  allowed the rest of the task.
"""
import os
import re
from urllib.parse import urlsplit

HELPER_BUNDLE = "com.dashx.mac-local-ai-os.helper"

BLOCKED = {
    "com.apple.keychainaccess": "it holds passwords",
    "com.apple.Passwords": "it holds passwords",
    "com.1password.1password": "it holds passwords",
    "com.agilebits.onepassword7": "it holds passwords",
    "com.bitwarden.desktop": "it holds passwords",
    "com.lastpass.LastPass": "it holds passwords",
    "com.dashlane.Dashlane": "it holds passwords",
    "org.keepassxc.keepassxc": "it holds passwords",
    "com.apple.systempreferences": "it changes the security of this Mac",
    "com.apple.SecurityAgent": "it is a macOS password window",
    "com.apple.loginwindow": "it is the macOS sign-in window",
    "com.apple.Terminal": "a terminal would get around the agents' sandbox",
    "com.googlecode.iterm2": "a terminal would get around the agents' sandbox",
    "dev.warp.Warp-Stable": "a terminal would get around the agents' sandbox",
    "com.mitchellh.ghostty": "a terminal would get around the agents' sandbox",
    "net.kovidgoyal.kitty": "a terminal would get around the agents' sandbox",
    "org.alacritty": "a terminal would get around the agents' sandbox",
    "com.github.wez.wezterm": "a terminal would get around the agents' sandbox",
    "com.apple.ScriptEditor2": "it runs scripts outside the agents' sandbox",
    "com.apple.Automator": "it runs scripts outside the agents' sandbox",
    "com.apple.shortcuts": "it runs scripts outside the agents' sandbox",
    "com.microsoft.VSCode": "its terminal would get around the agents' sandbox",
    "com.todesktop.230313mzl4w4u92": "its terminal would get around the agents' sandbox",
    "com.apple.dt.Xcode": "it runs code outside the agents' sandbox",
    "com.apple.ActivityMonitor": "it can stop other programs",
    HELPER_BUNDLE: "it is this app",
}
BLOCKED_PREFIX = ("com.jetbrains.", "com.1password.")

BROWSERS = {"com.apple.Safari", "com.google.Chrome", "com.google.Chrome.canary", "com.brave.Browser",
            "com.microsoft.edgemac", "org.mozilla.firefox", "company.thebrowser.Browser", "com.operasoftware.Opera",
            "com.vivaldi.Vivaldi", "org.chromium.Chromium", "com.apple.SafariTechnologyPreview"}
MESSENGERS = {"com.apple.MobileSMS", "com.apple.mail", "com.tinyspeck.slackmacgap", "com.hnc.Discord",
              "net.whatsapp.WhatsApp", "ru.keepcoder.Telegram", "org.telegram.desktop", "com.microsoft.teams2",
              "com.microsoft.Outlook", "org.whispersystems.signal-desktop", "com.facebook.archon"}

SIGN_IN_HOST = re.compile(
    r"^(accounts\.google\.com|appleid\.apple\.com|idmsa\.apple\.com|login\.|signin\.|auth\.|sso\.|id\.|konto\.|"
    r"logowanie\.|.*\.okta\.com$|.*\.auth0\.com$)", re.I)
SIGN_IN_PATH = re.compile(
    r"/(log-?in|sign-?in|sign-?up|signon|sso|oauth2?|authorize|authenticate|password|reset-password|2fa|mfa|"
    r"two-factor|logowanie|zaloguj|rejestracja|haslo)(?=[/.?#]|$)", re.I)
SIGN_IN_TITLE = re.compile(r"^\s*(sign in|log ?in|log on|zaloguj|logowanie)\b", re.I)
PAY_HOST = re.compile(
    r"(^|\.)(paypal\.com|checkout\.stripe\.com|buy\.stripe\.com|pay\.google\.com|payu\.pl|payu\.com|przelewy24\.pl|"
    r"tpay\.com|blik\.com|klarna\.com|dotpay\.pl)$|^(pay|checkout|payments?|secure-?pay)\.", re.I)
PAY_PATH = re.compile(
    r"/(checkouts?|payments?|pay|billing|buy-?now|place-?order|kasa|platnosc|platnosci|zaplac)(?=[/.?#]|$)", re.I)
# "checkout" also means something else on code sites
NOT_PAY = re.compile(r"(^|\.)(github\.com|gitlab\.com|docs\.[\w.-]+)$", re.I)
PAY_FIELD = re.compile(
    r"card ?number|credit card|debit card|\bcvv\b|\bcvc\b|security code|expiry|expiration date|\biban\b|"
    r"account number|sort code|routing number|numer karty|data ważności|kod cvv|numer konta|numer rachunku|kod blik", re.I)
SECRET_FIELD = re.compile(
    r"password|passcode|passphrase|one[- ]time code|verification code|\botp\b|\b2fa\b|\bpin\b|"
    r"hasło|haslo|kod (sms|weryfikacyjny|jednorazowy)", re.I)
PAY_BUTTON = re.compile(
    r"\b(pay( now| with)?|buy( now| it now)?|place (your )?order|complete (purchase|order)|confirm (purchase|payment|order)|"
    r"subscribe( now)?|start (free )?trial|donate|transfer (money|funds)|send money|purchase|"
    r"zapłać|zaplac|kup( teraz)?|kupuję|kupuje|zamawiam|zamów|złóż zamówienie|wyślij przelew|"
    r"zatwierdź (płatność|przelew)|subskrybuj)\b", re.I)
CONSEQUENTIAL = re.compile(
    r"\b(send|reply|post|publish|share|submit|delete|remove|erase|discard|trash|empty|confirm|accept|agree|allow|"
    r"authorize|install|uninstall|unsubscribe|cancel (order|subscription|account)|overwrite|replace|deploy|merge|"
    r"wyślij|wyslij|odpowiedz|opublikuj|udostępnij|prześlij|usuń|usun|skasuj|wyczyść|opróżnij|potwierdź|potwierdz|"
    r"zatwierdź|akceptuj|akceptuję|zezwól|zainstaluj|odinstaluj|zastąp)\b", re.I)

# Shortcuts that stay inside the chosen window. Everything else is refused.
SAFE_KEYS = {"tab", "shift+tab", "escape", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "space"}
ASK_KEYS = {"return", "delete", "forwarddelete", "cmd+a", "cmd+c", "cmd+x", "cmd+v", "cmd+z", "cmd+shift+z", "cmd+f",
            "cmd+g", "cmd+l", "cmd+r", "cmd+t", "cmd+n", "cmd+s", "cmd+b", "cmd+i", "cmd+u", "cmd+k", "cmd+[", "cmd+]",
            "cmd+left", "cmd+right", "cmd+up", "cmd+down", "cmd+return", "shift+return", "cmd+=", "cmd+-", "cmd+0",
            "ctrl+tab", "ctrl+shift+tab"}
KEYS = SAFE_KEYS | ASK_KEYS
KEY_ALIASES = {"enter": "return", "esc": "escape", "backspace": "delete", "arrowdown": "down", "arrowup": "up",
               "arrowleft": "left", "arrowright": "right", "page down": "pagedown", "page up": "pageup"}


def blocked_app(bundle):
    """Why this app is off limits, or None."""
    b = bundle or ""
    if not b:
        return "macOS gives it no identifier"
    lower = b.lower()
    for k, why in BLOCKED.items():
        if k.lower() == lower:
            return why
    if lower.startswith(BLOCKED_PREFIX):
        return "it is a password manager or a code editor with a terminal"
    return None


def key_name(value):
    parts = [p.strip() for p in str(value or "").lower().replace("command", "cmd").replace("control", "ctrl")
             .replace("option", "alt").split("+")]
    if not parts or not parts[-1]:
        return ""
    last = KEY_ALIASES.get(parts[-1], parts[-1])
    order = ["cmd", "ctrl", "alt", "shift"]
    mods = [m for m in order if m in parts[:-1]]
    if len(mods) != len(parts) - 1:
        return ""
    # the lists above write cmd+shift+z, ctrl+shift+tab
    return "+".join([*mods, last])


def own_pages():
    """Addresses of this app: (host, port or None). An agent never works on them."""
    out = {("127.0.0.1", 8090), ("localhost", 8090), ("127.0.0.1", 5173), ("localhost", 5173)}
    port = os.environ.get("LOCAL_AI_PORT")
    if port and port.isdigit():
        out |= {("127.0.0.1", int(port)), ("localhost", int(port))}
    try:
        from app.services import lan, remote_access
        lan_port = lan.settings()["port"]
        out |= {(h.lower(), lan_port) for h in lan.settings()["hosts"]}
        out |= {("127.0.0.1", lan_port), ("localhost", lan_port)}
        s = remote_access.settings()
        out |= {(h.lower(), None) for h in s["hosts"]}
        if s["app_url"] and remote_access.host_of_url(s["app_url"]):
            out.add((remote_access.host_of_url(s["app_url"]), None))
    except Exception:  # noqa: BLE001 - the title check below still applies
        pass
    return out


def is_own_page(url, title):
    if "mac local ai os" in (title or "").lower():
        return True
    try:
        u = urlsplit(url or "")
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return True        # an address that cannot be read is not trusted
    if host in ("::1", "0.0.0.0"):
        host = "127.0.0.1"
    for h, p in own_pages():
        if host == h and (p is None or p == port):
            return True
    return False


def check_page(snap):
    """-> None, or {"kind": "blocked" | "sign_in" | "payment", "reason": str}."""
    title = (snap.get("window") or {}).get("title") or ""
    url = snap.get("url") or ""
    if is_own_page(url, title):
        return {"kind": "blocked", "reason": "this window shows Mac Local AI OS itself"}
    # only Safari's start page really has no page in it
    empty = snap.get("no_page") and str(snap.get("bundle") or "").startswith("com.apple.Safari")
    if snap.get("bundle") in BROWSERS and not url and not empty:
        return {"kind": "blocked", "reason": "the browser does not say which page is open, so it cannot be checked"}
    if snap.get("secure"):
        return {"kind": "sign_in", "reason": "there is a password field on the screen"}
    try:
        u = urlsplit(url)
        host, path = (u.hostname or "").lower(), u.path or ""
    except ValueError:
        host, path = "", ""
    if host and not NOT_PAY.search(host) and (PAY_HOST.search(host) or PAY_PATH.search(path)):
        return {"kind": "payment", "reason": "this is a payment page"}
    if host and (SIGN_IN_HOST.search(host) or SIGN_IN_PATH.search(path)):
        return {"kind": "sign_in", "reason": "this is a sign-in page"}
    if SIGN_IN_TITLE.search(title):
        return {"kind": "sign_in", "reason": "this is a sign-in window"}
    for e in snap.get("elements") or []:
        if e.get("role") in ("text field", "text area", "combo box"):
            label = e.get("label") or ""
            if PAY_FIELD.search(label):
                return {"kind": "payment", "reason": "there is a card or bank account field on the screen"}
            if SECRET_FIELD.search(label):
                return {"kind": "sign_in", "reason": "there is a password or code field on the screen"}
    return None


def pay_button(label):
    return bool(PAY_BUTTON.search(label or ""))


def consequential(action, target, text="", key="", submit=False, bundle=""):
    """True when this step always needs its own OK."""
    target = target or {}
    label = target.get("label") or ""
    if action == "click":
        # a control without a name, or one only found in a picture, may do anything
        return target.get("role") == "spot" or not label.strip() or bool(CONSEQUENTIAL.search(label))
    sends = submit or key in ("return", "cmd+return")
    if sends and (bundle in MESSENGERS or target.get("role") == "text area" or key == "cmd+return"):
        return True
    return key in ("delete", "forwarddelete") and target.get("role") not in ("text field", "text area", "combo box")


def bad_text(text):
    """Text that would run code when typed into an address bar."""
    return bool(re.match(r"\s*(javascript|data|vbscript)\s*:", text or "", re.I))
