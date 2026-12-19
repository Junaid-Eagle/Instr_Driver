import configparser
import logging
import queue
import re
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

try:
    import pyvisa
except ImportError:
    pyvisa = None


if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")


class DCPSController:
    """Thread-safe VISA wrapper for a BK Precision DC power supply."""

    def __init__(
        self,
        resource_name,
        baudrate=9600,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=1.0,
        write_termination="\r\n",
        read_termination="\r\n",
        commands=None,
    ):
        self.resource_name = resource_name
        self.baudrate = int(baudrate)
        self.bytesize = int(bytesize)
        self.parity = parity
        self.stopbits = float(stopbits)
        self.timeout = float(timeout)
        self.write_termination = write_termination
        self.read_termination = read_termination
        self.commands = commands or {}
        self.resource_manager = None
        self.resource = None
        self.lock = threading.Lock()

    def connect(self):
        if pyvisa is None:
            raise RuntimeError("PyVISA is not installed. Install it with: pip install pyvisa pyvisa-py")
        with self.lock:
            if self.resource is not None:
                self.resource.close()
            if self.resource_manager is None:
                self.resource_manager = pyvisa.ResourceManager()
            self.resource = self.resource_manager.open_resource(self.resource_name)
            self.resource.timeout = max(1, int(self.timeout * 1000))
            self.resource.write_termination = self.write_termination
            self.resource.read_termination = self.read_termination

            if str(self.resource_name).upper().startswith("ASRL"):
                self.resource.baud_rate = self.baudrate
                self.resource.data_bits = self.bytesize
                if hasattr(self.resource, "parity"):
                    from pyvisa.constants import Parity
                    parity_map = {
                        "N": Parity.none,
                        "E": Parity.even,
                        "O": Parity.odd,
                        "M": Parity.mark,
                        "S": Parity.space,
                    }
                    self.resource.parity = parity_map.get(self.parity.upper(), Parity.none)
                if hasattr(self.resource, "stop_bits"):
                    from pyvisa.constants import StopBits
                    stop_map = {
                        1.0: StopBits.one,
                        1.5: StopBits.one_and_a_half,
                        2.0: StopBits.two,
                    }
                    self.resource.stop_bits = stop_map.get(self.stopbits, StopBits.one)
        return self.query_template("Identification")

    def disconnect(self):
        with self.lock:
            if self.resource is not None:
                try:
                    self.resource.close()
                except Exception:
                    pass
                self.resource = None

    def write(self, command):
        if self.resource is None:
            raise RuntimeError("Instrument is not connected")
        command = command.strip()
        if not command:
            raise ValueError("Instrument command is empty")
        with self.lock:
            self.resource.write(command)
        return "OK"

    def query(self, command):
        if self.resource is None:
            raise RuntimeError("Instrument is not connected")
        command = command.strip()
        if not command:
            raise ValueError("Instrument command is empty")
        with self.lock:
            response = self.resource.query(command)
        return response.strip()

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

    def reset_instrument(self):
        clear_result = self.execute_template("Clear Error")
        reset_result = self.execute_template("Reset Instrument")
        return f"{clear_result}; {reset_result}"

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

        self.error_log_path = CONFIG_PATH.with_name("DCPS_Error.log")
        self.setup_error_logging()
        self.load_configuration()
        self.build_ui()
        self.refresh_resources()
        self.after(100, self.process_events)

    def setup_error_logging(self):
        self.error_logger = logging.getLogger("DCPSError")
        self.error_logger.setLevel(logging.ERROR)
        self.error_logger.propagate = False
        if not any(
            isinstance(handler, logging.FileHandler)
            and getattr(handler, "baseFilename", "") == str(self.error_log_path)
            for handler in self.error_logger.handlers
        ):
            handler = logging.FileHandler(self.error_log_path, encoding="utf-8")
            handler.setFormatter(
                logging.Formatter(
                    "[%(asctime)s] %(levelname)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
            self.error_logger.addHandler(handler)

    def log_error(self, message):
        self.error_logger.error(str(message).strip())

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
        self.resource_var = tk.StringVar(value=default("VISA Resource", ""))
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
        ttk.Label(comm, text="VISA Resource").grid(row=0, column=2, sticky="w")
        self.resource_combo = ttk.Combobox(comm, textvariable=self.resource_var, width=32)
        self.resource_combo.grid(row=0, column=3, padx=(6, 16), pady=4)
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
        ttk.Button(comm, text="Refresh Resources", command=self.refresh_resources).grid(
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
            ("Voltage (V)", self.voltage_var, 0, 1000, "voltage", "Set Voltage"),
            ("Current Limit (A)", self.current_var, 0, 100, "current", "Set Current"),
            ("OVP (V)", self.ovp_var, 0, 1000, "ovp", "Set OVP"),
            ("OCP (A)", self.ocp_var, 0, 100, "ocp", "Set OCP"),
        )
        for row, (label, variable, minimum, maximum, operation, button_text) in enumerate(field_specs):
            ttk.Label(settings, text=label).grid(row=row, column=0, sticky="w", pady=5)
            ttk.Spinbox(settings, from_=minimum, to=maximum, increment=0.1,
                        textvariable=variable, width=12).grid(row=row, column=1, padx=(8, 0), pady=5)
            ttk.Button(
                settings,
                text=button_text,
                command=lambda op=operation, var=variable: self.apply_setting(op, var.get()),
            ).grid(row=row, column=2, padx=(8, 0), pady=5)
        apply_row = ttk.Frame(settings)
        apply_row.grid(row=len(field_specs), column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Button(apply_row, text="Apply All", command=self.apply_all).pack(side="left")
        ttk.Button(apply_row, text="Output ON", command=self.output_on).pack(side="left", padx=(8, 0))
        ttk.Button(apply_row, text="Output OFF", command=self.output_off).pack(side="left", padx=(8, 0))
        ttk.Button(apply_row, text="Reset Instrument", command=self.reset_instrument_action).pack(side="left", padx=(8, 0))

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

    def refresh_resources(self):
        resources = []
        if pyvisa is not None:
            try:
                resources = list(pyvisa.ResourceManager().list_resources())
            except Exception as exc:
                self.status_var.set(f"VISA scan failed: {exc}")
        self.resource_combo["values"] = resources
        if resources:
            self.resource_combo.set(resources[0])

    def append_output(self, text):
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text + "\n")
        self.output_text.see("end")
        self.output_text.configure(state="disabled")

    def make_controller(self):
        return DCPSController(
            resource_name=self.resource_var.get().strip(),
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
        if not self.resource_var.get().strip():
            messagebox.showwarning("No Resource", "Select or enter a VISA resource.")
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
            self.events.put(("error", f"Connection failed: {exc}"))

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
                try:
                    result = self.controller.set_voltage(value)
                except Exception as exc:
                    raise RuntimeError(f"Failed to apply voltage {value} V: {exc}") from exc
            elif operation == "current":
                try:
                    result = self.controller.set_current_limit(value)
                except Exception as exc:
                    raise RuntimeError(f"Failed to apply current limit {value} A: {exc}") from exc
            elif operation == "ovp":
                try:
                    result = self.controller.set_ovp(value)
                except Exception as exc:
                    raise RuntimeError(f"Failed to apply OVP {value} V: {exc}") from exc
            elif operation == "ocp":
                try:
                    result = self.controller.set_ocp(value)
                except Exception as exc:
                    raise RuntimeError(f"Failed to apply OCP {value} A: {exc}") from exc
            elif operation == "on":
                result = self.controller.output_on()
            elif operation == "off":
                result = self.controller.output_off()
            elif operation == "reset":
                result = self.controller.reset_instrument()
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

    def apply_setting(self, operation, value):
        if self.controller is None:
            messagebox.showwarning("Not Connected", "Connect to the supply first.")
            return
        self.run_worker(operation, value)

    def apply_all_worker(self, operations):
        try:
            for operation, value in operations:
                try:
                    if operation == "voltage":
                        result = self.controller.set_voltage(value)
                    elif operation == "current":
                        result = self.controller.set_current_limit(value)
                    elif operation == "ovp":
                        result = self.controller.set_ovp(value)
                    else:
                        result = self.controller.set_ocp(value)
                except Exception as exc:
                    labels = {
                        "voltage": f"voltage {value} V",
                        "current": f"current limit {value} A",
                        "ovp": f"OVP {value} V",
                        "ocp": f"OCP {value} A",
                    }
                    raise RuntimeError(
                        f"Failed to apply {labels[operation]}: {exc}"
                    ) from exc
                self.events.put(("operation_success", operation, result))
            self.events.put(("worker_complete",))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def output_on(self):
        self.run_worker("on")

    def output_off(self):
        self.run_worker("off")

    def reset_instrument_action(self):
        if self.controller is None:
            messagebox.showwarning("Not Connected", "Connect to the supply first.")
            return
        self.run_worker("reset")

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
                    message = event[1]
                    self.log_error(message)
                    self.status_var.set("Communication Error")
                    self.append_output(f"ERROR: {message}")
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
                    message = event[1]
                    self.log_error(f"Monitor communication error: {message}")
                    self.status_var.set("Monitor Communication Error")
                    self.append_output(f"MONITOR ERROR: {message}")
        except queue.Empty:
            pass
        self.after(100, self.process_events)


if __name__ == "__main__":
    app = DCPSApplication()
    app.mainloop()