import configparser
import queue
import re
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")


class DCPSController:
    """Thread-safe serial wrapper for a BK Precision DC power supply."""

    def __init__(
        self,
        port,
        baudrate=9600,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=1.0,
        write_termination="\r\n",
        read_termination="\r\n",
        commands=None,
    ):
        self.port = port
        self.baudrate = int(baudrate)
        self.bytesize = int(bytesize)
        self.parity = parity
        self.stopbits = float(stopbits)
        self.timeout = float(timeout)
        self.write_termination = write_termination
        self.read_termination = read_termination
        self.commands = commands or {}
        self.serial = None
        self.lock = threading.Lock()

    def connect(self):
        if serial is None:
            raise RuntimeError("PySerial is not installed. Install it with: pip install pyserial")
        with self.lock:
            if self.serial is not None:
                self.serial.close()
            self.serial = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=self.bytesize,
                parity=self.parity,
                stopbits=self.stopbits,
                timeout=self.timeout,
                write_timeout=self.timeout,
            )
            self.serial.reset_input_buffer()
            self.serial.reset_output_buffer()
        return self.query_template("Identification")

    def disconnect(self):
        with self.lock:
            if self.serial is not None:
                try:
                    self.serial.close()
                except Exception:
                    pass
                self.serial = None

    def write(self, command):
        if self.serial is None:
            raise RuntimeError("Instrument is not connected")
        command = command.strip()
        if not command:
            raise ValueError("Instrument command is empty")
        payload = (command + self.write_termination).encode("ascii")
        with self.lock:
            self.serial.write(payload)
            self.serial.flush()
        return "OK"

    def query(self, command):
        if self.serial is None:
            raise RuntimeError("Instrument is not connected")
        command = command.strip()
        if not command:
            raise ValueError("Instrument command is empty")
        with self.lock:
            self.serial.reset_input_buffer()
            payload = (command + self.write_termination).encode("ascii")
            self.serial.write(payload)
            self.serial.flush()
            if self.read_termination:
                terminator = self.read_termination.encode("ascii")
                response = self.serial.read_until(terminator)
            else:
                response = self.serial.read(64)
        return response.decode("ascii", errors="replace").strip()

    def template(self, name, value=None):
        template = self.commands.get(name)
        if not template:
            raise ValueError(f"No command configured for '{name}'")
        if "{value}" in template:
            if value is None:
                raise ValueError(f"A value is required for '{name}'")
            return template.replace("{value}", str(value))
        return template

    def execute_template(self, name, value=None):
        command = self.template(name, value)
        return self.query(command) if "?" in command else self.write(command)

    def query_template(self, name):
        return self.query(self.template(name))

    @staticmethod
    def parse_float(value):
        match = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", str(value))
        if not match:
            raise ValueError(f"Cannot parse numeric measurement: {value}")
        return float(match.group(0))

    def set_voltage(self, value):
        return self.execute_template("Set Voltage", value)

    def set_current_limit(self, value):
        return self.execute_template("Set Current Limit", value)

    def set_ovp(self, value):
        return self.execute_template("Set OVP", value)

    def set_ocp(self, value):
        return self.execute_template("Set OCP", value)

    def output_on(self):
        return self.execute_template("Output On")

    def output_off(self):
        return self.execute_template("Output Off")

    def read_measurements(self):
        voltage = self.parse_float(self.query_template("Actual Voltage"))
        current = self.parse_float(self.query_template("Actual Current"))
        power_template = self.commands.get("Actual Power")
        if power_template:
            try:
                power = self.parse_float(self.query_template("Actual Power"))
            except (KeyError, ValueError, RuntimeError):
                power = voltage * current
        else:
            power = voltage * current
        return voltage, current, power


class DCPSApplication(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("BK Precision DC Power Supply Controller")
        self.geometry("1120x720")
        self.minsize(980, 620)
        self.events = queue.Queue()
        self.controller = None
        self.monitoring = False
        self.worker_busy = False
        self.models = {}
        self.commands = {}

        self.load_configuration()
        self.build_ui()
        self.refresh_ports()
        self.after(100, self.process_events)

    def load_configuration(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        if not CONFIG_PATH.exists():
            messagebox.showerror("Configuration Error", f"Missing configuration file:\n{CONFIG_PATH}")
            return
        try:
            parser.read(CONFIG_PATH, encoding="utf-8")
        except configparser.Error as exc:
            messagebox.showerror("Configuration Error", str(exc))
            return

        def default(name, fallback):
            return parser.get("Defaults", name, fallback=fallback) if parser.has_section("Defaults") else fallback

        model_names = (
            [name.strip() for name in default("Models", "").split(",") if name.strip()]
            if parser.has_option("Defaults", "Models")
            else [section for section in parser.sections() if section != "Defaults"]
        )
        self.models = {name: name for name in model_names}
        self.port_var = tk.StringVar(value=default("COM Port", ""))
        self.baud_var = tk.IntVar(value=int(default("Baud Rate", "9600")))
        self.data_bits_var = tk.IntVar(value=int(default("Data Bits", "8")))
        self.parity_var = tk.StringVar(value=default("Parity", "N"))
        self.stop_bits_var = tk.DoubleVar(value=float(default("Stop Bits", "1")))
        self.timeout_var = tk.DoubleVar(value=float(default("Timeout", "1.0")))
        self.monitor_interval_var = tk.DoubleVar(value=float(default("Monitor Interval", "1.0")))
        self.write_termination = default("Write Termination", "\\r\\n").replace("\\r", "\r").replace("\\n", "\n")
        self.read_termination = default("Read Termination", "\\r\\n").replace("\\r", "\r").replace("\\n", "\n")
        self.voltage_var = tk.DoubleVar(value=float(default("Voltage", "12.0")))
        self.current_var = tk.DoubleVar(value=float(default("Current Limit", "1.0")))
        self.ovp_var = tk.DoubleVar(value=float(default("OVP", "13.2")))
        self.ocp_var = tk.DoubleVar(value=float(default("OCP", "1.1")))
        for model_name in model_names:
            if parser.has_section(model_name):
                self.commands[model_name] = dict(parser.items(model_name))

    def build_ui(self):
        self.configure(padx=12, pady=12)
        comm = ttk.LabelFrame(self, text="Communication Configuration", padding=10)
        comm.pack(fill="x")

        ttk.Label(comm, text="Model").grid(row=0, column=0, sticky="w")
        self.model_var = tk.StringVar(value=next(iter(self.models), ""))
        ttk.Combobox(comm, textvariable=self.model_var, state="readonly",
                     values=list(self.models), width=24).grid(
                         row=0, column=1, padx=(6, 16), pady=4
                     )
        ttk.Label(comm, text="COM Port").grid(row=0, column=2, sticky="w")
        self.port_combo = ttk.Combobox(comm, textvariable=self.port_var, width=16)
        self.port_combo.grid(row=0, column=3, padx=(6, 16), pady=4)
        ttk.Label(comm, text="Baud").grid(row=0, column=4, sticky="w")
        ttk.Spinbox(comm, from_=300, to=921600, increment=100,
                    textvariable=self.baud_var, width=10).grid(
                        row=0, column=5, padx=(6, 16), pady=4
                    )
        ttk.Label(comm, text="Data Bits").grid(row=0, column=6, sticky="w")
        ttk.Spinbox(comm, from_=5, to=8, textvariable=self.data_bits_var, width=6).grid(
            row=0, column=7, padx=(6, 16), pady=4
        )
        ttk.Label(comm, text="Parity").grid(row=1, column=0, sticky="w")
        ttk.Combobox(comm, textvariable=self.parity_var, state="readonly",
                     values=["N", "E", "O", "M", "S"], width=6).grid(
                         row=1, column=1, padx=(6, 16), pady=4
                     )
        ttk.Label(comm, text="Stop Bits").grid(row=1, column=2, sticky="w")
        ttk.Combobox(comm, textvariable=self.stop_bits_var, state="readonly",
                     values=[1, 1.5, 2], width=6).grid(
                         row=1, column=3, padx=(6, 16), pady=4
                     )
        ttk.Label(comm, text="Timeout (s)").grid(row=1, column=4, sticky="w")
        ttk.Spinbox(comm, from_=0.1, to=60, increment=0.1,
                    textvariable=self.timeout_var, width=8).grid(
                        row=1, column=5, padx=(6, 16), pady=4
                    )
        ttk.Label(comm, text="Monitor Interval (s)").grid(row=1, column=6, sticky="w")
        ttk.Spinbox(comm, from_=0.1, to=60, increment=0.1,
                    textvariable=self.monitor_interval_var, width=8).grid(
                        row=1, column=7, padx=(6, 16), pady=4
                    )
        ttk.Button(comm, text="Refresh Ports", command=self.refresh_ports).grid(
            row=2, column=0, pady=(8, 0)
        )
        self.connect_button = ttk.Button(comm, text="Connect", command=self.connect_instrument)
        self.connect_button.grid(row=2, column=1, pady=(8, 0))

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, pady=(10, 0))
        left = ttk.Frame(main)
        right = ttk.LabelFrame(main, text="Output and Monitoring", padding=10)
        main.add(left, weight=1)
        main.add(right, weight=1)

        settings = ttk.LabelFrame(left, text="Supply Settings", padding=10)
        settings.pack(fill="x")
        field_specs = (
            ("Voltage (V)", self.voltage_var, 0, 1000),
            ("Current Limit (A)", self.current_var, 0, 100),
            ("OVP (V)", self.ovp_var, 0, 1000),
            ("OCP (A)", self.ocp_var, 0, 100),
        )
        for row, (label, variable, minimum, maximum) in enumerate(field_specs):
            ttk.Label(settings, text=label).grid(row=row, column=0, sticky="w", pady=5)
            ttk.Spinbox(settings, from_=minimum, to=maximum, increment=0.1,
                        textvariable=variable, width=12).grid(row=row, column=1, padx=(8, 0), pady=5)
        apply_row = ttk.Frame(settings)
        apply_row.grid(row=len(field_specs), column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(apply_row, text="Apply All", command=self.apply_all).pack(side="left")
        ttk.Button(apply_row, text="Output ON", command=self.output_on).pack(side="left", padx=(8, 0))
        ttk.Button(apply_row, text="Output OFF", command=self.output_off).pack(side="left", padx=(8, 0))

        log_frame = ttk.LabelFrame(left, text="Command Log", padding=8)
        log_frame.pack(fill="both", expand=True, pady=(10, 0))
        self.output_text = tk.Text(log_frame, wrap="word", height=12, state="disabled")
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.output_text.yview)
        self.output_text.configure(yscrollcommand=scrollbar.set)
        self.output_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        measurements = ttk.LabelFrame(right, text="Actual Output", padding=16)
        measurements.pack(fill="x")
        for row, (label, attribute) in enumerate((
            ("Voltage", "actual_voltage_var"),
            ("Current", "actual_current_var"),
            ("Power", "actual_power_var"),
        ), start=0):
            ttk.Label(measurements, text=label, font=("TkDefaultFont", 10, "bold")).grid(
                row=row, column=0, sticky="w", pady=8
            )
            setattr(self, attribute, tk.StringVar(value="---"))
            ttk.Label(measurements, textvariable=getattr(self, attribute),
                      font=("TkDefaultFont", 18, "bold")).grid(
                          row=row, column=1, padx=20, pady=8
                      )
        self.actual_voltage_var.set("--- V")
        self.actual_current_var.set("--- A")
        self.actual_power_var.set("--- W")

        monitor_row = ttk.Frame(right)
        monitor_row.pack(fill="x", pady=(12, 0))
        self.monitor_button = ttk.Button(monitor_row, text="Start Monitoring", command=self.toggle_monitor)
        self.monitor_button.pack(side="left")
        ttk.Button(monitor_row, text="Read Now", command=self.read_now).pack(side="left", padx=(8, 0))
        status_frame = ttk.Frame(right)
        status_frame.pack(fill="x", pady=(16, 0))
        ttk.Label(status_frame, text="Status:").pack(side="left")
        self.status_var = tk.StringVar(value="Disconnected")
        ttk.Label(status_frame, textvariable=self.status_var).pack(side="left", padx=(6, 0))

    def refresh_ports(self):
        ports = [port.device for port in list_ports.comports()] if list_ports is not None else []
        self.port_combo["values"] = ports
        if ports and not self.port_var.get():
            self.port_var.set(ports[0])

    def append_output(self, text):
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text + "\n")
        self.output_text.see("end")
        self.output_text.configure(state="disabled")

    def make_controller(self):
        return DCPSController(
            port=self.port_var.get().strip(),
            baudrate=self.baud_var.get(),
            bytesize=self.data_bits_var.get(),
            parity=self.parity_var.get(),
            stopbits=self.stop_bits_var.get(),
            timeout=self.timeout_var.get(),
            write_termination=self.write_termination,
            read_termination=self.read_termination,
            commands=self.commands.get(self.model_var.get(), {}),
        )

    def connect_instrument(self):
        if self.controller is not None:
            self.monitoring = False
            self.controller.disconnect()
            self.controller = None
            self.connect_button.configure(text="Connect")
            self.monitor_button.configure(text="Start Monitoring")
            self.status_var.set("Disconnected")
            self.append_output("Disconnected")
            return
        if not self.port_var.get().strip():
            messagebox.showwarning("No COM Port", "Select or enter a COM port.")
            return
        self.status_var.set("Connecting...")
        threading.Thread(target=self.connect_worker, daemon=True).start()

    def connect_worker(self):
        try:
            controller = self.make_controller()
            identity = controller.connect()
            self.controller = controller
            self.events.put(("connected", identity))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def run_worker(self, operation, value=None):
        if self.worker_busy:
            messagebox.showinfo("Busy", "Wait for the current operation to finish.")
            return
        self.worker_busy = True
        threading.Thread(target=self.operation_worker, args=(operation, value), daemon=True).start()

    def operation_worker(self, operation, value):
        if self.controller is None:
            self.events.put(("error", "Instrument is not connected"))
            return
        try:
            if operation == "voltage":
                result = self.controller.set_voltage(value)
            elif operation == "current":
                result = self.controller.set_current_limit(value)
            elif operation == "ovp":
                result = self.controller.set_ovp(value)
            elif operation == "ocp":
                result = self.controller.set_ocp(value)
            elif operation == "on":
                result = self.controller.output_on()
            elif operation == "off":
                result = self.controller.output_off()
            else:
                raise ValueError(f"Unknown operation: {operation}")
            self.events.put(("operation_success", operation, result))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def apply_all(self):
        if self.controller is None:
            messagebox.showwarning("Not Connected", "Connect to the supply first.")
            return
        operations = (
            ("voltage", self.voltage_var.get()),
            ("current", self.current_var.get()),
            ("ovp", self.ovp_var.get()),
            ("ocp", self.ocp_var.get()),
        )
        if self.worker_busy:
            messagebox.showinfo("Busy", "Wait for the current operation to finish.")
            return
        self.worker_busy = True
        threading.Thread(target=self.apply_all_worker, args=(operations,), daemon=True).start()

    def apply_all_worker(self, operations):
        try:
            for operation, value in operations:
                if operation == "voltage":
                    result = self.controller.set_voltage(value)
                elif operation == "current":
                    result = self.controller.set_current_limit(value)
                elif operation == "ovp":
                    result = self.controller.set_ovp(value)
                else:
                    result = self.controller.set_ocp(value)
                self.events.put(("operation_success", operation, result))
            self.events.put(("worker_complete",))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def output_on(self):
        self.run_worker("on")

    def output_off(self):
        self.run_worker("off")

    def toggle_monitor(self):
        if self.controller is None:
            messagebox.showwarning("Not Connected", "Connect to the supply first.")
            return
        self.monitoring = not self.monitoring
        if self.monitoring:
            self.monitor_button.configure(text="Stop Monitoring")
            threading.Thread(target=self.monitor_worker, daemon=True).start()
        else:
            self.monitor_button.configure(text="Start Monitoring")

    def monitor_worker(self):
        while self.monitoring:
            try:
                voltage, current, power = self.controller.read_measurements()
                self.events.put(("measurements", voltage, current, power))
            except Exception as exc:
                self.events.put(("monitor_error", str(exc)))
            time.sleep(max(0.1, self.monitor_interval_var.get()))

    def read_now(self):
        if self.controller is None:
            messagebox.showwarning("Not Connected", "Connect to the supply first.")
            return
        threading.Thread(target=self.read_measurements_worker, daemon=True).start()

    def read_measurements_worker(self):
        try:
            voltage, current, power = self.controller.read_measurements()
            self.events.put(("measurements", voltage, current, power))
        except Exception as exc:
            self.events.put(("monitor_error", str(exc)))

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "connected":
                    self.connect_button.configure(text="Disconnect")
                    self.status_var.set("Connected")
                    self.append_output(f"Connected: {event[1]}")
                elif kind == "error":
                    self.status_var.set("Communication Error")
                    self.append_output(f"ERROR: {event[1]}")
                    self.worker_busy = False
                elif kind == "operation_success":
                    self.status_var.set("Operation Successful")
                    self.append_output(f"[{event[1]}] -> {event[2]}")
                    self.worker_busy = False
                elif kind == "worker_complete":
                    self.status_var.set("All Settings Applied")
                    self.worker_busy = False
                elif kind == "measurements":
                    _, voltage, current, power = event
                    self.actual_voltage_var.set(f"{voltage:.3f} V")
                    self.actual_current_var.set(f"{current:.3f} A")
                    self.actual_power_var.set(f"{power:.3f} W")
                    self.status_var.set("Monitoring")
                elif kind == "monitor_error":
                    self.status_var.set("Monitor Communication Error")
                    self.append_output(f"MONITOR ERROR: {event[1]}")
        except queue.Empty:
            pass
        self.after(100, self.process_events)


if __name__ == "__main__":
    app = DCPSApplication()
    app.mainloop()