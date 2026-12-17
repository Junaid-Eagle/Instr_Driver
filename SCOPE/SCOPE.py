import configparser
import math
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


if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")


class ScopeController:
    def __init__(self, resource_name):
        self.resource_name = resource_name
        self.resource_manager = None
        self.resource = None

    def connect(self):
        if pyvisa is None:
            raise RuntimeError("PyVISA is not installed")
        if self.resource_manager is None:
            self.resource_manager = pyvisa.ResourceManager()
        self.resource = self.resource_manager.open_resource(self.resource_name)
        self.resource.timeout = 8000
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
        return self.query(command) if "?" in command else self.write(command)


class ScopeApplication(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Oscilloscope Controller - Agilent 3054A")
        self.geometry("1380x820")
        self.minsize(1100, 700)

        self.events = queue.Queue()
        self.controller = None
        self.worker_busy = False
        self.waveforms = {}
        self.models = {}
        self.measurements = {}
        self.templates = {}

        self.load_configuration()
        self.build_ui()
        self.refresh_resources()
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

        if parser.has_section("Models") and parser.has_option("Models", "Available"):
            names = [item.strip() for item in parser.get("Models", "Available").split(",") if item.strip()]
        else:
            names = [section for section in parser.sections() if section not in ("Models", "Defaults")]

        def default(option, fallback):
            return parser.get("Defaults", option, fallback=fallback) if parser.has_section("Defaults") else fallback

        self.resource_var = tk.StringVar(value=default("VISA Resource", ""))
        self.channel_vars = {
            1: tk.BooleanVar(value=self._bool(default("Channel 1", "True"))),
            2: tk.BooleanVar(value=self._bool(default("Channel 2", "True"))),
            3: tk.BooleanVar(value=self._bool(default("Channel 3", "False"))),
            4: tk.BooleanVar(value=self._bool(default("Channel 4", "False"))),
        }
        self.time_range_var = tk.DoubleVar(value=float(default("Horizontal Time", "1E-3")))
        self.vertical_scale_var = tk.DoubleVar(value=float(default("Vertical Scale", "1.0")))
        self.acquisition_var = tk.StringVar(value="Normal")
        self.coupling_var = tk.StringVar(value="DC")

        self.models = {name: name for name in names}
        self.measurements = {}
        self.templates = {}
        for name in names:
            if parser.has_section(name):
                self.measurements[name] = dict(parser.items(name))
            config_name = f"{name} Configuration"
            if parser.has_section(config_name):
                self.templates[name] = dict(parser.items(config_name))

    @staticmethod
    def _bool(value):
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def build_ui(self):
        self.configure(padx=10, pady=10)

        top = ttk.LabelFrame(self, text="Instrument", padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Scope Model").grid(row=0, column=0, padx=(0, 6), sticky="w")
        self.model_var = tk.StringVar(value=next(iter(self.models), ""))
        ttk.Combobox(top, textvariable=self.model_var, values=list(self.models),
                     state="readonly", width=24).grid(row=0, column=1, padx=(0, 18))
        ttk.Label(top, text="VISA Resource").grid(row=0, column=2, padx=(0, 6), sticky="w")
        self.resource_combo = ttk.Combobox(top, textvariable=self.resource_var, width=42)
        self.resource_combo.grid(row=0, column=3, padx=(0, 8))
        ttk.Button(top, text="Refresh", command=self.refresh_resources).grid(row=0, column=4, padx=(0, 8))
        self.connect_button = ttk.Button(top, text="Connect", command=self.connect_instrument)
        self.connect_button.grid(row=0, column=5)

        self.connection_indicator = tk.Canvas(top, width=16, height=16, highlightthickness=0)
        self.connection_indicator.grid(row=0, column=6, padx=(10, 0))
        self.connection_indicator.create_oval(2, 2, 14, 14, fill="#9ca3af", outline="")

        controls = ttk.LabelFrame(self, text="Horizontal, Vertical, Acquisition and Channels", padding=8)
        controls.pack(fill="x", pady=(8, 0))

        ttk.Label(controls, text="Time Range (s)").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(controls, from_=1e-9, to=1000, increment=1e-3,
                    textvariable=self.time_range_var, width=12).grid(row=0, column=1, padx=(6, 16))
        ttk.Label(controls, text="Vertical Scale (V/div)").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(controls, from_=0.001, to=100, increment=0.1,
                    textvariable=self.vertical_scale_var, width=12).grid(row=0, column=3, padx=(6, 16))
        ttk.Label(controls, text="Acquisition").grid(row=0, column=4, sticky="w")
        ttk.Combobox(controls, textvariable=self.acquisition_var,
                     values=["Normal", "High Resolution"], state="readonly",
                     width=16).grid(row=0, column=5, padx=(6, 16))
        ttk.Label(controls, text="Coupling").grid(row=0, column=6, sticky="w")
        ttk.Combobox(controls, textvariable=self.coupling_var,
                     values=["DC", "AC", "GND"], state="readonly",
                     width=8).grid(row=0, column=7, padx=(6, 16))

        for channel in range(1, 5):
            ttk.Checkbutton(controls, text=f"CH {channel}",
                            variable=self.channel_vars[channel]).grid(
                                row=1, column=channel - 1, padx=(0, 12), pady=(8, 0), sticky="w")

        ttk.Button(controls, text="Apply Scale", command=self.apply_scales).grid(row=1, column=4, pady=(8, 0))
        ttk.Button(controls, text="Autoscale", command=self.autoscale).grid(row=1, column=5, pady=(8, 0))
        ttk.Button(controls, text="Run", command=lambda: self.quick_template("Run")).grid(row=1, column=6, pady=(8, 0))
        ttk.Button(controls, text="Stop", command=lambda: self.quick_template("Stop")).grid(row=1, column=7, pady=(8, 0))

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, pady=(8, 0))
        plot_frame = ttk.LabelFrame(main, text="Waveform Display", padding=6)
        side = ttk.LabelFrame(main, text="Measurements and Analysis", padding=8)
        main.add(plot_frame, weight=3)
        main.add(side, weight=2)

        self.plot = tk.Canvas(plot_frame, background="#111827", highlightthickness=0)
        self.plot.pack(fill="both", expand=True)
        self.plot.bind("<Configure>", lambda _event: self.draw_waveforms())

        buttons = ttk.Frame(side)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Acquire & Analyze", command=self.acquire_and_analyze).pack(side="left")
        ttk.Button(buttons, text="Clear", command=self.clear_output).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Save CSV", command=self.save_csv).pack(side="left", padx=(8, 0))

        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(side, textvariable=self.status_var).pack(anchor="w", pady=(8, 0))

        table_frame = ttk.Frame(side)
        table_frame.pack(fill="both", expand=True, pady=(8, 0))
        columns = ("channel", "measurement", "value")
        self.measure_tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=18)
        for column, label, width in (
            ("channel", "Channel", 70),
            ("measurement", "Measurement", 150),
            ("value", "Value", 150),
        ):
            self.measure_tree.heading(column, text=label)
            self.measure_tree.column(column, width=width, stretch=True)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.measure_tree.yview)
        self.measure_tree.configure(yscrollcommand=scrollbar.set)
        self.measure_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    def set_indicator(self, color):
        self.connection_indicator.delete("all")
        self.connection_indicator.create_oval(2, 2, 14, 14, fill=color, outline="")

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

    def connect_instrument(self):
        if self.controller is not None:
            self.controller.disconnect()
            self.controller = None
            self.connect_button.configure(text="Connect")
            self.set_indicator("#9ca3af")
            self.status_var.set("Disconnected")
            return
        resource = self.resource_var.get().strip()
        if not resource:
            messagebox.showwarning("No Resource", "Select or enter a VISA resource.")
            return
        self.status_var.set("Connecting...")
        self.set_indicator("#f59e0b")
        self.run_worker("connect", resource=resource)

    def template(self, name, **values):
        command = self.templates.get(self.model_var.get(), {}).get(name)
        if not command:
            raise RuntimeError(f"Configuration command '{name}' is missing")
        return command.format(**values)

    def run_worker(self, operation, resource=None, channel=None, command=None):
        if self.worker_busy:
            messagebox.showinfo("Busy", "Wait for the current operation to finish.")
            return
        self.worker_busy = True
        threading.Thread(
            target=self.worker,
            args=(operation, resource, channel, command),
            daemon=True,
        ).start()

    def worker(self, operation, resource, channel, command):
        try:
            if operation == "connect":
                controller = ScopeController(resource)
                identity = controller.connect()
                self.controller = controller
                self.events.put(("connected", identity))
                return
            if self.controller is None:
                raise RuntimeError("Instrument is not connected")
            if operation == "template":
                result = self.controller.execute(command)
                self.events.put(("success", "Command", command, result))
            elif operation == "acquire":
                self.acquire_measurements()
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def acquire_measurements(self):
        selected = [channel for channel in range(1, 5) if self.channel_vars[channel].get()]
        if not selected:
            raise RuntimeError("Select at least one channel")

        results = {}
        waveforms = {}
        for channel in selected:
            channel_name = f"CHAN{channel}"
            self.controller.write(self.template("Channel Display", channel=channel, value="ON"))
            self.controller.write(self.template("Waveform Source", channel=channel_name))
            self.controller.write(self.template("Waveform Format"))
            self.controller.write(self.template("Waveform Points Mode"))
            preamble = self.controller.query(self.template("Waveform Preamble"))
            raw = self.controller.query(self.template("Waveform Data"))
            x_values, y_values = self.parse_waveform(preamble, raw)
            waveforms[channel] = (x_values, y_values)

            measurement_results = {}
            definitions = self.measurements.get(self.model_var.get(), {})
            for label, command_template in definitions.items():
                try:
                    command = command_template.format(channel=channel_name)
                    result = self.controller.query(command)
                    measurement_results[label] = result
                except Exception:
                    continue
            local = analyze_waveform(x_values, y_values)
            for label, value in local.items():
                measurement_results.setdefault(label, value)
            results[channel] = measurement_results

        self.events.put(("analysis", waveforms, results))

    def parse_waveform(self, preamble, raw):
        fields = [field.strip() for field in preamble.split(",")]
        numeric = []
        for field in fields:
            try:
                numeric.append(float(field))
            except ValueError:
                numeric.append(None)

        try:
            x_increment = numeric[4]
            x_origin = numeric[5]
            y_increment = numeric[7]
            y_origin = numeric[8]
            if any(value is None for value in (x_increment, x_origin, y_increment, y_origin)):
                raise ValueError
        except (IndexError, ValueError):
            x_increment = 1.0
            x_origin = 0.0
            y_increment = 1.0
            y_origin = 0.0

        text = raw.strip()
        if text.startswith("#"):
            text = text.split(",", 1)[-1]
        values = []
        for item in text.split(","):
            try:
                values.append(float(item.strip()))
            except ValueError:
                continue
        x_values = [x_origin + index * x_increment for index in range(len(values))]
        y_values = [(value - y_origin) * y_increment for value in values]
        return x_values, y_values

    def quick_template(self, name):
        try:
            command = self.template(name)
            self.run_worker("template", command=command)
        except Exception as exc:
            messagebox.showerror("Command Error", str(exc))

    def apply_scales(self):
        try:
            commands = [
                self.template("Time Range", value=format_engineering(self.time_range_var.get())),
                self.template("Acquisition " + self.acquisition_var.get()),
            ]
            for channel in range(1, 5):
                if self.channel_vars[channel].get():
                    commands.append(self.template("Channel Display", channel=channel, value="ON"))
                    commands.append(self.template("Channel Scale",
                                                  channel=channel,
                                                  value=format_engineering(self.vertical_scale_var.get())))
                    commands.append(self.template("Channel Coupling",
                                                  channel=channel,
                                                  value=self.coupling_var.get()))
                else:
                    commands.append(self.template("Channel Display", channel=channel, value="OFF"))
            self.run_worker("template", command=";".join(commands))
        except Exception as exc:
            messagebox.showerror("Configuration Error", str(exc))

    def autoscale(self):
        try:
            self.run_worker("template", command=self.template("Autoscale"))
        except Exception as exc:
            messagebox.showerror("Configuration Error", str(exc))

    def acquire_and_analyze(self):
        self.run_worker("acquire")

    def clear_output(self):
        for item in self.measure_tree.get_children():
            self.measure_tree.delete(item)
        self.waveforms = {}
        self.draw_waveforms()
        self.status_var.set("Ready")

    def save_csv(self):
        if not self.waveforms:
            messagebox.showinfo("No Data", "Acquire a waveform before saving.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
        )
        if not path:
            return
        import csv
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["Time (s)"] + [f"CH{channel} (V)" for channel in sorted(self.waveforms)])
            row_count = max(len(values[1]) for values in self.waveforms.values())
            x_values = next(iter(self.waveforms.values()))[0]
            for index in range(row_count):
                row = [x_values[index] if index < len(x_values) else ""]
                for channel in sorted(self.waveforms):
                    values = self.waveforms[channel][1]
                    row.append(values[index] if index < len(values) else "")
                writer.writerow(row)
        self.status_var.set(f"Saved: {path}")

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "connected":
                    self.connect_button.configure(text="Disconnect")
                    self.set_indicator("#22c55e")
                    self.status_var.set("Connected")
                    self.worker_busy = False
                elif kind == "success":
                    self.set_indicator("#22c55e")
                    self.status_var.set("Command successful")
                    self.worker_busy = False
                elif kind == "analysis":
                    self.waveforms = event[1]
                    self.populate_measurements(event[2])
                    self.draw_waveforms()
                    self.status_var.set("Acquisition and analysis complete")
                    self.worker_busy = False
                elif kind == "error":
                    self.set_indicator("#ef4444")
                    self.status_var.set("Communication Error")
                    messagebox.showerror("Instrument Error", event[1])
                    self.worker_busy = False
        except queue.Empty:
            pass
        self.after(100, self.process_events)

    def populate_measurements(self, results):
        for item in self.measure_tree.get_children():
            self.measure_tree.delete(item)
        for channel in sorted(results):
            for label, value in results[channel].items():
                if isinstance(value, float):
                    displayed = format_measurement(label, value)
                else:
                    try:
                        numeric = float(str(value).strip())
                        displayed = format_measurement(label, numeric)
                    except ValueError:
                        displayed = str(value).strip()
                self.measure_tree.insert("", "end", values=(f"CH{channel}", label, displayed))

    def draw_waveforms(self):
        width = max(self.plot.winfo_width(), 100)
        height = max(self.plot.winfo_height(), 100)
        self.plot.delete("all")
        margin_left, margin_right = 55, 20
        margin_top, margin_bottom = 20, 35
        plot_width = width - margin_left - margin_right
        plot_height = height - margin_top - margin_bottom

        self.plot.create_rectangle(margin_left, margin_top,
                                   margin_left + plot_width,
                                   margin_top + plot_height,
                                   outline="#4b5563")
        for index in range(1, 10):
            x = margin_left + plot_width * index / 10
            self.plot.create_line(x, margin_top, x, margin_top + plot_height, fill="#1f2937")
        for index in range(1, 8):
            y = margin_top + plot_height * index / 8
            self.plot.create_line(margin_left, y, margin_left + plot_width, y, fill="#1f2937")

        colors = {1: "#22d3ee", 2: "#facc15", 3: "#fb7185", 4: "#a78bfa"}
        if not self.waveforms:
            self.plot.create_text(width / 2, height / 2,
                                  text="No waveform acquired",
                                  fill="#9ca3af")
            return

        all_x = [x for x_values, _ in self.waveforms.values() for x in x_values]
        all_y = [y for _, y_values in self.waveforms.values() for y in y_values]
        x_min = min(all_x) if all_x else 0
        x_max = max(all_x) if all_x else 1
        y_min = min(all_y) if all_y else -1
        y_max = max(all_y) if all_y else 1
        if x_max == x_min:
            x_max = x_min + 1
        if y_max == y_min:
            y_max = y_min + 1

        for channel, (x_values, y_values) in sorted(self.waveforms.items()):
            points = []
            for x_value, y_value in zip(x_values, y_values):
                px = margin_left + (x_value - x_min) / (x_max - x_min) * plot_width
                py = margin_top + (y_max - y_value) / (y_max - y_min) * plot_height
                points.extend((px, py))
            if len(points) >= 4:
                self.plot.create_line(*points, fill=colors[channel], width=2)


def format_engineering(value):
    return f"{value:.10g}"


def format_measurement(label, value):
    if "Frequency" in label:
        if abs(value) >= 1e6:
            return f"{value / 1e6:.6g} MHz"
        if abs(value) >= 1e3:
            return f"{value / 1e3:.6g} kHz"
        return f"{value:.6g} Hz"
    if "Time" in label or "Period" in label:
        if abs(value) >= 1:
            return f"{value:.6g} s"
        if abs(value) >= 1e-3:
            return f"{value * 1e3:.6g} ms"
        if abs(value) >= 1e-6:
            return f"{value * 1e6:.6g} us"
        return f"{value * 1e9:.6g} ns"
    if "Duty" in label:
        return f"{value:.3g}%"
    if any(word in label for word in ("RMS", "Average", "Maximum", "Minimum", "Peak")):
        if abs(value) >= 1:
            return f"{value:.6g} V"
        return f"{value * 1e3:.6g} mV"
    return f"{value:.6g}"


def analyze_waveform(x_values, y_values):
    if not y_values:
        return {}
    minimum = min(y_values)
    maximum = max(y_values)
    average = sum(y_values) / len(y_values)
    dc_rms = math.sqrt(sum(value * value for value in y_values) / len(y_values))
    ac_rms = math.sqrt(sum((value - average) ** 2 for value in y_values) / len(y_values))
    results = {
        "Peak-To-Peak": maximum - minimum,
        "Maximum": maximum,
        "Minimum": minimum,
        "Average": average,
        "DC RMS": dc_rms,
        "AC RMS": ac_rms,
    }
    if len(x_values) < 3:
        return results

    midpoint = (maximum + minimum) / 2.0
    positive_crossings = []
    for index in range(1, len(y_values)):
        if y_values[index - 1] <= midpoint < y_values[index]:
            fraction = (midpoint - y_values[index - 1]) / (y_values[index] - y_values[index - 1])
            positive_crossings.append(x_values[index - 1] + fraction * (x_values[index] - x_values[index - 1]))

    periods = [
        positive_crossings[index] - positive_crossings[index - 1]
        for index in range(1, len(positive_crossings))
        if positive_crossings[index] > positive_crossings[index - 1]
    ]
    if periods:
        period = sum(periods) / len(periods)
        results["Period"] = period
        results["Frequency"] = 1.0 / period

    low_level = minimum + 0.1 * (maximum - minimum)
    high_level = minimum + 0.9 * (maximum - minimum)
    rise_times = []
    fall_times = []
    for index in range(1, len(y_values)):
        previous = y_values[index - 1]
        current = y_values[index]
        if previous <= low_level < current:
            rise_times.append(x_values[index] - x_values[index - 1])
        if previous >= high_level > current:
            fall_times.append(x_values[index] - x_values[index - 1])
    if rise_times:
        results["Rise Time"] = sum(rise_times) / len(rise_times)
    if fall_times:
        results["Fall Time"] = sum(fall_times) / len(fall_times)

    above_count = sum(value >= midpoint for value in y_values)
    results["Duty Cycle"] = 100.0 * above_count / len(y_values)
    return results


if __name__ == "__main__":
    app = ScopeApplication()
    app.mainloop()