import configparser
import csv
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import pyvisa
except ImportError:
    pyvisa = None


# The frozen/installer build uses Configuration.txt beside the executable.
# Source runs use Configuration.txt beside this Python file.
if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")


class FGENController:
    """Small VISA wrapper that isolates SCPI communication from the Tkinter UI."""

    def __init__(self, resource_name):
        self.resource_name = resource_name
        self.resource_manager = None
        self.resource = None

    def connect(self):
        if pyvisa is None:
            raise RuntimeError(
                "PyVISA is not installed. Install it with: "
                "pip install pyvisa pyvisa-py"
            )
        if self.resource_manager is None:
            self.resource_manager = pyvisa.ResourceManager()
        self.resource = self.resource_manager.open_resource(self.resource_name)
        self.resource.timeout = 5000
        self.resource.write_termination = "\n"
        self.resource.read_termination = "\n"
        return self.resource.query("*IDN?")

    def disconnect(self):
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
            raise ValueError("SCPI command is empty")
        self.resource.write(command)
        return "OK"

    def query(self, command):
        if self.resource is None:
            raise RuntimeError("Instrument is not connected")
        command = command.strip()
        if not command:
            raise ValueError("SCPI command is empty")
        return self.resource.query(command).strip()

    def execute(self, command):
        # Commands containing ? are queries; all other commands are writes.
        if "?" in command:
            return self.query(command)
        return self.write(command)


class FGENApplication(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Function Generator Controller")
        self.geometry("1180x760")
        self.minsize(1000, 640)

        self.events = queue.Queue()
        self.controller = None
        self.worker_busy = False
        self.models = {}
        self.measurements = {}
        self.command_templates = {}

        self.load_configuration()
        self.build_ui()
        self.refresh_resources()
        self.after(100, self.process_events)

    def load_configuration(self):
        """Load models, default values, configuration templates and measurements."""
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

        # Models can be expanded in Configuration.txt without changing Python code.
        if parser.has_section("Models") and parser.has_option("Models", "Available"):
            model_names = [
                value.strip()
                for value in parser.get("Models", "Available").split(",")
                if value.strip()
            ]
        else:
            model_names = [
                section for section in parser.sections()
                if section not in ("Models", "Defaults")
            ]
        self.models = {name: name for name in model_names}

        def get_default(option, fallback):
            if parser.has_section("Defaults"):
                return parser.get("Defaults", option, fallback=fallback)
            return fallback

        self.resource_var = tk.StringVar(value=get_default("VISA Resource", ""))
        self.shape_var = tk.StringVar(value=get_default("Shape", "Sine"))
        self.frequency_var = tk.DoubleVar(value=float(get_default("Frequency", "1000")))
        self.amplitude_var = tk.DoubleVar(value=float(get_default("Amplitude", "1.0")))
        self.offset_var = tk.DoubleVar(value=float(get_default("DC Offset", "0.0")))
        self.sweep_start_var = tk.DoubleVar(value=float(get_default("Sweep Start", "100")))
        self.sweep_stop_var = tk.DoubleVar(value=float(get_default("Sweep Stop", "10000")))
        self.sweep_time_var = tk.DoubleVar(value=float(get_default("Sweep Time", "1.0")))
        self.sweep_spacing_var = tk.StringVar(value=get_default("Sweep Spacing", "LIN"))
        self.sweep_offset_var = tk.DoubleVar(value=float(get_default("DC Offset", "0.0")))

        self.command_templates = {}
        self.measurements = {}
        for model_name in model_names:
            template_section = f"{model_name} Configuration"
            if parser.has_section(template_section):
                self.command_templates[model_name] = dict(parser.items(template_section))
            measurement_section = model_name
            if parser.has_section(measurement_section):
                self.measurements[model_name] = dict(parser.items(measurement_section))

    def build_ui(self):
        self.configure(padx=12, pady=12)

        top = ttk.LabelFrame(self, text="Instrument Selection", padding=10)
        top.pack(fill="x")

        ttk.Label(top, text="Function Generator").grid(row=0, column=0, padx=(0, 8), sticky="w")
        self.model_var = tk.StringVar(value=next(iter(self.models), ""))
        model_combo = ttk.Combobox(
            top, textvariable=self.model_var, values=list(self.models),
            state="readonly", width=24
        )
        model_combo.grid(row=0, column=1, padx=(0, 20))
        model_combo.bind("<<ComboboxSelected>>", lambda _event: self.load_measurements())

        ttk.Label(top, text="VISA Resource").grid(row=0, column=2, padx=(0, 8), sticky="w")
        self.resource_combo = ttk.Combobox(top, textvariable=self.resource_var, width=38)
        self.resource_combo.grid(row=0, column=3, padx=(0, 8))
        ttk.Button(top, text="Refresh", command=self.refresh_resources).grid(row=0, column=4, padx=(0, 8))
        self.connect_button = ttk.Button(top, text="Connect", command=self.connect_instrument)
        self.connect_button.grid(row=0, column=5)

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, pady=(10, 0))

        left = ttk.Frame(main)
        right = ttk.LabelFrame(main, text="Measurements and Output", padding=8)
        main.add(left, weight=3)
        main.add(right, weight=2)

        standard = ttk.LabelFrame(left, text="Standard Waveforms", padding=8)
        standard.pack(fill="x")
        ttk.Label(standard, text="Shape").grid(row=0, column=0, sticky="w")
        shapes = ttk.Combobox(
            standard, textvariable=self.shape_var, state="readonly", width=14,
            values=["Sine", "Square", "Ramp", "Triangle", "Pulse", "Noise"]
        )
        shapes.grid(row=0, column=1, padx=(6, 16), pady=4)
        ttk.Label(standard, text="Frequency (Hz)").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(standard, from_=1e-3, to=1e8, increment=100,
                    textvariable=self.frequency_var, width=12).grid(row=0, column=3, padx=(6, 16))
        ttk.Label(standard, text="Amplitude (Vpp)").grid(row=0, column=4, sticky="w")
        ttk.Spinbox(standard, from_=0.001, to=20, increment=0.1,
                    textvariable=self.amplitude_var, width=10).grid(row=0, column=5, padx=(6, 16))
        ttk.Label(standard, text="DC Offset (V)").grid(row=0, column=6, sticky="w")
        ttk.Spinbox(standard, from_=-10, to=10, increment=0.1,
                    textvariable=self.offset_var, width=10).grid(row=0, column=7, padx=(6, 0))
        ttk.Button(standard, text="Apply Standard", command=self.apply_standard).grid(
            row=1, column=0, columnspan=3, pady=(8, 0), sticky="w"
        )
        ttk.Button(standard, text="Output ON", command=lambda: self.quick_command("Output On")).grid(
            row=1, column=3, pady=(8, 0)
        )
        ttk.Button(standard, text="Output OFF", command=lambda: self.quick_command("Output Off")).grid(
            row=1, column=4, pady=(8, 0)
        )

        sweep = ttk.LabelFrame(left, text="Frequency Sweep", padding=8)
        sweep.pack(fill="x", pady=(8, 0))
        sweep_fields = (
            ("Start Frequency (Hz)", self.sweep_start_var, 0.001, 1e8),
            ("Stop Frequency (Hz)", self.sweep_stop_var, 0.001, 1e8),
            ("Sweep Time (sec)", self.sweep_time_var, 0.001, 5000),
            ("DC Offset (V)", self.sweep_offset_var, -10, 10),
        )
        for index, (label, variable, minimum, maximum) in enumerate(sweep_fields):
            ttk.Label(sweep, text=label).grid(row=0, column=index * 2, padx=(0, 6), sticky="w")
            ttk.Spinbox(sweep, from_=minimum, to=maximum, increment=100 if "Frequency" in label else 0.1,
                        textvariable=variable, width=11).grid(row=0, column=index * 2 + 1, padx=(0, 10))
        ttk.Label(sweep, text="Spacing").grid(row=0, column=8, sticky="w")
        ttk.Combobox(sweep, textvariable=self.sweep_spacing_var, state="readonly",
                     values=["LIN", "LOG"], width=7).grid(row=0, column=9, padx=(6, 10))
        ttk.Button(sweep, text="Apply Sweep", command=self.apply_sweep).grid(row=1, column=0, columnspan=2, pady=(8, 0), sticky="w")
        ttk.Button(sweep, text="Sweep ON", command=lambda: self.quick_command("Sweep On")).grid(row=1, column=2, pady=(8, 0))
        ttk.Button(sweep, text="Sweep OFF", command=lambda: self.quick_command("Sweep Off")).grid(row=1, column=3, pady=(8, 0))

        arbitrary = ttk.LabelFrame(left, text="Arbitrary Waveform", padding=8)
        arbitrary.pack(fill="both", expand=True, pady=(8, 0))
        ttk.Label(arbitrary, text="Comma-separated normalized samples (-1 to 1)").pack(anchor="w")
        text_frame = ttk.Frame(arbitrary)
        text_frame.pack(fill="both", expand=True, pady=(4, 6))
        self.arb_text = tk.Text(text_frame, wrap="word", height=7)
        arb_scroll = ttk.Scrollbar(text_frame, orient="vertical", command=self.arb_text.yview)
        self.arb_text.configure(yscrollcommand=arb_scroll.set)
        self.arb_text.pack(side="left", fill="both", expand=True)
        arb_scroll.pack(side="right", fill="y")
        buttons = ttk.Frame(arbitrary)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Load CSV", command=self.load_arb_csv).pack(side="left")
        ttk.Button(buttons, text="Upload Arbitrary", command=self.apply_arbitrary).pack(side="left", padx=(8, 0))

        measurement_label = ttk.LabelFrame(right, text="Configured Measurements", padding=6)
        measurement_label.pack(fill="both", expand=True)
        columns = ("parameter", "command")
        self.measurement_tree = ttk.Treeview(
            measurement_label, columns=columns, show="headings", selectmode="browse"
        )
        self.measurement_tree.heading("parameter", text="Parameter")
        self.measurement_tree.heading("command", text="SCPI Command")
        self.measurement_tree.column("parameter", width=170)
        self.measurement_tree.column("command", width=220)
        self.measurement_tree.pack(fill="both", expand=True)
        self.measurement_tree.bind("<<TreeviewSelect>>", self.select_measurement)

        selected = ttk.Frame(right)
        selected.pack(fill="x", pady=(8, 0))
        ttk.Label(selected, text="Selected SCPI").pack(anchor="w")
        self.command_var = tk.StringVar()
        ttk.Entry(selected, textvariable=self.command_var).pack(fill="x", pady=(3, 6))
        ttk.Button(selected, text="Execute / Query", command=self.execute_selected).pack(side="left")
        ttk.Button(selected, text="Save Configuration", command=self.save_configuration).pack(side="left", padx=(8, 0))

        status = ttk.Frame(right)
        status.pack(fill="x", pady=(8, 0))
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(status, textvariable=self.status_var).pack(side="left")
        self.output_text = tk.Text(right, wrap="word", height=14, state="disabled")
        output_scroll = ttk.Scrollbar(right, orient="vertical", command=self.output_text.yview)
        self.output_text.configure(yscrollcommand=output_scroll.set)
        self.output_text.pack(side="left", fill="both", expand=True, pady=(8, 0))
        output_scroll.pack(side="right", fill="y", pady=(8, 0))

        self.load_measurements()

    def set_status(self, text, append=True):
        self.status_var.set(text)
        if append:
            self.append_output(text)

    def append_output(self, text):
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text + "\n")
        self.output_text.see("end")
        self.output_text.configure(state="disabled")

    def load_measurements(self):
        for item in self.measurement_tree.get_children():
            self.measurement_tree.delete(item)
        model = self.model_var.get()
        for parameter, command in self.measurements.get(model, {}).items():
            self.measurement_tree.insert("", "end", values=(parameter, command))

    def select_measurement(self, _event=None):
        selection = self.measurement_tree.selection()
        if selection:
            values = self.measurement_tree.item(selection[0], "values")
            if values:
                self.command_var.set(values[1])

    def refresh_resources(self):
        resources = []
        if pyvisa is not None:
            try:
                resources = list(pyvisa.ResourceManager().list_resources())
            except Exception as exc:
                self.status_var.set(f"VISA resource scan failed: {exc}")
        self.resource_combo["values"] = resources
        if resources and not self.resource_var.get():
            self.resource_combo.current(0)

    def connect_instrument(self):
        if self.controller is not None:
            self.controller.disconnect()
            self.controller = None
            self.connect_button.configure(text="Connect")
            self.set_status("Disconnected")
            return
        resource = self.resource_var.get().strip()
        if not resource:
            messagebox.showwarning("No Resource", "Select or enter a VISA resource.")
            return
        self.set_status("Connecting...", append=False)
        self.run_worker("connect", resource=resource)

    def template(self, name, value=None):
        """Convert a Configuration.txt template into a concrete SCPI command."""
        model = self.model_var.get()
        template = self.command_templates.get(model, {}).get(name)
        if not template:
            raise ValueError(f"No SCPI template configured for '{name}'")
        if "{value}" in template:
            if value is None:
                raise ValueError(f"A value is required for '{name}'")
            return template.replace("{value}", str(value))
        return template

    def run_worker(self, operation, resource=None, commands=None):
        if self.worker_busy:
            messagebox.showinfo("Busy", "Wait for the current operation to finish.")
            return
        self.worker_busy = True
        thread = threading.Thread(
            target=self.worker,
            args=(operation, resource, commands),
            daemon=True,
        )
        thread.start()

    def worker(self, operation, resource, commands):
        if operation == "connect":
            try:
                controller = FGENController(resource)
                identity = controller.connect()
                self.controller = controller
                self.events.put(("connected", identity))
            except Exception as exc:
                self.events.put(("error", f"Connection failed: {exc}"))
            return

        if self.controller is None:
            self.events.put(("error", "Instrument is not connected"))
            return

        for parameter, command in commands or []:
            try:
                result = self.controller.execute(command)
                self.events.put(("success", parameter, command, result))
            except Exception as exc:
                self.events.put(("error", f"{parameter} failed: {exc}"))
                self.events.put(("operation_complete",))
                return
        self.events.put(("operation_complete",))

    def apply_standard(self):
        try:
            frequency = float(self.frequency_var.get())
            amplitude = float(self.amplitude_var.get())
            offset = float(self.offset_var.get())
            if frequency <= 0:
                raise ValueError("Frequency must be greater than zero")
            if amplitude <= 0:
                raise ValueError("Amplitude must be greater than zero")
            shape = self.shape_var.get()
            shape_templates = {
                "Sine": "Shape Sine",
                "Square": "Shape Square",
                "Ramp": "Shape Ramp",
                "Triangle": "Shape Triangle",
                "Pulse": "Shape Pulse",
                "Noise": "Shape Noise",
            }
            commands = [
                ("Shape", self.template(shape_templates[shape])),  # Choose waveform
                ("Amplitude Unit", self.template("Amplitude Unit")),
                ("Frequency", self.template("Frequency", f"{frequency:.12g}")),
                ("Amplitude", self.template("Amplitude", f"{amplitude:.12g}")),
                ("DC Offset", self.template("DC Offset", f"{offset:.12g}")),
            ]
            self.run_worker("standard", commands=commands)
        except (KeyError, TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Invalid Standard Settings", str(exc))

    def apply_sweep(self):
        try:
            start = float(self.sweep_start_var.get())
            stop = float(self.sweep_stop_var.get())
            sweep_time = float(self.sweep_time_var.get())
            offset = float(self.sweep_offset_var.get())
            # This interlock prevents an invalid or descending sweep range.
            if start <= 0 or stop <= 0:
                raise ValueError("Sweep frequencies must be greater than zero")
            if start >= stop:
                raise ValueError("Start frequency must always be less than stop frequency")
            if sweep_time <= 0:
                raise ValueError("Sweep time must be greater than zero")
            spacing = self.sweep_spacing_var.get()
            commands = [
                ("Sweep Off", self.template("Sweep Off")),
                ("DC Offset", self.template("DC Offset", f"{offset:.12g}")),
                ("Sweep Start", self.template("Sweep Start", f"{start:.12g}")),
                ("Sweep Stop", self.template("Sweep Stop", f"{stop:.12g}")),
                ("Sweep Spacing", self.template("Sweep Spacing", spacing)),
                ("Sweep Time", self.template("Sweep Time", f"{sweep_time:.12g}")),
                ("Trigger Source", self.template("Trigger Immediate")),
                ("Sweep On", self.template("Sweep On")),
            ]
            self.run_worker("sweep", commands=commands)
        except (TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Invalid Sweep Settings", str(exc))

    def quick_command(self, name):
        try:
            self.run_worker("quick", commands=[(name, self.template(name))])
        except (ValueError, tk.TclError) as exc:
            messagebox.showerror("Command Error", str(exc))

    def load_arb_csv(self):
        path = filedialog.askopenfilename(
            title="Select Arbitrary Waveform Data",
            filetypes=[("CSV files", "*.csv"), ("Text files", "*.txt"), ("All files", "*.*")]
        )
        if not path:
            return
        values = []
        try:
            with open(path, "r", newline="", encoding="utf-8-sig") as source:
                rows = csv.reader(source)
                for row in rows:
                    for item in row:
                        item = item.strip()
                        if item:
                            values.append(float(item))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Arbitrary Data Error", str(exc))
            return
        if not values:
            messagebox.showwarning("No Data", "The selected file contains no numeric samples.")
            return
        try:
            normalized = self.normalize_samples(values)
        except ValueError as exc:
            messagebox.showerror("Arbitrary Data Error", str(exc))
            return
        self.arb_text.delete("1.0", "end")
        self.arb_text.insert("1.0", ",".join(f"{value:.12g}" for value in normalized))
        self.set_status(f"Loaded {len(normalized)} arbitrary samples", append=True)

    @staticmethod
    def normalize_samples(values):
        if len(values) > 8192:
            raise ValueError("Agilent 33210A supports up to 8192 arbitrary samples")
        if len(values) < 2:
            raise ValueError("Arbitrary waveform requires at least 2 samples")

        if all(-1.0 <= value <= 1.0 for value in values):
            normalized = values
        elif all(-32768 <= value <= 32767 for value in values):
            normalized = [max(-1.0, min(1.0, value / 32768.0)) for value in values]
        elif all(0 <= value <= 4095 for value in values):
            normalized = [(value - 2047.5) / 2047.5 for value in values]
        else:
            normalized = [
                max(-1.0, min(1.0, value))
                for value in values
            ]
        return normalized

    def apply_arbitrary(self):
        try:
            text = self.arb_text.get("1.0", "end").strip()
            if not text:
                raise ValueError("Enter comma-separated arbitrary samples or load a CSV file")
            raw_values = [float(item.strip()) for item in text.replace("\n", ",").split(",") if item.strip()]
            normalized = self.normalize_samples(raw_values)
            data = ",".join(f"{value:.12g}" for value in normalized)
            commands = [
                ("Arbitrary Data", self.template("Arbitrary Data", data)),
                ("Select Volatile Arb", self.template("Arbitrary Select Volatile")),
                ("Shape Arbitrary", self.template("Shape Arbitrary")),
            ]
            self.run_worker("arbitrary", commands=commands)
        except (TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Arbitrary Waveform Error", str(exc))

    def execute_selected(self):
        command = self.command_var.get().strip()
        if not command:
            messagebox.showwarning("No Command", "Select or enter an SCPI command.")
            return
        selection = self.measurement_tree.selection()
        parameter = "Selected Command"
        if selection:
            values = self.measurement_tree.item(selection[0], "values")
            if values:
                parameter = values[0]
        self.run_worker("selected", commands=[(parameter, command)])

    def save_configuration(self):
        """Save the currently selected settings while preserving model command sections."""
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(CONFIG_PATH, encoding="utf-8")
        if not parser.has_section("Defaults"):
            parser.add_section("Defaults")
        parser.set("Defaults", "VISA Resource", self.resource_var.get().strip())
        parser.set("Defaults", "Shape", self.shape_var.get())
        parser.set("Defaults", "Frequency", str(self.frequency_var.get()))
        parser.set("Defaults", "Amplitude", str(self.amplitude_var.get()))
        parser.set("Defaults", "DC Offset", str(self.offset_var.get()))
        parser.set("Defaults", "Sweep Start", str(self.sweep_start_var.get()))
        parser.set("Defaults", "Sweep Stop", str(self.sweep_stop_var.get()))
        parser.set("Defaults", "Sweep Time", str(self.sweep_time_var.get()))
        parser.set("Defaults", "Sweep Spacing", self.sweep_spacing_var.get())
        try:
            with CONFIG_PATH.open("w", encoding="utf-8") as config_file:
                parser.write(config_file)
            self.set_status(f"Configuration saved: {CONFIG_PATH}")
        except OSError as exc:
            messagebox.showerror("Save Failed", str(exc))

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "connected":
                    self.connect_button.configure(text="Disconnect")
                    self.status_var.set("Connected")
                    self.append_output(f"Connected: {event[1]}")
                    self.worker_busy = False
                elif kind == "success":
                    _, parameter, command, result = event
                    self.status_var.set("Operation Successful")
                    self.append_output(f"[{parameter}] {command} -> {result}")
                elif kind == "error":
                    self.status_var.set("Communication Error")
                    self.append_output(f"ERROR: {event[1]}")
                    self.worker_busy = False
                elif kind == "operation_complete":
                    self.status_var.set("Operation Complete")
                    self.worker_busy = False
        except queue.Empty:
            pass
        self.after(100, self.process_events)


if __name__ == "__main__":
    app = FGENApplication()
    app.mainloop()