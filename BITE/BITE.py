import argparse
import configparser
import csv
import queue
import socket
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")

LOG_HEADER = (
    "Time",
    "Direction",
    "Description",
    "Payload HEX",
    "Packet (HEX)",
)


def parse_hex_payload(text):
    text = text.strip().replace(" ", "").replace(",", "").replace("-", "")
    if not text:
        return b""
    if text.lower().startswith("0x"):
        text = text[2:]
    if len(text) % 2:
        raise ValueError("HEX must contain complete byte pairs")
    try:
        payload = bytes.fromhex(text)
    except ValueError as exc:
        raise ValueError("Payload contains invalid hexadecimal characters") from exc
    return payload


def decode_escape_text(text):
    escapes = {
        r"\x03": "\x03",
        r"\r": "\r",
        r"\n": "\n",
        r"\t": "\t",
        r"\0": "\0",
    }
    result = text
    for escaped, value in escapes.items():
        result = result.replace(escaped, value)
    return result


def format_packet(payload, prefix=b"SSPDP1", terminator=b"\x03"):
    if not isinstance(payload, bytes):
        payload = bytes(payload)
    return prefix + payload + terminator


class BITEController:
    def __init__(self):
        self.socket = None
        self.socket_lock = threading.Lock()
        self.timeout = 5.0

    def connect(self, ip_address, port, timeout):
        self.disconnect()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((ip_address, port))
        sock.settimeout(timeout)
        with self.socket_lock:
            self.socket = sock
            self.timeout = timeout
        return sock

    def disconnect(self):
        with self.socket_lock:
            sock = self.socket
            self.socket = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def send(self, packet):
        with self.socket_lock:
            sock = self.socket
        if sock is None:
            raise RuntimeError("TCP is not connected")
        with self.socket_lock:
            sock.sendall(packet)
        return len(packet)

    def receive(self, size=4096):
        with self.socket_lock:
            sock = self.socket
        if sock is None:
            raise RuntimeError("TCP is not connected")
        return sock.recv(size)


class BITEApplication(tk.Tk):
    def __init__(self, ip_address=None, port=None, timeout=None, interval=None):
        super().__init__()
        self.title("BITE TCP Data Monitor")
        self.geometry("1120x760")
        self.minsize(950, 620)

        self.events = queue.Queue()
        self.controller = BITEController()
        self.receiver_thread = None
        self.periodic_thread = None
        self.receive_stop = threading.Event()
        self.periodic_stop = threading.Event()
        self.worker_busy = False
        self.tx_count = 0
        self.rx_count = 0
        self.error_count = 0
        self.log_rows = []
        self.command_entries = []

        self.load_configuration()
        if ip_address:
            self.ip_address.set(ip_address)
        if port is not None:
            self.port.set(port)
        if timeout is not None:
            self.timeout.set(timeout)
        if interval is not None:
            self.interval.set(interval)

        self.build_ui()
        self.after(100, self.process_events)

    def load_configuration(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        if CONFIG_PATH.exists():
            try:
                parser.read(CONFIG_PATH, encoding="utf-8")
            except configparser.Error as exc:
                messagebox.showerror("Configuration Error", str(exc))

        def get(section, option, fallback):
            return parser.get(section, option, fallback=fallback) if parser.has_section(section) else fallback

        self.ip_address = tk.StringVar(value=get("Connection", "IP Address", "127.0.0.1"))
        self.port = tk.IntVar(value=int(get("Connection", "Port", "5000")))
        self.timeout = tk.DoubleVar(value=float(get("Connection", "Timeout", "5.0")))

        prefix_text = get("Packet", "Prefix", "SSPDP1")
        terminator_text = get("Packet", "Terminator", r"\x03")
        self.packet_prefix = decode_escape_text(prefix_text).encode("latin-1")
        self.packet_terminator = decode_escape_text(terminator_text).encode("latin-1")

        self.manual_payload = tk.StringVar(value=get("Transmit", "Payload HEX", "AA"))
        self.command_description = tk.StringVar(value=get("Transmit", "Description", ""))
        self.interval = tk.DoubleVar(value=float(get("Transmit", "Interval Seconds", "1.0")))
        self.auto_scroll = tk.BooleanVar(value=get("Monitor", "Auto Scroll", "True").lower() in ("1", "true", "yes", "on"))
        self.maximum_rows = tk.IntVar(value=int(get("Monitor", "Maximum Rows", "1000")))

        self.command_entries = []
        if parser.has_section("Commands"):
            for payload, description in parser.items("Commands"):
                self.command_entries.append((payload.strip(), description.strip()))

    def save_configuration(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser["Connection"] = {
            "IP Address": self.ip_address.get().strip(),
            "Port": str(self.port.get()),
            "Timeout": str(self.timeout.get()),
        }
        parser["Packet"] = {
            "Prefix": "SSPDP1",
            "Terminator": r"\x03",
        }
        parser["Transmit"] = {
            "Payload HEX": self.manual_payload.get().strip(),
            "Description": self.command_description.get().strip(),
            "Interval Seconds": str(self.interval.get()),
        }
        parser["Monitor"] = {
            "Maximum Rows": str(self.maximum_rows.get()),
            "Auto Scroll": str(self.auto_scroll.get()),
        }
        parser["Commands"] = {
            payload: description
            for payload, description in self.command_entries
        }
        try:
            with CONFIG_PATH.open("w", encoding="utf-8") as config_file:
                parser.write(config_file)
            self.status_var.set("Configuration saved")
            self.append_output(f"Configuration saved: {CONFIG_PATH}")
        except OSError as exc:
            messagebox.showerror("Save Failed", str(exc))

    def build_ui(self):
        self.configure(padx=10, pady=10)

        connection = ttk.LabelFrame(self, text="TCP Connection", padding=8)
        connection.pack(fill="x")

        ttk.Label(connection, text="IP Address").grid(row=0, column=0, padx=(0, 6), pady=4, sticky="w")
        ip_entry = ttk.Entry(connection, textvariable=self.ip_address, width=18)
        ip_entry.grid(row=0, column=1, padx=(0, 12), pady=4)
        ip_entry.bind("<FocusOut>", lambda _event: self.schedule_status_check())

        ttk.Label(connection, text="Port").grid(row=0, column=2, padx=(0, 6), pady=4, sticky="w")
        port_entry = ttk.Spinbox(connection, from_=1, to=65535, textvariable=self.port, width=9)
        port_entry.grid(row=0, column=3, padx=(0, 12), pady=4)
        port_entry.bind("<FocusOut>", lambda _event: self.schedule_status_check())

        ttk.Label(connection, text="Timeout (s)").grid(row=0, column=4, padx=(0, 6), pady=4, sticky="w")
        ttk.Spinbox(connection, from_=0.1, to=120.0, increment=0.1, textvariable=self.timeout, width=9).grid(
            row=0, column=5, padx=(0, 12), pady=4
        )

        self.connect_button = ttk.Button(connection, text="Connect", command=self.toggle_connection)
        self.connect_button.grid(row=0, column=6, padx=(0, 6), pady=4)
        ttk.Button(connection, text="Check Status", command=self.check_status).grid(row=0, column=7, padx=(0, 6), pady=4)
        ttk.Button(connection, text="Save Configuration", command=self.save_configuration).grid(row=0, column=8, pady=4)

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, pady=(8, 0))

        transmit = ttk.LabelFrame(main, text="Transmit", padding=8)
        monitor = ttk.LabelFrame(main, text="Packet Monitor", padding=8)
        main.add(transmit, weight=1)
        main.add(monitor, weight=3)

        ttk.Label(transmit, text="Configured Commands").pack(anchor="w")
        command_columns = ("payload", "description")
        self.command_tree = ttk.Treeview(transmit, columns=command_columns, show="headings", selectmode="browse", height=8)
        self.command_tree.heading("payload", text="Payload HEX")
        self.command_tree.heading("description", text="Description")
        self.command_tree.column("payload", width=105)
        self.command_tree.column("description", width=220)
        self.command_tree.pack(fill="x", pady=(4, 8))
        self.command_tree.bind("<<TreeviewSelect>>", self.select_command)
        for payload, description in self.command_entries:
            self.command_tree.insert("", "end", values=(payload, description))

        manual = ttk.Frame(transmit)
        manual.pack(fill="x")
        ttk.Label(manual, text="Payload HEX").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(manual, textvariable=self.manual_payload, width=18).grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(manual, text="Description").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(manual, textvariable=self.command_description, width=18).grid(row=1, column=1, sticky="ew", pady=4)
        manual.columnconfigure(1, weight=1)

        packet_preview = ttk.Label(transmit, textvariable=tk.StringVar(value=""), foreground="#4b5563")
        packet_preview.pack(anchor="w", pady=(4, 8))
        self.packet_preview = packet_preview
        self.manual_payload.trace_add("write", lambda *_args: self.update_packet_preview())

        button_row = ttk.Frame(transmit)
        button_row.pack(fill="x")
        ttk.Button(button_row, text="Send Once", command=self.send_once).pack(side="left")
        self.periodic_button = ttk.Button(button_row, text="Start Periodic", command=self.toggle_periodic)
        self.periodic_button.pack(side="left", padx=(6, 0))

        interval_row = ttk.Frame(transmit)
        interval_row.pack(fill="x", pady=(8, 0))
        ttk.Label(interval_row, text="Interval (s)").pack(side="left")
        ttk.Spinbox(interval_row, from_=0.01, to=3600.0, increment=0.1, textvariable=self.interval, width=10).pack(
            side="left", padx=(6, 0)
        )
        self.update_packet_preview()

        control_row = ttk.Frame(monitor)
        control_row.pack(fill="x")
        ttk.Checkbutton(control_row, text="Auto scroll", variable=self.auto_scroll).pack(side="left")
        ttk.Label(control_row, text="Max rows").pack(side="left", padx=(12, 4))
        ttk.Spinbox(control_row, from_=100, to=100000, increment=100, textvariable=self.maximum_rows, width=8).pack(side="left")
        ttk.Button(control_row, text="Clear", command=self.clear_monitor).pack(side="right")
        ttk.Button(control_row, text="Export CSV", command=self.export_csv).pack(side="right", padx=(0, 6))

        columns = ("time", "direction", "description", "payload", "packet")
        self.monitor_tree = ttk.Treeview(monitor, columns=columns, show="headings", selectmode="browse")
        headings = ("Time", "Direction", "Description", "Payload HEX", "Packet HEX")
        widths = (110, 85, 210, 130, 300)
        for column, heading, width in zip(columns, headings, widths):
            self.monitor_tree.heading(column, text=heading)
            self.monitor_tree.column(column, width=width, minwidth=width)
        self.monitor_tree.pack(fill="both", expand=True, pady=(8, 0))

        status_row = ttk.Frame(self)
        status_row.pack(fill="x", pady=(8, 0))
        self.connection_indicator = tk.Canvas(status_row, width=16, height=16, highlightthickness=0)
        self.connection_indicator.pack(side="left")
        self.connection_indicator.create_oval(2, 2, 14, 14, fill="#9ca3af", outline="")
        self.status_var = tk.StringVar(value="Disconnected")
        ttk.Label(status_row, textvariable=self.status_var).pack(side="left", padx=(6, 12))
        self.tx_status = tk.StringVar(value="TX: 0")
        self.rx_status = tk.StringVar(value="RX: 0")
        self.error_status = tk.StringVar(value="Errors: 0")
        ttk.Label(status_row, textvariable=self.tx_status).pack(side="left", padx=(0, 12))
        ttk.Label(status_row, textvariable=self.rx_status).pack(side="left", padx=(0, 12))
        ttk.Label(status_row, textvariable=self.error_status).pack(side="left")

    def set_indicator(self, color):
        self.connection_indicator.delete("all")
        self.connection_indicator.create_oval(2, 2, 14, 14, fill=color, outline="")

    def append_output(self, text):
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] {text}")

    def update_packet_preview(self, *_args):
        try:
            payload = parse_hex_payload(self.manual_payload.get())
            packet = format_packet(payload, self.packet_prefix, self.packet_terminator)
            preview = packet.hex(" ").upper()
            description = f"Packet: {preview}"
        except ValueError as exc:
            description = f"Invalid payload: {exc}"
        self.packet_preview.configure(text=description)

    def schedule_status_check(self):
        self.after(250, self.check_status)

    def validate_connection_settings(self):
        ip_address = self.ip_address.get().strip()
        if not ip_address:
            raise ValueError("IP address is required")
        port = int(self.port.get())
        timeout = float(self.timeout.get())
        if port < 1 or port > 65535:
            raise ValueError("Port must be between 1 and 65535")
        if timeout <= 0:
            raise ValueError("Timeout must be greater than zero")
        return ip_address, port, timeout

    def check_status(self):
        if self.worker_busy:
            return
        try:
            ip_address, port, timeout = self.validate_connection_settings()
        except (ValueError, tk.TclError) as exc:
            self.set_indicator("#ef4444")
            self.status_var.set("Invalid TCP configuration")
            messagebox.showwarning("Invalid Configuration", str(exc))
            return
        self.status_var.set("Checking communication...")
        self.set_indicator("#f59e0b")
        self.worker_busy = True
        threading.Thread(
            target=self.connect_worker,
            args=(ip_address, port, timeout),
            kwargs={"check_only": True},
            daemon=True,
        ).start()

    def toggle_connection(self):
        if self.controller.socket is not None:
            self.disconnect()
            return
        self.check_status()

    def connect_worker(self, ip_address, port, timeout, check_only=False):
        try:
            sock = self.controller.connect(ip_address, port, timeout)
            self.events.put(("connected", ip_address, port))
            if not check_only:
                self.start_receive()
        except Exception as exc:
            self.events.put(("connect_error", str(exc)))

    def disconnect(self):
        self.stop_periodic()
        self.receive_stop.set()
        self.controller.disconnect()
        self.connect_button.configure(text="Connect")
        self.set_indicator("#9ca3af")
        self.status_var.set("Disconnected")

    def start_receive(self):
        self.receive_stop.clear()
        if self.receiver_thread and self.receiver_thread.is_alive():
            return
        self.receiver_thread = threading.Thread(target=self.receive_worker, daemon=True)
        self.receiver_thread.start()

    def receive_worker(self):
        receive_buffer = bytearray()
        terminator = self.packet_terminator
        while not self.receive_stop.is_set():
            try:
                data = self.controller.receive(4096)
                if not data:
                    if not self.receive_stop.is_set():
                        self.events.put(("connection_lost", "Remote closed the TCP connection"))
                    break
                receive_buffer.extend(data)
                self.events.put(("received", bytes(data), "TCP Receive"))
                while terminator and terminator in receive_buffer:
                    terminator_index = receive_buffer.index(terminator)
                    packet = bytes(receive_buffer[: terminator_index + len(terminator)])
                    receive_buffer = receive_buffer[terminator_index + len(terminator):]
                    self.events.put(("received", packet, "Complete Packet"))
                if len(receive_buffer) > 65536:
                    receive_buffer.clear()
            except socket.timeout:
                continue
            except Exception as exc:
                if not self.receive_stop.is_set():
                    self.events.put(("connection_lost", str(exc)))
                break

    def select_command(self, _event=None):
        selection = self.command_tree.selection()
        if not selection:
            return
        values = self.command_tree.item(selection[0], "values")
        if values:
            self.manual_payload.set(values[0])
            self.command_description.set(values[1])

    def send_once(self):
        if self.controller.socket is None:
            messagebox.showwarning("Not Connected", "Connect to the TCP device before transmitting.")
            return
        try:
            payload = parse_hex_payload(self.manual_payload.get())
        except ValueError as exc:
            messagebox.showwarning("Invalid Payload", str(exc))
            return
        packet = format_packet(payload, self.packet_prefix, self.packet_terminator)
        description = self.command_description.get().strip() or "Manual Command"
        try:
            sent = self.controller.send(packet)
            self.tx_count += 1
            self.events.put(("transmitted", payload, packet, description, sent))
        except Exception as exc:
            self.error_count += 1
            self.events.put(("tx_error", str(exc)))

    def toggle_periodic(self):
        if self.periodic_thread and self.periodic_thread.is_alive():
            self.stop_periodic()
            return
        if self.controller.socket is None:
            messagebox.showwarning("Not Connected", "Connect to the TCP device before transmitting.")
            return
        self.periodic_stop.clear()
        self.periodic_thread = threading.Thread(target=self.periodic_worker, daemon=True)
        self.periodic_thread.start()
        self.periodic_button.configure(text="Stop Periodic")
        self.status_var.set("Periodic transmit started")

    def periodic_worker(self):
        while not self.periodic_stop.is_set():
            if self.controller.socket is None:
                self.events.put(("periodic_error", "TCP connection was lost"))
                break
            try:
                payload = parse_hex_payload(self.manual_payload.get())
                packet = format_packet(payload, self.packet_prefix, self.packet_terminator)
                description = self.command_description.get().strip() or "Periodic Command"
                sent = self.controller.send(packet)
                self.tx_count += 1
                self.events.put(("transmitted", payload, packet, description, sent))
            except Exception as exc:
                self.error_count += 1
                self.events.put(("tx_error", str(exc)))
            self.periodic_stop.wait(max(0.01, self.interval.get()))
        self.events.put(("periodic_stopped",))

    def stop_periodic(self):
        self.periodic_stop.set()
        if self.periodic_thread and self.periodic_thread.is_alive():
            self.periodic_thread.join(timeout=1)
        self.periodic_button.configure(text="Start Periodic")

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
            title="Export BITE Log",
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
            messagebox.showinfo("Export Complete", f"Saved BITE log:\n{filename}")
        except OSError as exc:
            messagebox.showerror("Export Failed", str(exc))

    def update_counters(self):
        self.tx_status.set(f"TX: {self.tx_count}")
        self.rx_status.set(f"RX: {self.rx_count}")
        self.error_status.set(f"Errors: {self.error_count}")

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "connected":
                    _, ip_address, port = event
                    self.connect_button.configure(text="Disconnect")
                    self.set_indicator("#22c55e")
                    self.status_var.set(f"Connected: {ip_address}:{port}")
                    self.worker_busy = False
                    self.append_output(f"TCP communication established: {ip_address}:{port}")
                    self.start_receive()
                elif kind == "connect_error":
                    self.connect_button.configure(text="Connect")
                    self.set_indicator("#ef4444")
                    self.status_var.set("Communication Error")
                    self.error_count += 1
                    self.update_counters()
                    self.worker_busy = False
                    messagebox.showerror("TCP Connection Error", event[1])
                elif kind == "transmitted":
                    _, payload, packet, description, sent = event
                    time_text = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    payload_hex = payload.hex(" ").upper() or "-"
                    packet_hex = packet.hex(" ").upper()
                    row = (time_text, "TX", description, payload_hex, packet_hex)
                    self.add_monitor_row(row)
                    self.status_var.set(f"Transmitted {sent} bytes")
                    self.update_counters()
                elif kind == "received":
                    _, packet, description = event
                    time_text = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    packet_hex = packet.hex(" ").upper()
                    payload_hex = "-"
                    if packet.startswith(self.packet_prefix) and packet.endswith(self.packet_terminator):
                        payload = packet[len(self.packet_prefix):-len(self.packet_terminator)]
                        payload_hex = payload.hex(" ").upper() or "-"
                    row = (time_text, "RX", description, payload_hex, packet_hex)
                    self.add_monitor_row(row)
                    self.rx_count += 1
                    self.set_indicator("#22c55e")
                    self.status_var.set("Receiving TCP data")
                    self.update_counters()
                elif kind == "tx_error":
                    self.error_count += 1
                    self.status_var.set(f"Transmit error: {event[1]}")
                    self.update_counters()
                elif kind == "connection_lost":
                    self.stop_periodic()
                    self.receive_stop.set()
                    self.controller.disconnect()
                    self.connect_button.configure(text="Connect")
                    self.set_indicator("#ef4444")
                    self.status_var.set("Connection Lost")
                    self.error_count += 1
                    self.update_counters()
                elif kind == "periodic_stopped":
                    self.periodic_button.configure(text="Start Periodic")
                    if self.status_var.get() == "Periodic transmit started":
                        self.status_var.set("Periodic transmit stopped")
                elif kind == "periodic_error":
                    self.stop_periodic()
                    self.status_var.set(event[1])
        except queue.Empty:
            pass
        self.after(100, self.process_events)

    def add_monitor_row(self, row):
        self.log_rows.append(row)
        self.monitor_tree.insert("", "end", values=row)
        limit = max(100, self.maximum_rows.get())
        while len(self.monitor_tree.get_children()) > limit:
            first = self.monitor_tree.get_children()[0]
            self.monitor_tree.delete(first)
            if self.log_rows:
                self.log_rows.pop(0)
        if self.auto_scroll.get():
            children = self.monitor_tree.get_children()
            if children:
                self.monitor_tree.see(children[-1])

    def on_close(self):
        self.save_configuration()
        self.stop_periodic()
        self.receive_stop.set()
        self.controller.disconnect()
        self.destroy()


def parse_arguments():
    parser = argparse.ArgumentParser(description="BITE TCP data monitoring panel")
    parser.add_argument("--ip", dest="ip_address", help="TCP server IP address")
    parser.add_argument("--port", type=int, help="TCP server port")
    parser.add_argument("--timeout", type=float, help="TCP timeout in seconds")
    parser.add_argument("--interval", type=float, help="Periodic transmit interval in seconds")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_arguments()
    app = BITEApplication(
        ip_address=arguments.ip_address,
        port=arguments.port,
        timeout=arguments.timeout,
        interval=arguments.interval,
    )
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()