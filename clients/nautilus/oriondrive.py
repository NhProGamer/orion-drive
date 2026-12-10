"""Orion Drive actions for GNOME Files (Nautilus).

Adds an "Orion Drive" submenu to files and folders browsed through an Orion
Drive WebDAV mount (davs://host/dav/...): copy a share link or a direct link,
open the item in the web app, lock or unlock a file.

The server is taken from the mount itself, so the only setting is a personal
access token, kept in the GNOME keyring (one per server). Network calls run in
a worker thread: Nautilus never waits on the server to show a menu.

Install: copy this file to ~/.local/share/nautilus-python/extensions/ and run
`nautilus -q`. Requires nautilus-python (Nautilus API 4.x) and libsecret.
"""

import json
import locale
import os
import threading
import urllib.error
import urllib.parse
import urllib.request

import gi

gi.require_version("Nautilus", "4.1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Secret", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Nautilus, Secret  # noqa: E402

# Must match pkg/webdav.Prefix on the server.
DAV_PREFIX = "/dav"
API_PREFIX = "/api/v1"
TIMEOUT = 15  # seconds per request

SECRET_SCHEMA = Secret.Schema.new(
    "org.oriondrive.Token",
    Secret.SchemaFlags.NONE,
    {"server": Secret.SchemaAttributeType.STRING},
)

_FR = (locale.getlocale()[0] or os.environ.get("LANG", "")).startswith("fr")
_T = {
    "menu": ("Orion Drive", "Orion Drive"),
    "share": ("Copier le lien de partage", "Copy share link"),
    "direct": ("Copier un lien direct", "Copy direct link"),
    "open": ("Ouvrir dans Orion Drive", "Open in Orion Drive"),
    "open_here": ("Ouvrir ce dossier dans Orion Drive", "Open this folder in Orion Drive"),
    "lock": ("Verrouiller / déverrouiller", "Lock / unlock"),
    "setup": ("Configurer le jeton…", "Set up token…"),
    "copied": ("Lien copié", "Link copied"),
    "locked": ("« {} » est verrouillé", "“{}” is locked"),
    "unlocked": ("« {} » est déverrouillé", "“{}” is unlocked"),
    "failed": ("Orion Drive : échec", "Orion Drive: failed"),
    "no_token": ("Aucun jeton pour {}", "No token for {}"),
    "bad_token": ("Jeton refusé par {}", "Token rejected by {}"),
    "setup_title": ("Jeton Orion Drive", "Orion Drive token"),
    "setup_body": (
        "Collez un jeton d'accès personnel (lecture-écriture) créé dans Orion Drive, "
        "menu du compte → Jetons d'API.\n\nServeur : {}",
        "Paste a personal access token (read-write) created in Orion Drive, "
        "account menu → API tokens.\n\nServer: {}",
    ),
    "cancel": ("Annuler", "Cancel"),
    "save": ("Enregistrer", "Save"),
}


def _(key, *args):
    text = _T[key][0 if _FR else 1]
    return text.format(*args) if args else text


def parse_dav_uri(uri):
    """Map a WebDAV mount URI to (server base URL, drive path).

    davs://drive.example.com/dav/Docs/a%20b.pdf -> ("https://drive.example.com", "/Docs/a b.pdf")
    A server under a sub-path keeps it: davs://host/sub/dav/x -> ("https://host/sub", "/x").
    Returns None for anything that is not an Orion Drive WebDAV URI.
    """
    parts = urllib.parse.urlsplit(uri)
    scheme = {"davs": "https", "dav": "http"}.get(parts.scheme)
    if not scheme or not parts.hostname:
        return None
    path = urllib.parse.unquote(parts.path)
    segs = path.split("/")
    try:
        i = segs.index(DAV_PREFIX.strip("/"))
    except ValueError:
        return None
    host = parts.hostname if ":" not in parts.hostname else f"[{parts.hostname}]"
    netloc = f"{host}:{parts.port}" if parts.port else host
    base = f"{scheme}://{netloc}" + "/".join(segs[:i])
    return base.rstrip("/"), "/" + "/".join(s for s in segs[i + 1:] if s)


class ApiError(Exception):
    def __init__(self, msg, unauthorized=False):
        super().__init__(msg)
        self.unauthorized = unauthorized


def get_token(server):
    return Secret.password_lookup_sync(SECRET_SCHEMA, {"server": server}, None)


def store_token(server, token):
    Secret.password_store_sync(
        SECRET_SCHEMA, {"server": server}, Secret.COLLECTION_DEFAULT,
        f"Orion Drive ({server})", token, None,
    )


def api(server, token, method, path, body=None):
    """Call the Orion Drive API and return the envelope's data."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(server + API_PREFIX + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            env = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            env = json.load(e)
        except ValueError:
            raise ApiError(f"HTTP {e.code}", unauthorized=e.code == 401) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ApiError(str(getattr(e, "reason", e))) from None
    if env.get("code", 0) != 0:
        raise ApiError(env.get("msg") or "error", unauthorized=env.get("code") == 40100)
    return env.get("data")


def file_by_path(server, token, path):
    return api(server, token, "GET", "/file/by-path?" + urllib.parse.urlencode({"path": path}))


def share_link(server, token, path):
    f = file_by_path(server, token, path)
    # Reuse a plain read share of this item rather than piling up new ones.
    for s in api(server, token, "GET", "/share") or []:
        if (s.get("file_id") == f["id"] and s.get("permission") == "read"
                and not s.get("has_password") and not s.get("expired") and not s.get("exhausted")):
            return s["url"]
    return api(server, token, "POST", "/share", {"file_id": f["id"], "permission": "read"})["url"]


def direct_link(server, token, path):
    f = file_by_path(server, token, path)
    links = api(server, token, "GET", f"/file/direct-links/{f['id']}") or []
    if links:
        return links[0]["url"]
    return api(server, token, "POST", "/file/direct-link", {"id": f["id"]})["url"]


def web_url(server, token, path):
    f = file_by_path(server, token, path)
    key = "folder" if f["type"] == "folder" else "file"
    return f"{server}/?{key}={f['id']}"


def toggle_lock(server, token, path):
    f = file_by_path(server, token, path)
    action = "/file/unlock" if f.get("locked") else "/file/lock"
    api(server, token, "POST", action, {"id": f["id"]})
    return _("unlocked" if f.get("locked") else "locked", f["name"])


def notify(title, body=""):
    app = Gio.Application.get_default()
    if app is None:
        print(f"oriondrive: {title} {body}")
        return
    n = Gio.Notification.new(title)
    if body:
        n.set_body(body)
    app.send_notification("oriondrive", n)


def copy_to_clipboard(text):
    Gdk.Display.get_default().get_clipboard().set(text)
    notify(_("copied"), text)


def open_uri(uri):
    Gio.AppInfo.launch_default_for_uri(uri, None)


def ask_token(server, then=None):
    """Ask for the server's token, store it, then run `then` (if given)."""
    entry = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True, activates_default=True)
    dialog = Adw.AlertDialog(heading=_("setup_title"), body=_("setup_body", server))
    dialog.set_extra_child(entry)
    dialog.add_response("cancel", _("cancel"))
    dialog.add_response("save", _("save"))
    dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("save")

    def on_response(_d, response):
        token = entry.get_text().strip()
        if response == "save" and token:
            store_token(server, token)
            if then:
                then()

    dialog.connect("response", on_response)
    dialog.present(None)


def run(server, path, work, done):
    """Run work(server, token, path) off the UI thread, then done(result) on it."""
    token = get_token(server)
    if not token:
        notify(_("no_token", server))
        ask_token(server, lambda: run(server, path, work, done))
        return

    def worker():
        try:
            result = work(server, token, path)
        except ApiError as e:
            GLib.idle_add(failed, e)
        except Exception as e:  # noqa: BLE001 -- never let an action crash Nautilus
            GLib.idle_add(failed, ApiError(str(e)))
        else:
            GLib.idle_add(done, result)

    def failed(e):
        if e.unauthorized:
            notify(_("bad_token", server))
            ask_token(server, lambda: run(server, path, work, done))
        else:
            notify(_("failed"), str(e))

    threading.Thread(target=worker, daemon=True).start()


class OrionDriveMenu(GObject.GObject, Nautilus.MenuProvider):
    def _item(self, name, label, callback, *args):
        item = Nautilus.MenuItem(name=f"OrionDrive::{name}", label=label)
        item.connect("activate", lambda *_a: callback(*args))
        return item

    def _menu(self, items):
        top = Nautilus.MenuItem(name="OrionDrive::menu", label=_("menu"))
        sub = Nautilus.Menu()
        top.set_submenu(sub)
        for it in items:
            sub.append_item(it)
        return [top]

    def get_file_items(self, files):
        if len(files) != 1:
            return []
        target = parse_dav_uri(files[0].get_uri())
        if not target:
            return []
        server, path = target
        if path == "/":
            return []
        is_dir = files[0].is_directory()
        items = [
            self._item("share", _("share"), run, server, path, share_link, copy_to_clipboard),
        ]
        if not is_dir:
            items.append(self._item("direct", _("direct"), run, server, path, direct_link, copy_to_clipboard))
        items.append(self._item("open", _("open"), run, server, path, web_url, open_uri))
        if not is_dir:
            items.append(self._item("lock", _("lock"), run, server, path, toggle_lock, notify))
        items.append(self._item("setup", _("setup"), ask_token, server))
        return self._menu(items)

    def get_background_items(self, folder):
        target = parse_dav_uri(folder.get_uri())
        if not target:
            return []
        server, path = target
        items = []
        if path == "/":
            items.append(self._item("open-here", _("open_here"), open_uri, server + "/"))
        else:
            items.append(self._item("open-here", _("open_here"), run, server, path, web_url, open_uri))
        items.append(self._item("setup-bg", _("setup"), ask_token, server))
        return self._menu(items)
