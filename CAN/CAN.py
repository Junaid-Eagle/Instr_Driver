import configparser
import csv
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import can
except ImportError:
    can = None


if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")
LOG_HEADER = (
    "Time",
    "Direction",
    "CAN ID",
    "Type",
    "DLC",
    "Data (HEX)",
    "Error",
    "Bus Timestamp",
)


def parse_hex_payload(text):
    text = text.strip().replace(" ", "").replace(",", "")
    if not text:
        return b""
    if text.lower().startswith("0x"):
        text = text[2:]
    if len(text) % 2:
        raise ValueError("Payload HEX must contain complete byte pairs")
    try:
        payload = bytes.fromhex(text)
    except ValueError as exc:
        raise ValueError("Payload contains invalid hexadecimal characters") from exc
    if len(payload) > 64:
        raise ValueError("CAN payload cannot exceed 64 bytes")
    return payload


def parse_can_id(text):
    text = text.strip()
    value = int(text, 16) if text.lower().startswith("0x") else int(text, 0)
    if value < 0:
        raise ValueError("CAN ID cannot be negative")
    if value > 0x1FFFFFFF:
        raise ValueError("CAN ID cannot exceed 29-bit value")
    return value


def build_filters(text):
    if not text.strip():
        return None
    filters = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        if "-" in item:
            start_text, end_text = item.split("-", 1)
            start = parse_can_id(start_text)
            end = parse_can_id(end_text)
            if end < start:
                raise ValueError("Filter range end must be greater than or equal to start")
            if end - start > 4095:
                raise ValueError("Filter ranges cannot contain more than 4096 IDs")
            for can_id in range(start, end + 1):
                filters.append({"can_id": can_id, "can_mask": 0x1FFFFFFF})
        else:
            can_id = parse_can_id(item)
            filters.append({"can_id": can_id, "can_mask": 0x1FFFFFFF})
    return filters or None


class CANApplication(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CAN Communication Console")
        self.geometry("1280x820")
        self.minsize(1100, 700)

        self.events = queue.Queue()
        self.bus = None
        self.receiver_thread = None
        self.periodic_thread = None
        self.periodic_stop = threading.Event()
        self.receive_stop = threading.Event()
        self.worker_busy = False
        self.tx_count = 0
        self.rx_count = 0
        self.error_count = 0
        self.log_rows = []

        self.load_configuration()
        self.build_ui()
        self.after(100, self.process_events)

    def load_configuration(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(CONFIG_PATH, encoding="utf-8")

        def get(section, option, fallback):
            return parser.get(section, option, fallback=fallback) if parser.has_section(section) else fallback

        self.interface_name = tk.StringVar(value=get("CAN", "Interface", "virtual"))
        self.channel_name = tk.StringVar(value=get("CAN", "Channel", "virtual1"))
        self.bitrate = tk.IntVar(value=int(get("CAN", "Bitrate", "500000")))
        self.fd_enabled = tk.BooleanVar(value=get("CAN", "CAN FD", "False").lower() in ("1", "true", "yes", "on"))
        self.data_bitrate = tk.IntVar(value=int(get("CAN", "Data Bitrate", "2000000")))
        self.receive_own = tk.BooleanVar(value=get("CAN", "Receive Own Messages", "False").lower() in ("1", "true", "yes", "on"))
        self.local_loopback = tk.BooleanVar(value=get("CAN", "Local Loopback", "False").lower() in ("1", "true", "yes", "on"))
        self.error_frames = tk.BooleanVar(value=get("CAN", "Receive Error Frames", "False").lower() in ("1", "true", "yes", "on"))
        self.receive_filters = tk.StringVar(value=get("CAN", "Receive Filters", ""))
        self.receive_timeout = tk.DoubleVar(value=float(get("CAN", "Receive Timeout", "0.2")))

        self.tx_id = tk.StringVar(value=get("Transmit", "CAN ID", "0x123"))
        self.tx_extended = tk.BooleanVar(value=get("Transmit", "Extended ID", "False").lower() in ("1", "true", "yes", "on"))
        self.tx_fd = tk.BooleanVar(value=get("Transmit", "CAN FD Frame", "False").lower() in ("1", "true", "yes", "on"))
        self.tx_brs = tk.BooleanVar(value=get("Transmit", "Bit Rate Switch", "False").lower() in ("1", "true", "yes", "on"))
        self.tx_remote = tk.BooleanVar(value=get("Transmit", "Remote Frame", "False").lower() in ("1", "true", "yes", "on"))
        self.tx_payload = tk.StringVar(value=get("Transmit", "Payload HEX", "DE AD BE EF"))
        self.tx_periodic = tk.BooleanVar(value=get("Transmit", "Periodic", "False").lower() in ("1", "true", "yes", "on"))
        self.tx_interval = tk.DoubleVar(value=float(get("Transmit", "Interval Seconds", "1.0")))

        self.monitor_limit = tk.IntVar(value=int(get("Monitor", "Maximum Rows", "1000")))
        self.auto_scroll = tk.BooleanVar(value=get("Monitor", "Auto Scroll", "True").lower() in ("1", "true", "yes", "on"))
        self.show_tx = tk.BooleanVar(value=get("Monitor", "Show Transmitted", "True").lower() in ("1", "true", "yes", "on"))
        self.show_rx = tk.BooleanVar(value=get("Monitor", "Show Received", "True").lower() in ("1", "true", "yes", "on"))
        self.show_errors = tk.BooleanVar(value=get("Monitor", "Show Error Frames", "True").lower() in ("1", "true", "yes", "on"))

    def save_configuration(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser["CAN"] = {
            "Interface": self.interface_name.get().strip(),
            "Channel": self.channel_name.get().strip(),
            "Bitrate": str(self.bitrate.get()),
            "CAN FD": str(self.fd_enabled.get()),
            "Data Bitrate": str(self.data_bitrate.get()),
            "Receive Own Messages": str(self.receive_own.get()),
            "Local Loopback": str(self.local_loopback.get()),
            "Receive Error Frames": str(self.error_frames.get()),
            "Receive Filters": self.receive_filters.get().strip(),
            "Receive Timeout": str(self.receive_timeout.get()),
        }
        parser["Transmit"] = {
            "CAN ID": self.tx_id.get().strip(),
            "Extended ID": str(self.tx_extended.get()),
            "CAN FD Frame": str(self.tx_fd.get()),
            "Bit Rate Switch": str(self.tx_brs.get()),
            "Remote Frame": str(self.tx_remote.get()),
            "Payload HEX": self.tx_payload.get().strip(),
            "Periodic": str(self.tx_periodic.get()),
            "Interval Seconds": str(self.tx_interval.get()),
        }
        parser["Monitor"] = {
            "Maximum Rows": str(self.monitor_limit.get()),
            "Auto Scroll": str(self.auto_scroll.get()),
            "Show Transmitted": str(self.show_tx.get()),
            "Show Received": str(self.show_rx.get()),
            "Show Error Frames": str(self.show_errors.get()),
        }
        with CONFIG_PATH.open("w", encoding="utf-8") as config_file:
            parser.write(config_file)
        self.status_var.set("Configuration saved")
        self.append_output(f"Configuration saved: {CONFIG_PATH}")

    def build_ui(self):
        self.configure(padx=10, pady=10)

        config_frame = ttk.LabelFrame(self, text="CAN Configuration", padding=8)
        config_frame.pack(fill="x")

        labels = (
            ("Interface", 0, 0),
            ("Channel", 0, 2),
            ("Nominal Bitrate", 0, 4),
            ("Data Bitrate", 0, 6),
        )
        for text, row, column in labels:
            ttk.Label(config_frame, text=text).grid(row=row, column=column, padx=(0, 5), pady=4, sticky="w")

        interface_values = ["virtual", "pcan", "kvaser", "socketcan", "usb2can", "ixxat", "nican", "vector", "serial"]
        self.interface_combo = ttk.Combobox(config_frame, textvariable=self.interface_name, values=interface_values, width=14)
        self.interface_combo.grid(row=0, column=1, padx=(0, 12), pady=4)
        ttk.Entry(config_frame, textvariable=self.channel_name, width=18).grid(row=0, column=3, padx=(0, 12), pady=4)
        ttk.Spinbox(config_frame, from_=10000, to=1000000, increment=10000, textvariable=self.bitrate, width=12).grid(row=0, column=5, padx=(0, 12), pady=4)
        ttk.Spinbox(config_frame, from_=100000, to=10000000, increment=100000, textvariable=self.data_bitrate, width=12).grid(row=0, column=7, padx=(0, 12), pady=4)

        ttk.Checkbutton(config_frame, text="CAN FD", variable=self.fd_enabled).grid(row=1, column=0, padx=(0, 12), pady=4)
        ttk.Checkbutton(config_frame, text="Receive own", variable=self.receive_own).grid(row=1, column=1, padx=(0, 12), pady=4)
        ttk.Checkbutton(config_frame, text="Loopback", variable=self.local_loopback).grid(row=1, column=2, padx=(0, 12), pady=4)
        ttk.Checkbutton(config_frame, text="Error frames", variable=self.error_frames).grid(row=1, column=3, padx=(0, 12), pady=4)
        ttk.Label(config_frame, text="Receive timeout (s)").grid(row=1, column=4, padx=(0, 5), pady=4, sticky="w")
        ttk.Spinbox(config_frame, from_=0.01, to=10.0, increment=0.01, textvariable=self.receive_timeout, width=8).grid(row=1, column=5, padx=(0, 12), pady=4)
        self.connect_button = ttk.Button(config_frame, text="Connect", command=self.toggle_connection)
        self.connect_button.grid(row=1, column=6, padx=(0, 6), pady=4)
        ttk.Button(config_frame, text="Save Configuration", command=self.save_configuration).grid(row=1, column=7, pady=4)

        ttk.Label(config_frame, text="Receive filters (CAN IDs, ranges)").grid(row=2, column=0, columnspan=2, padx=(0, 5), pady=(8, 2), sticky="w")
        ttk.Entry(config_frame, textvariable=self.receive_filters).grid(row=3, column=0, columnspan=8, sticky="ew", pady=(0, 4))

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, pady=(8, 0))

        transmit_frame = ttk.LabelFrame(main, text="Transmit", padding=8)
        monitor_frame = ttk.LabelFrame(main, text="Receive Monitor", padding=8)
        main.add(transmit_frame, weight=1)
        main.add(monitor_frame, weight=3)

        row = 0
        ttk.Label(transmit_frame, text="CAN ID").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(transmit_frame, textvariable=self.tx_id, width=12).grid(row=row, column=1, pady=4)
        row += 1
        ttk.Checkbutton(transmit_frame, text="Extended ID", variable=self.tx_extended).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1
        ttk.Checkbutton(transmit_frame, text="CAN FD frame", variable=self.tx_fd).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1
        ttk.Checkbutton(transmit_frame, text="Bit rate switch", variable=self.tx_brs).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1
        ttk.Checkbutton(transmit_frame, text="Remote frame", variable=self.tx_remote).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1
        ttk.Label(transmit_frame, text="Payload HEX").grid(row=row, column=0, sticky="w", pady=(8, 2))
        ttk.Entry(transmit_frame, textvariable=self.tx_payload).grid(row=row, column=1, sticky="ew", pady=(8, 2))
        row += 1
        ttk.Checkbutton(transmit_frame, text="Periodic transmit", variable=self.tx_periodic).grid(row=row, column=0, columnspan=2, sticky="w", pady=4)
        row += 1
        ttk.Label(transmit_frame, text="Interval (s)").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Spinbox(transmit_frame, from_=0.01, to=3600.0, increment=0.1, textvariable=self.tx_interval, width=10).grid(row=row, column=1, pady=4)
        row += 1
        ttk.Button(transmit_frame, text="Transmit Once", command=self.transmit_once).grid(row=row, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        row += 1
        ttk.Button(transmit_frame, text="Start Periodic", command=self.toggle_periodic).grid(row=row, column=0, columnspan=2, sticky="ew", pady=4)
        transmit_frame.columnconfigure(1, weight=1)

        filter_row = ttk.Frame(monitor_frame)
        filter_row.pack(fill="x")
        ttk.Checkbutton(filter_row, text="Show TX", variable=self.show_tx).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(filter_row, text="Show RX", variable=self.show_rx).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(filter_row, text="Show errors", variable=self.show_errors).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(filter_row, text="Auto scroll", variable=self.auto_scroll).pack(side="left", padx=(0, 8))
        ttk.Label(filter_row, text="Max rows").pack(side="left", padx=(8, 4))
        ttk.Spinbox(filter_row, from_=100, to=100000, increment=100, textvariable=self.monitor_limit, width=8).pack(side="left")
        ttk.Button(filter_row, text="Clear", command=self.clear_monitor).pack(side="right")
        ttk.Button(filter_row, text="Export CSV", command=self.export_csv).pack(side="right", padx=(0, 6))

        columns = ("time", "direction", "can_id", "type", "dlc", "data", "timestamp")
        self.monitor_tree = ttk.Treeview(monitor_frame, columns=columns, show="headings", selectmode="browse")
        headings = ("Time", "Dir", "CAN ID", "Type", "DLC", "Data (HEX)", "Bus Timestamp")
        widths = (110, 55, 100, 100, 55, 280, 140)
        for column, heading, width in zip(columns, headings, widths):
            self.monitor_tree.heading(column, text=heading)
            self.monitor_tree.column(column, width=width, minwidth=width)
        self.monitor_tree.pack(fill="both", expand=True, pady=(8, 0))

        status_frame = ttk.Frame(self)
        status_frame.pack(fill="x", pady=(8, 0))
        self.connection_indicator = tk.Canvas(status_frame, width=16, height=16, highlightthickness=0)
        self.connection_indicator.pack(side="left")
        self.connection_indicator.create_oval(2, 2, 14, 14, fill="#9ca3af", outline="")
        self.status_var = tk.StringVar(value="Disconnected")
        ttk.Label(status_frame, textvariable=self.status_var).pack(side="left", padx=(6, 15))
        self.tx_status = tk.StringVar(value="TX: 0")
        self.rx_status = tk.StringVar(value="RX: 0")
        self.error_status = tk.StringVar(value="Errors: 0")
        ttk.Label(status_frame, textvariable=self.tx_status).pack(side="left", padx=(0, 12))
        ttk.Label(status_frame, textvariable=self.rx_status).pack(side="left", padx=(0, 12))
        ttk.Label(status_frame, textvariable=self.error_status).pack(side="left")

    def set_indicator(self, color):
        self.connection_indicator.delete("all")
        self.connection_indicator.create_oval(2, 2, 14, 14, fill=color, outline="")

    def append_output(self, text):
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] {text}")

    def toggle_connection(self):
        if self.bus is not None:
            self.disconnect()
            return
        if can is None:
            messagebox.showerror("Dependency Missing", "python-can is not installed.")
            return
        self.save_configuration()
        thread = threading.Thread(target=self.connect_worker, daemon=True)
        thread.start()

    def connect_worker(self):
        try:
            filters = build_filters(self.receive_filters.get())
            kwargs = {
                "interface": self.interface_name.get().strip(),
                "channel": self.channel_name.get().strip(),
                "bitrate": self.bitrate.get(),
                "receive_own_messages": self.receive_own.get(),
                "local_loopback": self.local_loopback.get(),
                "fd": self.fd_enabled.get(),
            }
            if self.fd_enabled.get():
                kwargs["data_bitrate"] = self.data_bitrate.get()
            if filters is not None:
                kwargs["can_filters"] = filters
            bus = can.interface.Bus(**kwargs)
            self.bus = bus
            self.events.put(("connected", f"{self.interface_name.get()}:{self.channel_name.get()}"))
            self.start_receive()
        except Exception as exc:
            self.events.put(("connect_error", str(exc)))

    def disconnect(self):
        self.stop_periodic()
        self.receive_stop.set()
        if self.bus is not None:
            try:
                self.bus.shutdown()
            except Exception:
                pass
        self.bus = None
        self.connect_button.configure(text="Connect")
        self.set_indicator("#9ca3af")
        self.status_var.set("Disconnected")

    def start_receive(self):
        self.receive_stop.clear()
        self.receiver_thread = threading.Thread(target=self.receive_worker, daemon=True)
        self.receiver_thread.start()

    def receive_worker(self):
        while not self.receive_stop.is_set() and self.bus is not None:
            try:
                message = self.bus.recv(timeout=self.receive_timeout.get())
                if message is None:
                    continue
                if message.is_error_frame:
                    self.events.put(("receive_error", message))
                else:
                    self.events.put(("receive", message))
            except Exception as exc:
                if not self.receive_stop.is_set():
                    self.events.put(("receive_exception", str(exc)))
                    break

    def transmit_once(self):
        if self.bus is None:
            messagebox.showwarning("Not Connected", "Connect to a CAN bus before transmitting.")
            return
        try:
            frame = self.create_frame()
        except ValueError as exc:
            messagebox.showwarning("Invalid Frame", str(exc))
            return
        try:
            self.bus.send(frame)
            self.tx_count += 1
            self.events.put(("transmitted", frame))
        except Exception as exc:
            self.error_count += 1
            self.events.put(("tx_error", str(exc)))

    def create_frame(self):
        can_id = parse_can_id(self.tx_id.get())
        payload = parse_hex_payload(self.tx_payload.get())
        if not self.tx_remote.get() and len(payload) > 8 and not self.tx_fd.get():
            raise ValueError("Classic CAN payload cannot exceed 8 bytes")
        if self.tx_remote.get():
            payload = b""
        frame_type = getattr(can, "CANFDMessage", can.Message) if self.tx_fd.get() else can.Message
        return frame_type(
            arbitration_id=can_id,
            is_extended_id=self.tx_extended.get(),
            is_remote_frame=self.tx_remote.get(),
            is_fd=self.tx_fd.get(),
            bitrate_switch=self.tx_brs.get(),
            error_state_indicator=False,
            data=payload,
        )

    def toggle_periodic(self):
        if self.periodic_thread and self.periodic_thread.is_alive():
            self.stop_periodic()
        else:
            if self.bus is None:
                messagebox.showwarning("Not Connected", "Connect to a CAN bus before transmitting.")
                return
            self.periodic_stop.clear()
            self.periodic_thread = threading.Thread(target=self.periodic_worker, daemon=True)
            self.periodic_thread.start()
            self.status_var.set("Periodic transmit started")

    def periodic_worker(self):
        while not self.periodic_stop.is_set():
            try:
                frame = self.create_frame()
                self.bus.send(frame)
                self.tx_count += 1
                self.events.put(("transmitted", frame))
            except Exception as exc:
                self.error_count += 1
                self.events.put(("tx_error", str(exc)))
            self.periodic_stop.wait(max(0.01, self.tx_interval.get()))
        self.events.put(("periodic_stopped",))

    def stop_periodic(self):
        self.periodic_stop.set()
        if self.periodic_thread and self.periodic_thread.is_alive():
            self.periodic_thread.join(timeout=1)
        self.status_var.set("Periodic transmit stopped")

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "connected":
                    self.connect_button.configure(text="Disconnect")
                    self.set_indicator("#22c55e")
                    self.status_var.set(f"Connected: {event[1]}")
                elif kind == "connect_error":
                    self.set_indicator("#ef4444")
                    self.status_var.set("Connection failed")
                    messagebox.showerror("CAN Connection Error", event[1])
                elif kind in ("receive", "receive_error", "transmitted"):
                    message = event[1]
                    direction = "TX" if kind == "transmitted" else ("ERR" if kind == "receive_error" else "RX")
                    if direction == "TX" and not self.show_tx.get():
                        continue
                    if direction == "RX" and not self.show_rx.get():
                        continue
                    if direction == "ERR" and not self.show_errors.get():
                        continue
                    frame_type = "CAN FD" if getattr(message, "is_fd", False) else "CAN"
                    if getattr(message, "is_remote_frame", False):
                        frame_type += " RTR"
                    if getattr(message, "is_error_frame", False):
                        frame_type = "Error"
                    can_id = f"{message.arbitration_id:08X}" if message.is_extended_id else f"{message.arbitration_id:03X}"
                    data = " ".join(f"{byte:02X}" for byte in message.data)
                    timestamp = f"{message.timestamp:.6f}"
                    time_text = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    row = (
                        time_text,
                        direction,
                        can_id,
                        frame_type,
                        str(len(message.data)),
                        data or "-",
                        timestamp,
                    )
                    self.log_rows.append(row)
                    self.monitor_tree.insert("", "end", values=row)
                    if kind == "receive":
                        self.rx_count += 1
                    elif kind == "receive_error":
                        self.error_count += 1
                    limit = max(100, self.monitor_limit.get())
                    while len(self.monitor_tree.get_children()) > limit:
                        first = self.monitor_tree.get_children()[0]
                        self.monitor_tree.delete(first)
                        if self.log_rows:
                            self.log_rows.pop(0)
                    if self.auto_scroll.get():
                        children = self.monitor_tree.get_children()
                        if children:
                            self.monitor_tree.see(children[-1])
                elif kind == "tx_error":
                    self.status_var.set(f"Transmit error: {event[1]}")
                elif kind == "receive_exception":
                    self.set_indicator("#ef4444")
                    self.status_var.set(f"Receive error: {event[1]}")
                elif kind == "periodic_stopped":
                    pass
                self.update_counters()
        except queue.Empty:
            pass
        self.after(100, self.process_events)

    def update_counters(self):
        self.tx_status.set(f"TX: {self.tx_count}")
        self.rx_status.set(f"RX: {self.rx_count}")
        self.error_status.set(f"Errors: {self.error_count}")

    def clear_monitor(self):
        for item in self.monitor_tree.get_children():
            self.monitor_tree.delete(item)
        self.log_rows.clear()
        self.tx_count = 0
        self.rx_count = 0
        self.error_count = 0
        self.update_counters()

    def export_csv(self):
        filename = filedialog.asksaveasfilename(
            title="Export CAN Log",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not filename:
            return
        try:
            with open(filename, "w", newline="", encoding="utf-8") as csv_file:
                writer = csv.writer(csv_file)
                writer.writerow(LOG_HEADER)
                writer.writerows(self.log_rows)
            messagebox.showinfo("Export Complete", f"Saved CAN log:\n{filename}")
        except Exception as exc:
            messagebox.showerror("Export Failed", str(exc))

    def on_close(self):
        self.save_configuration()
        self.stop_periodic()
        self.receive_stop.set()
        if self.bus is not None:
            try:
                self.bus.shutdown()
            except Exception:
                pass
        self.destroy()


if __name__ == "__main__":
    app = CANApplication()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()