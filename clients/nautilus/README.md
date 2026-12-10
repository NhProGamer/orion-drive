# Orion Drive for GNOME Files (Nautilus)

Adds an **Orion Drive** submenu to files and folders opened through the Orion
Drive WebDAV mount:

- **Copy share link**: reuses an existing plain read share of the item, or
  creates one, and copies its `/s/…` URL.
- **Copy direct link** (files): reuses or creates a direct download link.
- **Open in Orion Drive**: opens the file or folder in the web app.
- **Lock / unlock** (files).
- **Set up token…**

Right-clicking an empty area of a mounted folder offers **Open this folder in
Orion Drive**.

The files themselves are handled by GNOME's own WebDAV support (GVfs); the
extension only adds the Orion Drive actions on top.

## Requirements

- Nautilus 43 or later with `nautilus-python` (Nautilus API 4.x)
- `libsecret` and the GNOME keyring (the token is stored there)

On Fedora: `sudo dnf install nautilus-python` (on Silverblue/Bluefin:
`rpm-ostree install nautilus-python`). On Debian/Ubuntu:
`sudo apt install python3-nautilus`.

## Install

```sh
mkdir -p ~/.local/share/nautilus-python/extensions
cp oriondrive.py ~/.local/share/nautilus-python/extensions/
nautilus -q
```

## Set up

1. **Mount the drive** in Files: *Other Locations → Connect to Server*,
   `davs://your-server/dav/` (`dav://` for plain HTTP), with the credentials of
   a WebDAV account created in Orion Drive (account menu → WebDAV).
2. **Create a personal access token** in Orion Drive (account menu → API
   tokens). It must be **read-write**: creating links and locking are writes.
3. In the mounted folder, right-click a file → *Orion Drive → Set up token…*
   and paste it. You are also asked for it on first use.

The server address is taken from the mount, so one token is stored per server,
and several Orion Drive servers can be used side by side.

## Uninstall

```sh
rm ~/.local/share/nautilus-python/extensions/oriondrive.py
nautilus -q
secret-tool clear server https://your-server   # forget the stored token
```

## Limits

- The menu only appears in Nautilus, on items of a `dav://`/`davs://` mount
  whose path goes through `/dav/`, and for a single selected item.
- Actions take a moment: they call the server in the background and report
  through a desktop notification.

## Tests

```sh
python3 -m unittest clients/nautilus/test_oriondrive.py
```
