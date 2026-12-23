"""Numbers over the buttons of the window in front, for "show numbers" then "click 5". Runs as its own process:
reads [[x, y], ...] (screen pixels) from stdin, draws them click-through without taking focus, closes by itself."""
import ctypes
import json
import sys
import tkinter as tk

SHOW_SECONDS = 30
CLEAR = "#010203"  # the see-through colour


def main() -> None:
    spots = json.loads(sys.stdin.read() or "[]")
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # the positions are real pixels
    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
    root.attributes("-topmost", True, "-transparentcolor", CLEAR)
    root.configure(bg=CLEAR)
    for n, (x, y) in enumerate(spots, 1):
        tk.Label(root, text=str(n), bg="#ffd400", fg="black", font=("Segoe UI", 10, "bold"), padx=3).place(x=x, y=y)
    root.update_idletasks()
    user32 = ctypes.windll.user32
    window = user32.GetParent(root.winfo_id()) or root.winfo_id()
    # layered + click-through + never activated + not in the taskbar
    user32.SetWindowLongW(window, -20, user32.GetWindowLongW(window, -20) | 0x80000 | 0x20 | 0x08000000 | 0x80)
    root.after(SHOW_SECONDS * 1000, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
