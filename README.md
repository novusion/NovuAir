# NovuAir

Simple AirDrop-like file transfer between Windows and Mac on your local network.

## Features
- Send files between computers on the same Wi-Fi/LAN, in both directions
- Automatic discovery of other computers running NovuAir
- Phones and other devices need nothing installed: just open the address in a browser
- Works on Windows and macOS
- On Windows it runs quietly in the background with a tray icon and starts when you sign in
- A single Python file, no server or account needed

## Requirements
- Python 3.9 or newer ([python.org](https://www.python.org/downloads/))
- All devices on the same network
- For the tray icon: `pystray` and `Pillow` (the Windows installer adds them)

## Windows: install (background + autostart)
1. Clone or download this repository, for example to `C:\NovuAir`.
2. Double-click **`install-windows.bat`**.
3. When Windows Firewall asks, allow access on **private networks**.

NovuAir now runs in the background (no console window) with an icon in the system tray,
and it starts automatically every time you sign in to Windows.

Tray icon menu:
- **Open NovuAir** (or double-click the icon) opens the app in your browser
- **Open received files** opens the folder with received files
- **Start with Windows** turns autostart on or off
- **Quit** stops NovuAir

To stop it and remove it from startup, run **`uninstall-windows.bat`**.
To see its output while troubleshooting, quit it from the tray and run **`start.bat`**.

## macOS
```bash
git clone https://github.com/novusion/NovuAir.git
cd NovuAir
python3 drop.py
```
Or double-click `Drop.command`. With `pystray` and `Pillow` installed,
`python3 drop.py --tray` runs it with a menu bar icon instead of opening the browser.

## Usage
1. Start NovuAir on both computers. Each one shows the other on its page.
2. Click a device (or drag files onto it) and pick the files to send.
3. Files land in the receiver's `Downloads/Drop` folder.

From a phone or another device on the same Wi-Fi, open the address NovuAir shows
(for example `http://192.168.0.10:8765`) in a browser; no install is needed.

## Command line
| Command | What it does |
| --- | --- |
| `python drop.py` | Run in a console and open the browser |
| `python drop.py --tray` | Run in the background with a tray icon |
| `python drop.py --install` | Windows: start at sign-in and launch in the background |
| `python drop.py --uninstall` | Windows: remove from startup and stop it |

Settings via environment variables: `DROP_PORT` (default `8765`), `DROP_NAME`
(name shown to others), `DROP_DIR` (where received files go), `DROP_NO_BROWSER`.
On Windows, the background log is at `%LOCALAPPDATA%\NovuAir\drop.log`.

NovuAir uses TCP port 8765 for transfers and UDP port 8766 for discovery.
It has no passwords or encryption, so use it only on networks you trust.

## License
MIT
