import base64
import queue
import sys
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import cv2
import numpy as np
import serial
from serial.tools import list_ports

import plotter

BAUD = 115200
CAMERA = 0
COUNTDOWN = 3
MIRROR = True
FLIP_X = False
FLIP_Y = False
DARK_LEVEL = 60
VIEW_W, VIEW_H = 300, 420
PHOTOS = Path(__file__).resolve().parent / "photos"


def to_tk(img, max_w=VIEW_W, max_h=VIEW_H):
    h, w = img.shape[:2]
    k = min(max_w / w, max_h / h)
    img = cv2.resize(img, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA)
    ok, png = cv2.imencode(".png", img)
    return tk.PhotoImage(data=base64.b64encode(png.tobytes()))


def find_camera():
    if sys.platform.startswith("win"):
        backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY]
    else:
        backends = [cv2.CAP_ANY]
    numbers = [CAMERA] + [n for n in (0, 1, 2) if n != CAMERA]
    for number in numbers:
        for backend in backends:
            cam = cv2.VideoCapture(number, backend)
            if cam.isOpened():
                for _ in range(10):
                    ok, _frame = cam.read()
                    if ok:
                        print(f"Camera {number} opened (mode {backend})")
                        return cam
                    time.sleep(0.05)
            cam.release()
    return None


class PlotterLink:

    def __init__(self, port, events):
        self.ser = serial.Serial(port, BAUD, timeout=0.2)
        self.events = events
        self.replies = queue.Queue()
        self.stopped = threading.Event()
        self.restarted = threading.Event()
        self.running = True
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self):
        while self.running:
            try:
                line = self.ser.readline().decode(errors="ignore").strip()
            except (serial.SerialException, OSError):
                self.events.put(("disconnected", ""))
                return
            if not line:
                continue
            if line.startswith("#"):
                text = line[1:].strip()
                if text.startswith("Pen Plotter"):
                    self.restarted.set()
                self.events.put(("plotter", text))
            elif line == "STOP":
                self.stopped.set()
            else:
                self.replies.put(line)

    def send(self, command):
        while not self.replies.empty():
            self.replies.get_nowait()
        self.ser.write((command + "\n").encode())
        other = []
        while self.running:
            if self.stopped.is_set():
                return False, ["stopped"]
            if self.restarted.is_set():
                return False, ["restarted"]
            try:
                reply = self.replies.get(timeout=0.3)
            except queue.Empty:
                continue
            if reply == "ok":
                return True, other
            if reply.startswith("error"):
                return False, other + [reply]
            other.append(reply)
        return False, ["disconnected"]

    def close(self):
        self.running = False
        try:
            self.ser.close()
        except Exception:
            pass


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.link = None
        self.busy = False
        self.cancel = threading.Event()
        self.paused = False
        self.lines = None
        self.commands = None
        self.cam = None
        self.cam_end = 0
        self.light_checked = False

        root.title("XY Pen Plotter")
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        top = ttk.Frame(root, padding=8)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="Plotter port:").pack(side="left")
        self.port_box = ttk.Combobox(top, width=12, state="readonly")
        self.port_box.pack(side="left", padx=4)
        ttk.Button(top, text="Refresh", command=self.refresh_ports).pack(side="left")
        self.connect_btn = ttk.Button(top, text="Connect", command=self.toggle_connect)
        self.connect_btn.pack(side="left", padx=4)
        self.conn_label = ttk.Label(top, text="Not connected", foreground="gray")
        self.conn_label.pack(side="left", padx=8)

        mid = ttk.Frame(root, padding=8)
        mid.grid(row=1, column=0)
        ttk.Label(mid, text="Photo").grid(row=0, column=0)
        ttk.Label(mid, text="Drawing").grid(row=0, column=1)
        self._blank = to_tk(np.full((VIEW_H, VIEW_W), 255, np.uint8))
        self.photo_view = tk.Label(mid, image=self._blank, bg="white", relief="solid", bd=1)
        self.photo_view.grid(row=1, column=0, padx=6)
        self.draw_view = tk.Label(mid, image=self._blank, bg="white", relief="solid", bd=1)
        self.draw_view.grid(row=1, column=1, padx=6)
        self.info_label = ttk.Label(mid, text="Choose a photo or take one with the webcam")
        self.info_label.grid(row=2, column=0, columnspan=2, pady=4)

        btns = ttk.Frame(root, padding=8)
        btns.grid(row=2, column=0)
        self.choose_btn = ttk.Button(btns, text="Choose photo...", command=self.choose_photo)
        self.webcam_btn = ttk.Button(btns, text="Webcam photo", command=self.webcam_photo)
        self.draw_btn = ttk.Button(btns, text="Draw", command=self.start_drawing)
        self.stop_btn = ttk.Button(btns, text="Stop", command=self.stop_drawing)
        self.pen_btn = ttk.Button(btns, text="Pen test", command=lambda: self.simple_command("PENTEST"))
        self.home_btn = ttk.Button(btns, text="Home", command=lambda: self.simple_command("G28"))
        for i, b in enumerate([self.choose_btn, self.webcam_btn, self.draw_btn,
                               self.stop_btn, self.pen_btn, self.home_btn]):
            b.grid(row=0, column=i, padx=3)


        bottom = ttk.Frame(root, padding=8)
        bottom.grid(row=3, column=0, sticky="ew")
        self.progress = ttk.Progressbar(bottom, length=620, maximum=100)
        self.progress.pack()
        self.status = ttk.Label(bottom, text="")
        self.status.pack(anchor="w", pady=(4, 0))
        self.plotter_msg = ttk.Label(bottom, text="Plotter screen: -", foreground="gray")
        self.plotter_msg.pack(anchor="w")

        self.refresh_ports()
        self.update_buttons()
        self.root.after(100, self.check_events)

    def set_status(self, text):
        self.status.config(text=text)

    def update_buttons(self):
        connected = self.link is not None
        free = not self.busy
        self.choose_btn.config(state="normal" if free else "disabled")
        self.webcam_btn.config(state="normal" if free else "disabled")
        self.draw_btn.config(state="normal" if (free and connected and self.commands) else "disabled")
        self.stop_btn.config(state="normal" if (self.busy and connected) else "disabled")
        self.pen_btn.config(state="normal" if (free and connected) else "disabled")
        self.home_btn.config(state="normal" if (free and connected) else "disabled")

    def run_in_background(self, work):
        threading.Thread(target=work, daemon=True).start()

    def refresh_ports(self):
        ports = list(list_ports.comports())
        names = [p.device for p in ports]
        self.port_box["values"] = names
        for p in ports:
            text = f"{p.description} {p.manufacturer or ''}".lower()
            if any(k in text for k in ("arduino", "ch340", "ch341", "usb serial", "usb-serial")):
                self.port_box.set(p.device)
                return
        if names:
            self.port_box.set(names[0])

    def toggle_connect(self):
        if self.link:
            self.link.close()
            self.link = None
            self.connect_btn.config(text="Connect")
            self.conn_label.config(text="Not connected", foreground="gray")
            self.update_buttons()
            return
        port = self.port_box.get()
        if not port:
            messagebox.showwarning("Plotter", "No port found. Plug in the plotter and press Refresh.")
            return
        try:
            self.link = PlotterLink(port, self.events)
        except serial.SerialException as e:
            messagebox.showerror("Plotter", f"Could not open {port}.\nIs the Arduino Serial Monitor open?\n\n{e}")
            return
        self.connect_btn.config(text="Disconnect")
        self.conn_label.config(text=f"Connected to {port}", foreground="green")
        self.set_status("The plotter restarts and goes home...")
        self.update_buttons()

    def choose_photo(self):
        path = filedialog.askopenfilename(
            title="Choose a photo",
            filetypes=[("Pictures", "*.jpg *.jpeg *.png *.bmp"), ("All files", "*.*")])
        if not path:
            return
        try:
            gray = plotter.load_image(path)
        except ValueError as e:
            messagebox.showerror("Photo", str(e))
            return
        self.show_photo(gray)

    def show_photo(self, gray):
        self._photo_img = to_tk(gray)
        self.photo_view.config(image=self._photo_img)
        self.lines, self.commands = plotter.make_drawing(gray, FLIP_X, FLIP_Y)
        self._draw_img = to_tk(plotter.render_preview(self.lines))
        self.draw_view.config(image=self._draw_img)
        draw, travel, minutes = plotter.stats(self.lines)
        self.info_label.config(text=f"{len(self.lines)} lines, about {max(1, round(minutes))} min to draw")
        self.progress["value"] = 0
        self.update_buttons()

    def webcam_photo(self):
        self.busy = True
        self.update_buttons()
        if not self.link:
            self.open_camera(check_brightness=True)
            return
        self.set_status("Checking the light...")

        def work():
            ok, other = self.link.send("LIGHT")
            answer = next((o for o in other if o.startswith("LIGHT")), "LIGHT NOSENSOR")
            self.events.put(("light", answer))
        self.run_in_background(work)

    def open_camera(self, check_brightness):
        self.set_status("Opening the camera...")
        self.root.update_idletasks()
        self.cam = find_camera()
        if self.cam is None:
            self.busy = False
            self.update_buttons()
            if self.link:
                self.run_in_background(lambda: self.link.send("READY"))
            messagebox.showerror("Webcam",
                "Could not open the camera.\n\n"
                "- Close other apps that use it (Camera, Teams, Zoom, browser tabs).\n"
                "- Windows Settings > Privacy & security > Camera:\n"
                "  turn on 'Camera access' and 'Let desktop apps access your camera'.\n"
                "- Check the laptop has no camera privacy switch / F-key turned off.")
            return
        self.cam_end = time.time() + COUNTDOWN + 1
        self.light_checked = not check_brightness
        self.set_status("Look at the camera!")
        self.camera_frame()

    def camera_frame(self):
        ok, frame = self.cam.read()
        if ok and MIRROR:
            frame = cv2.flip(frame, 1)
        left = self.cam_end - time.time()
        if ok and not self.light_checked and left <= COUNTDOWN:
            self.light_checked = True
            brightness = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).mean()
            if brightness < DARK_LEVEL:
                self.set_status(f"Too dark (brightness {brightness:.0f}) - add some light, the photo may be poor")
        if ok and left > 0:
            h, w = frame.shape[:2]
            show = frame.copy()
            target = (plotter.MAX_X - 2 * plotter.MARGIN) / (plotter.MAX_Y - 2 * plotter.MARGIN)
            bw = int(h * target)
            x0 = (w - bw) // 2
            cv2.rectangle(show, (x0, 0), (x0 + bw, h - 1), (0, 200, 0), 3)
            if left <= COUNTDOWN:
                cv2.putText(show, str(int(left) + 1), (w // 2 - 35, h // 2 + 35),
                            cv2.FONT_HERSHEY_SIMPLEX, 3.5, (0, 200, 0), 8)
            self._cam_img = to_tk(show, VIEW_W, VIEW_H)
            self.photo_view.config(image=self._cam_img)
            self.root.after(30, self.camera_frame)
            return

        self.cam.release()
        self.cam = None
        if self.link:
            self.run_in_background(lambda: self.link.send("READY"))
        self.busy = False
        if not ok:
            self.update_buttons()
            messagebox.showerror("Webcam", "The camera didn't give a picture.")
            return
        photo = plotter.crop_to_paper(frame)
        PHOTOS.mkdir(exist_ok=True)
        path = PHOTOS / time.strftime("photo_%Y%m%d_%H%M%S.jpg")
        plotter.save_image(path, photo)
        gray = cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY)
        if gray.mean() < 60:
            self.set_status(f"Photo saved ({path.name}) - it is quite dark, the drawing may be poor")
        else:
            self.set_status(f"Photo saved: {path.name}")
        self.show_photo(plotter.prepare_gray(gray))

    def start_drawing(self):
        self.busy = True
        self.cancel.clear()
        self.link.stopped.clear()
        self.link.restarted.clear()
        self.progress["value"] = 0
        self.update_buttons()
        self.set_status("Starting...")
        self.run_in_background(self.draw_worker)

    def draw_worker(self):
        link = self.link
        ok, other = link.send("START")
        if not ok:
            reason = "no paper on the plotter" if "error: no paper" in other else ", ".join(other)
            self.events.put(("finished", f"Could not start: {reason}"))
            return
        total = len(self.commands)
        start = time.time()
        for i, command in enumerate(self.commands, 1):
            if self.cancel.is_set():
                link.send("ABORT")
                self.events.put(("finished", "Stopped"))
                return
            ok, other = link.send(command)
            if link.restarted.is_set():
                self.events.put(("finished", "STOPPED: the Arduino restarted by itself during the drawing. "
                                             "This is usually a power problem - give the servo its own 5V."))
                self.events.put(("restart_warning", ""))
                return
            if link.stopped.is_set():
                self.events.put(("finished", "Stopped"))
                return
            if i % 10 == 0 or i == total:
                minutes = (time.time() - start) / 60
                self.events.put(("progress", (i * 100 // total, f"Drawing... {i}/{total} ({minutes:.1f} min)")))
        self.events.put(("finished", "Done!"))

    def stop_drawing(self):
        self.cancel.set()
        if self.paused and self.link:
            self.link.ser.write(b"ABORT\n")
        self.set_status("Stopping...")

    def simple_command(self, command):
        self.busy = True
        self.update_buttons()

        def work():
            self.link.send(command)
            self.events.put(("finished", ""))
        self.run_in_background(work)

    def check_events(self):
        while not self.events.empty():
            kind, data = self.events.get_nowait()
            if kind == "plotter":
                self.plotter_msg.config(text=f"Plotter screen: {data}")
                self.paused = data.startswith("No paper! | Paused")
                if self.paused and self.busy:
                    self.set_status("Paused: put the paper back (or press Stop)")
                if self.status.cget("text").startswith("The plotter restarts") and data.startswith("Ready"):
                    self.set_status("Plotter ready")
            elif kind == "progress":
                self.progress["value"] = data[0]
                self.set_status(data[1])
            elif kind == "light":
                if data == "LIGHT DARK":
                    self.set_status("Too dark - add some light, the photo may be poor")
                self.open_camera(check_brightness=(data == "LIGHT NOSENSOR"))
            elif kind == "finished":
                self.busy = False
                if data:
                    self.set_status(data)
                self.update_buttons()
            elif kind == "restart_warning":
                messagebox.showwarning(
                    "Plotter restarted",
                    "The Arduino restarted by itself in the middle of the drawing,\n"
                    "so it lost track of where the pen is. The drawing was stopped.\n\n"
                    "Most likely cause: the servo takes too much power from the USB 5V.\n"
                    "Fix: power the servo from its own 5V (e.g. a 12V-to-5V converter),\n"
                    "with GND connected to the Arduino GND.")
            elif kind == "disconnected":
                if self.link:
                    self.link.close()
                self.link = None
                self.busy = False
                self.connect_btn.config(text="Connect")
                self.conn_label.config(text="Disconnected", foreground="red")
                self.update_buttons()
        self.root.after(100, self.check_events)

    def on_close(self):
        if self.cam:
            self.cam.release()
        if self.link:
            self.link.close()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
