#!/usr/bin/env python3
import atexit
import json
import logging
import signal
import subprocess
import threading
import time
import tkinter as tk
import typing
from collections.abc import MutableMapping

import pystray
from PIL import Image, ImageDraw
from pynput import keyboard as pynput_keyboard

# === Logging setup ===
logging.basicConfig(
    level=logging.DEBUG,  # Change to INFO to reduce verbosity
    format="%(asctime)s.%(msecs)04d [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)


def handle_exit(signum, frame):
    logging.info(f"Received signal {signum}, clearing cache")
    clear_cache()
    # If you want, also stop the tray icon cleanly
    # icon.stop()  # if accessible here
    exit(0)


signal.signal(signal.SIGINT, handle_exit)  # Ctrl+C
signal.signal(signal.SIGTERM, handle_exit)  # system shutdown / kill

CLEAR_PASSWORD_AFTER_SECONDS = 10


# === SecureDict for passwords in memory ===
class SecureDict(MutableMapping[str, str]):
    """A dict-like object that stores values as bytearray and zeroes memory on deletion."""

    def __init__(self, *args, **kwargs):
        self._store: dict[str, bytearray] = {}
        for k, v in dict(*args, **kwargs).items():
            self[k] = v

    def __getitem__(self, key: str) -> str:
        return self._store[key].decode("utf-8")

    def __setitem__(self, key: str, value: str) -> None:
        self._store[key] = bytearray(value.encode("utf-8"))

    def __delitem__(self, key: str) -> None:
        for i in range(len(self._store[key])):
            self._store[key][i] = 0
        del self._store[key]

    def __iter__(self):
        return iter(self._store)

    def __len__(self) -> int:
        return len(self._store)

    def clear(self) -> None:
        for key in list(self._store.keys()):
            del self[key]


# === Clipboard helpers ===
def copy_to_clipboard(text: str) -> None:
    _ = subprocess.run(
        ["xclip", "-selection", "clipboard"],
        input=text,
        text=True,
        check=True,
    )


def clear_clipboard_after_seconds(delay: int = 15) -> None:
    def _clear() -> None:
        time.sleep(delay)
        _ = subprocess.run(
            ["xclip", "-selection", "clipboard"],
            input="",
            text=True,
        )
        logging.info("Clipboard cleared")

    threading.Thread(target=_clear, daemon=True).start()


# === Window placement ===
def center_window_on_pointer(root: tk.Tk, width: int, height: int) -> None:
    root.update_idletasks()
    pointer_x = root.winfo_pointerx()
    pointer_y = root.winfo_pointery()
    x = pointer_x - (width // 2)
    y = pointer_y - (height // 2)
    root.geometry(f"{width}x{height}+{x}+{y}")


# === Cache ===
_cache: list[dict[str, typing.Any]] | None = None
_cache_lock = threading.Lock()


def fetch_items() -> list[dict[str, typing.Any]]:
    logging.debug("Fetching items from ProtonPass CLI")
    result = subprocess.run(
        [
            "pass-cli",
            "item",
            "list",
            "Personal",
            "--filter-type",
            "login",
            "--output",
            "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    items = json.loads(result.stdout)["items"]
    for item in items:
        login = item["content"]["content"].get("Login", {})
        secure_login = SecureDict()
        if "username" in login:
            secure_login["username"] = login["username"]
        if "password" in login:
            secure_login["password"] = login["password"]
        item["content"]["content"]["Login"] = secure_login
    return items


def get_cached_items() -> list[dict[str, typing.Any]]:
    global _cache
    with _cache_lock:
        if _cache is None:
            logging.debug("Cache miss: fetching items")
            _cache = fetch_items()
        return _cache


def refresh_cache_background() -> None:
    def _refresh() -> None:
        logging.debug("Refreshing cache in background")
        items = fetch_items()
        with _cache_lock:
            global _cache
            _cache = items
        logging.debug("Cache refresh complete")

    threading.Thread(target=_refresh, daemon=True).start()


# === Quick access GUI ===
def search_vault() -> None:
    logging.debug("Opening quick access window")
    items = get_cached_items()
    refresh_cache_background()

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    WIDTH, HEIGHT = 600, 400
    center_window_on_pointer(root, WIDTH, HEIGHT)
    root.deiconify()
    root.focus_force()
    root.grab_set_global()
    root.configure(bg="#1e1e1e")

    search_var = tk.StringVar()
    entry = tk.Entry(
        root,
        textvariable=search_var,
        font=("Sans", 14),
        bg="#2b2b2b",
        fg="white",
        insertbackground="white",
        relief="flat",
    )
    entry.pack(fill="x", padx=10, pady=10)
    entry.focus_set()

    listbox = tk.Listbox(
        root,
        font=("Sans", 12),
        bg="#1e1e1e",
        fg="white",
        selectbackground="#444",
        activestyle="none",
        relief="flat",
    )
    listbox.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    filtered_items: list[dict[str, typing.Any]] = []

    def update_list(*_: typing.Any) -> None:
        query = search_var.get().lower()
        listbox.delete(0, tk.END)
        filtered_items.clear()
        for item in items:
            title = item["content"]["title"]
            if query in title.lower():
                filtered_items.append(item)
                listbox.insert(tk.END, title)
        if filtered_items:
            listbox.selection_set(0)

    search_var.trace_add("write", update_list)
    update_list()

    def copy_username(_: typing.Any = None) -> None:
        sel = listbox.curselection()
        if not sel:
            return
        item = filtered_items[sel[0]]
        username = item["content"]["content"]["Login"].get("username") or ""
        if not username:
            logging.warning("Username empty")
            return
        copy_to_clipboard(username)
        logging.info(f"Copied username for {item['content']['title']}")
        root.grab_release()
        root.destroy()

    def copy_password(_: typing.Any = None) -> None:
        sel = listbox.curselection()
        if not sel:
            return
        item = filtered_items[sel[0]]
        password = item["content"]["content"]["Login"].get("password") or ""
        if not password:
            logging.warning("Password empty")
            return
        copy_to_clipboard(password)
        clear_clipboard_after_seconds(CLEAR_PASSWORD_AFTER_SECONDS)
        logging.info(f"Copied password for {item['content']['title']}")
        root.destroy()

    root.bind_all("<Escape>", lambda _: root.destroy())
    root.bind("<Control-c>", copy_username)
    root.bind("<Control-C>", copy_username)
    root.bind("<Control-Shift-c>", copy_password)
    root.bind("<Control-Shift-C>", copy_password)

    logging.debug("Entering window main loop")
    root.mainloop()


# === System tray ===
def create_image() -> Image.Image:
    image = Image.new("RGB", (64, 64), color=(0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([16, 16, 48, 48], fill=(255, 255, 255))
    logging.debug("Created tray icon image")
    return image


def on_quit(icon) -> None:
    logging.info("Quitting application via tray icon")
    icon.stop()


def tray_thread() -> None:
    logging.info("Starting system tray thread")
    icon = pystray.Icon("ProtonPassQuickAccess", create_image(), "ProtonPass QA")
    icon.menu = pystray.Menu(
        pystray.MenuItem(
            "Search Vault", lambda: threading.Thread(target=search_vault).start()
        ),
        pystray.MenuItem("Quit", lambda: on_quit(icon)),
    )
    icon.run()


# === Global hotkey ===
def hotkey_thread() -> None:
    logging.info("Starting hotkey listener thread")

    def on_activate() -> None:
        logging.info("Global hotkey pressed, launching search")
        threading.Thread(target=search_vault).start()

    COMBO = {
        pynput_keyboard.Key.ctrl_l,
        pynput_keyboard.Key.alt_l,
        pynput_keyboard.KeyCode(char="p"),
    }
    current_keys: set[pynput_keyboard.Key | pynput_keyboard.KeyCode | None] = set()

    def on_press(key: pynput_keyboard.Key | pynput_keyboard.KeyCode | None) -> None:
        current_keys.add(key)
        if COMBO <= current_keys:
            on_activate()

    def on_release(key: pynput_keyboard.Key | pynput_keyboard.KeyCode | None) -> None:
        current_keys.discard(key)

    with pynput_keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
        listener.join()


def clear_cache():
    global _cache
    with _cache_lock:
        if _cache:
            for item in _cache:
                del item["content"]["content"]["Login"]
            _cache = None
    logging.info("Cache cleared on exit")


atexit.register(clear_cache)


# === Start threads ===
logging.info("Starting application threads")
threading.Thread(target=tray_thread, daemon=True).start()
threading.Thread(target=hotkey_thread, daemon=True).start()

# Keep main thread alive
logging.info("Application running, main thread sleeping")
while True:
    time.sleep(1)
