"""Orion Drive actions for GNOME Files (Nautilus).

Adds an "Orion Drive" submenu to files and folders browsed through an Orion
Drive WebDAV mount (davs://host/dav/...): create or edit a share link, copy a
share link or a direct link, open the item in the web app, lock or unlock a
file. Local files get "Send to Orion Drive and share".

The server is taken from the mount itself, so the only setting is a personal
access token, kept in the GNOME keyring (one per server). Network calls go
through libsoup's async API on the main loop: Nautilus never waits on the
server, and no Python thread is involved (they do not run reliably inside
Nautilus). Errors are logged to stderr, so `journalctl --user -e` shows them.

Install: copy this file to ~/.local/share/nautilus-python/extensions/ and run
`nautilus -q`. Requires nautilus-python (Nautilus API 4.x), libadwaita >= 1.7,
libsoup 3 and libsecret.
"""

import json
import locale
import math
import os
import sys
import urllib.parse

import gi

gi.require_version("Nautilus", "4.1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Secret", "1")
gi.require_version("Soup", "3.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Nautilus, Secret, Soup  # noqa: E402

# Must match pkg/webdav.Prefix on the server.
DAV_PREFIX = "/dav"
API_PREFIX = "/api/v1"
TIMEOUT = 15  # seconds per request
DEFAULT_FOLDER = "/Partagés"

SECRET_SCHEMA = Secret.Schema.new(
    "org.oriondrive.Token",
    Secret.SchemaFlags.NONE,
    {"server": Secret.SchemaAttributeType.STRING},
)

_FR = (locale.getlocale()[0] or os.environ.get("LANG", "")).startswith("fr")
_T = {
    "menu": ("Orion Drive", "Orion Drive"),
    "share_dlg": ("Partager…", "Share…"),
    "share": ("Copier le lien de partage", "Copy share link"),
    "direct": ("Copier un lien direct", "Copy direct link"),
    "open": ("Ouvrir dans Orion Drive", "Open in Orion Drive"),
    "open_here": ("Ouvrir ce dossier dans Orion Drive", "Open this folder in Orion Drive"),
    "lock": ("Verrouiller / déverrouiller", "Lock / unlock"),
    "setup": ("Configurer le jeton…", "Set up token…"),
    "send": ("Envoyer sur Orion Drive et partager…", "Send to Orion Drive and share…"),
    "copied": ("Lien copié", "Link copied"),
    "locked": ("« {} » est verrouillé", "“{}” is locked"),
    "unlocked": ("« {} » est déverrouillé", "“{}” is unlocked"),
    "failed": ("Orion Drive : échec", "Orion Drive: failed"),
    "no_token": ("Aucun jeton pour {}", "No token for {}"),
    "no_server": (
        "Aucun serveur configuré : faites « Configurer le jeton… » depuis le montage WebDAV",
        "No server set up: use “Set up token…” from the WebDAV mount",
    ),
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
    "title_share": ("Partager", "Share"),
    "title_send": ("Envoyer et partager", "Send and share"),
    "link": ("Lien de partage", "Share link"),
    "stats": ("{} vues · {} téléchargements", "{} views · {} downloads"),
    "copy": ("Copier", "Copy"),
    "options": ("Options", "Options"),
    "access": ("Accès", "Access"),
    "read": ("Lecture", "Read"),
    "write": ("Modification", "Edit"),
    "deposit": ("Dépôt", "Drop-off"),
    "read_hint": ("Les visiteurs peuvent voir et télécharger", "Visitors can view and download"),
    "write_hint": ("Les visiteurs peuvent aussi modifier", "Visitors can also edit"),
    "deposit_hint": ("Les visiteurs peuvent seulement déposer des fichiers", "Visitors can only drop files"),
    "password": ("Mot de passe", "Password"),
    "password_keep": ("Laisser vide pour garder l'actuel", "Leave empty to keep the current one"),
    "expires": ("Expiration", "Expiry"),
    "days": ("Jours", "Days"),
    "limit": ("Limite de téléchargements", "Download limit"),
    "downloads": ("Téléchargements", "Downloads"),
    "create": ("Créer et copier le lien", "Create and copy link"),
    "delete": ("Supprimer le lien", "Delete link"),
    "send_btn": ("Envoyer et partager", "Send and share"),
    "upload": ("Envoi", "Upload"),
    "server": ("Serveur", "Server"),
    "folder": ("Dossier de destination", "Destination folder"),
    "saved": ("Modifications enregistrées", "Changes saved"),
    "deleted": ("Lien supprimé", "Link deleted"),
    "sent": ("Fichier envoyé, lien copié", "File sent, link copied"),
}


def _(key, *args):
    text = _T[key][0 if _FR else 1]
    return text.format(*args) if args else text


def log(*args):
    print("oriondrive:", *args, file=sys.stderr, flush=True)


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


# --- Share options -----------------------------------------------------------


def days_left(expires, now=None):
    """Whole days (rounded up, at least 1) until an RFC 3339 expiry."""
    exp = GLib.DateTime.new_from_iso8601(expires, None)
    now = now or GLib.DateTime.new_now_utc()
    return max(1, math.ceil(exp.difference(now) / (86400 * 1e6)))


def share_form(share):
    """The option values a share dialog starts from (None: a new share)."""
    if share is None:
        return {"permission": "read", "password_on": False, "password": "",
                "expires_on": False, "expires_days": 7, "limit_on": False, "limit": 10}
    remain = share.get("remain_downloads")
    return {
        "permission": share.get("permission", "read"),
        "password_on": bool(share.get("has_password")),
        "password": "",  # the server never returns it
        "expires_on": share.get("expires") is not None,
        "expires_days": days_left(share["expires"]) if share.get("expires") else 7,
        "limit_on": remain is not None,
        "limit": share.get("downloads", 0) + remain if remain is not None else 10,
    }


def share_body(form, share=None):
    """The POST /share body for a new share, or the PATCH body of what changed."""
    if share is None:
        body = {"permission": form["permission"]}
        if form["password_on"] and form["password"]:
            body["password"] = form["password"]
        if form["expires_on"]:
            body["expires_days"] = form["expires_days"]
        if form["limit_on"]:
            body["max_downloads"] = form["limit"]
        return body
    init = share_form(share)
    body = {}
    if form["permission"] != init["permission"]:
        body["permission"] = form["permission"]
    if not form["password_on"] and init["password_on"]:
        body["password"] = ""  # removes it
    elif form["password_on"] and form["password"]:
        body["password"] = form["password"]
    # Resending an unchanged expiry would restart it from now: only send changes.
    exp, init_exp = (f["expires_days"] if f["expires_on"] else 0 for f in (form, init))
    if exp != init_exp:
        body["expires_days"] = exp
    lim, init_lim = (f["limit"] if f["limit_on"] else 0 for f in (form, init))
    if lim != init_lim:
        body["max_downloads"] = lim
    return body


def pick_share(shares, file_id):
    """The share to edit for a file: a live one first, else any."""
    mine = [s for s in shares or [] if s.get("file_id") == file_id]
    live = [s for s in mine if not s.get("expired") and not s.get("exhausted")]
    return (live or mine or [None])[0]


# --- Keyring -----------------------------------------------------------------


def get_token(server):
    return Secret.password_lookup_sync(SECRET_SCHEMA, {"server": server}, None)


def store_token(server, token):
    Secret.password_store_sync(
        SECRET_SCHEMA, {"server": server}, Secret.COLLECTION_DEFAULT,
        f"Orion Drive ({server})", token, None,
    )


def known_servers():
    items = Secret.password_search_sync(SECRET_SCHEMA, {}, Secret.SearchFlags.ALL, None)
    return sorted({i.get_attributes().get("server") for i in items} - {None})


# --- API ---------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, msg, unauthorized=False):
        super().__init__(msg)
        self.unauthorized = unauthorized


def req(method, path, body=None, data=None, headers=None):
    """A request for a task generator to yield; the task gets the envelope's data back."""
    return method, path, body, data, headers or {}


_session = None


def _send(server, token, request, resume):
    global _session
    if _session is None:
        _session = Soup.Session(timeout=TIMEOUT)
    method, path, body, data, headers = request
    msg = Soup.Message.new(method, server + API_PREFIX + path)
    if msg is None:
        resume(exc=ApiError("bad URL: " + server + path))
        return
    h = msg.get_request_headers()
    h.append("Authorization", "Bearer " + token)
    h.append("Accept", "application/json")
    for k, v in headers.items():
        h.append(k, v)
    if body is not None:
        msg.set_request_body_from_bytes("application/json", GLib.Bytes.new(json.dumps(body).encode()))
    elif data is not None:
        msg.set_request_body_from_bytes("application/octet-stream", GLib.Bytes.new(data))

    def done(session, result):
        try:
            raw = session.send_and_read_finish(result).get_data() or b""
        except GLib.Error as e:
            resume(exc=ApiError(e.message))
            return
        status = msg.get_status()
        try:
            env = json.loads(raw)
        except ValueError:
            resume(exc=ApiError(f"HTTP {status}", unauthorized=status == 401))
            return
        if env.get("code", 0) != 0:
            resume(exc=ApiError(env.get("msg") or "error", unauthorized=env.get("code") == 40100))
        else:
            resume(env.get("data"))

    _session.send_and_read_async(msg, GLib.PRIORITY_DEFAULT, None, done)


def run(server, task, failed=None):
    """Drive task() -- a generator yielding req(...) -- on the main loop.

    Each yielded request is sent asynchronously and its result sent back into
    the generator, so tasks read top to bottom and can touch widgets directly.
    `failed(error)` runs after the error is reported (e.g. to re-enable a button).
    """
    token = get_token(server)
    if not token:
        notify(_("no_token", server))
        ask_token(server, lambda: run(server, task, failed))
        return
    gen = task()

    def resume(value=None, exc=None):
        try:
            request = gen.throw(exc) if exc else gen.send(value)
        except StopIteration:
            return
        except Exception as e:  # noqa: BLE001 -- never let an action crash Nautilus
            log(f"{server}: {e!r}")
            if getattr(e, "unauthorized", False):
                notify(_("bad_token", server))
                ask_token(server, lambda: run(server, task, failed))
            else:
                notify(_("failed"), str(e))
            if failed:
                failed(e)
            return
        _send(server, token, request, resume)

    resume()


def file_by_path(path):
    return req("GET", "/file/by-path?" + urllib.parse.urlencode({"path": path}))


# --- Quick actions (tasks for run) --------------------------------------------


def share_link_task(path):
    f = yield file_by_path(path)
    # Reuse a plain read share of this item rather than piling up new ones.
    for s in (yield req("GET", "/share")) or []:
        if (s.get("file_id") == f["id"] and s.get("permission") == "read"
                and not s.get("has_password") and not s.get("expired") and not s.get("exhausted")):
            copy_to_clipboard(s["url"])
            return
    r = yield req("POST", "/share", {"file_id": f["id"], "permission": "read"})
    copy_to_clipboard(r["url"])


def direct_link_task(path):
    f = yield file_by_path(path)
    links = (yield req("GET", f"/file/direct-links/{f['id']}")) or []
    if links:
        copy_to_clipboard(links[0]["url"])
        return
    r = yield req("POST", "/file/direct-link", {"id": f["id"]})
    copy_to_clipboard(r["url"])


def open_task(server, path):
    f = yield file_by_path(path)
    key = "folder" if f["type"] == "folder" else "file"
    open_uri(f"{server}/?{key}={f['id']}")


def lock_task(path):
    f = yield file_by_path(path)
    action = "/file/unlock" if f.get("locked") else "/file/lock"
    yield req("POST", action, {"id": f["id"]})
    notify(_("unlocked" if f.get("locked") else "locked", f["name"]))


# --- UI helpers --------------------------------------------------------------


def notify(title, body=""):
    app = Gio.Application.get_default()
    if app is None:
        log(title, body)
        return
    n = Gio.Notification.new(title)
    if body:
        n.set_body(body)
    app.send_notification("oriondrive", n)


def copy_to_clipboard(text, message=None):
    Gdk.Display.get_default().get_clipboard().set(text)
    notify(message or _("copied"), text)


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


def human_size(n):
    for unit in ("o", "Ko", "Mo", "Go") if _FR else ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("o", "B") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} {'To' if _FR else 'TB'}"


# --- Share dialog ------------------------------------------------------------


class ShareDialog:
    """Create or edit a share link; with `servers`, first upload a local file."""

    def __init__(self, title, name, subtitle, is_dir=False, share=None, servers=None):
        self.share = share
        self.dialog = Adw.Dialog(title=title, content_width=440)
        page = Adw.PreferencesPage()
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.dialog.set_child(view)

        page.add(Adw.PreferencesGroup(title=GLib.markup_escape_text(name), description=subtitle))

        if share:
            g = Adw.PreferencesGroup(title=_("link"),
                                     description=_("stats", share.get("views", 0), share.get("downloads", 0)))
            row = Adw.ActionRow(title=share["url"], title_selectable=True)
            copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text=_("copy"), css_classes=["flat"])
            copy.connect("clicked", lambda *_a: copy_to_clipboard(share["url"]))
            row.add_suffix(copy)
            g.add(row)
            page.add(g)

        if servers:
            g = Adw.PreferencesGroup(title=_("upload"))
            self.server = Adw.ComboRow(title=_("server"), model=Gtk.StringList.new(servers))
            self.folder = Adw.EntryRow(title=_("folder"), text=DEFAULT_FOLDER)
            self.progress = Gtk.ProgressBar(show_text=True, visible=False, margin_top=12)
            for w in (self.server, self.folder, self.progress):
                g.add(w)
            page.add(g)

        form = share_form(share)
        g = Adw.PreferencesGroup(title=_("options"))
        self.perm = Adw.ToggleGroup(valign=Gtk.Align.CENTER)
        for p in ("read", "write") + (("deposit",) if is_dir else ()):
            self.perm.add(Adw.Toggle(name=p, label=_(p)))
        self.perm.set_active_name(form["permission"])
        access = Adw.ActionRow(title=_("access"), subtitle=_(form["permission"] + "_hint"))
        access.add_suffix(self.perm)
        self.perm.connect("notify::active-name",
                          lambda *_a: access.set_subtitle(_(self.perm.get_active_name() + "_hint")))
        g.add(access)

        self.pw_row = Adw.ExpanderRow(title=_("password"), show_enable_switch=True,
                                      enable_expansion=form["password_on"], expanded=form["password_on"])
        self.pw = Adw.PasswordEntryRow(title=_("password_keep") if form["password_on"] else _("password"))
        self.pw_row.add_row(self.pw)
        self.exp_row, self.exp = self._spin_row("expires", "days", 3650, form["expires_on"], form["expires_days"])
        self.lim_row, self.lim = self._spin_row("limit", "downloads", 100000, form["limit_on"], form["limit"])
        for w in (self.pw_row, self.exp_row, self.lim_row):
            g.add(w)
        page.add(g)

        buttons = Gtk.Box(spacing=12, homogeneous=True, margin_top=6)
        if share:
            self.secondary = Gtk.Button(label=_("delete"), css_classes=["pill", "destructive-action"])
            self.primary = Gtk.Button(label=_("save"), css_classes=["pill", "suggested-action"])
        else:
            self.secondary = Gtk.Button(label=_("cancel"), css_classes=["pill"])
            self.secondary.connect("clicked", lambda *_a: self.dialog.close())
            self.primary = Gtk.Button(label=_("send_btn" if servers else "create"),
                                      css_classes=["pill", "suggested-action"])
        buttons.append(self.secondary)
        buttons.append(self.primary)
        g = Adw.PreferencesGroup()
        g.add(buttons)
        page.add(g)

    @staticmethod
    def _spin_row(title, unit, top, on, value):
        row = Adw.ExpanderRow(title=_(title), show_enable_switch=True, enable_expansion=on, expanded=on)
        spin = Adw.SpinRow.new_with_range(1, top, 1)
        spin.set_title(_(unit))
        spin.set_value(value)
        row.add_row(spin)
        return row, spin

    def form(self):
        return {
            "permission": self.perm.get_active_name(),
            "password_on": self.pw_row.get_enable_expansion(),
            "password": self.pw.get_text(),
            "expires_on": self.exp_row.get_enable_expansion(),
            "expires_days": int(self.exp.get_value()),
            "limit_on": self.lim_row.get_enable_expansion(),
            "limit": int(self.lim.get_value()),
        }

    def busy(self, on):
        self.primary.set_sensitive(not on)
        self.secondary.set_sensitive(not on or not self.share)

    def present(self):
        self.dialog.present(None)


def open_share_dialog(server, path, is_dir):
    def task():
        f = yield file_by_path(path)
        share = pick_share((yield req("GET", "/share")), f["id"])
        where = server.split("://", 1)[-1] + " › " + (os.path.dirname(path).strip("/") or "/")
        d = ShareDialog(_("title_share"), f["name"], where, is_dir, share)

        def save(*_a):
            def save_task():
                if share is None:
                    r = yield req("POST", "/share", {"file_id": f["id"], **share_body(d.form())})
                    copy_to_clipboard(r["url"])
                else:
                    body = share_body(d.form(), share)
                    if body:
                        yield req("PATCH", f"/share/{share['token']}", body)
                    notify(_("saved"))
                d.dialog.close()
            d.busy(True)
            run(server, save_task, lambda _e: d.busy(False))

        def delete(*_a):
            def delete_task():
                yield req("DELETE", f"/share/{share['token']}")
                notify(_("deleted"))
                d.dialog.close()
            d.busy(True)
            run(server, delete_task, lambda _e: d.busy(False))

        d.primary.connect("clicked", save)
        if share:
            d.secondary.connect("clicked", delete)
        d.present()

    run(server, task)


def open_send_dialog(local_path):
    servers = known_servers()
    if not servers:
        notify(_("no_server"))
        return
    name = os.path.basename(local_path)
    size = os.path.getsize(local_path)
    where = os.path.dirname(local_path).replace(os.path.expanduser("~"), "~", 1)
    d = ShareDialog(_("title_send"), name, f"{where} · {human_size(size)}", servers=servers)

    def task():
        segs = d.folder.get_text().strip().strip("/")
        parent = ""
        if segs:
            parent = str((yield req("POST", "/file/folder-path", {"parent": "", "path": segs}))["id"])
        s = yield req("POST", "/upload", {"parent": parent, "name": name, "size": size})
        sid, chunk, n = s["session_id"], s["chunk_size"], s["num_chunks"]
        d.progress.set_visible(True)
        # shortcut: chunks are read on the main loop, one at a time; fine for a
        # local disk, move to Gio async reads if big chunks ever stutter the UI.
        with open(local_path, "rb") as fh:
            for i in range(n):
                fh.seek(i * chunk)
                yield req("POST", f"/upload/{sid}/chunk", data=fh.read(chunk),
                          headers={"X-Chunk-Index": str(i)})
                done = min(size, (i + 1) * chunk)
                d.progress.set_fraction(done / size if size else 1)
                d.progress.set_text(f"{human_size(done)} / {human_size(size)}")
        f = yield req("POST", f"/upload/{sid}/complete")
        r = yield req("POST", "/share", {"file_id": f["id"], **share_body(d.form())})
        copy_to_clipboard(r["url"], _("sent"))
        d.dialog.close()

    def send(*_a):
        d.busy(True)
        run(servers[d.server.get_selected()], task, lambda _e: d.busy(False))

    d.primary.connect("clicked", send)
    d.present()


# --- Menu --------------------------------------------------------------------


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
        f = files[0]
        if f.get_uri_scheme() == "file" and not f.is_directory():
            return [self._item("send", _("send"), open_send_dialog, f.get_location().get_path())]
        target = parse_dav_uri(f.get_uri())
        if not target:
            return []
        server, path = target
        if path == "/":
            return []
        is_dir = f.is_directory()
        items = [
            self._item("share-dlg", _("share_dlg"), open_share_dialog, server, path, is_dir),
            self._item("share", _("share"), run, server, lambda: share_link_task(path)),
        ]
        if not is_dir:
            items.append(self._item("direct", _("direct"), run, server, lambda: direct_link_task(path)))
        items.append(self._item("open", _("open"), run, server, lambda: open_task(server, path)))
        if not is_dir:
            items.append(self._item("lock", _("lock"), run, server, lambda: lock_task(path)))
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
            items.append(self._item("open-here", _("open_here"), run, server, lambda: open_task(server, path)))
        items.append(self._item("setup-bg", _("setup"), ask_token, server))
        return self._menu(items)
