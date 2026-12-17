import configparser
import queue
import threading
import sys
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path

try:
    import pyvisa
except ImportError:
    pyvisa = None


if getattr(sys, "frozen", False):
    CONFIG_PATH = Path(sys.executable).with_name("Configuration.txt")
else:
    CONFIG_PATH = Path(__file__).with_name("Configuration.txt")


class DMMController:
    def __init__(self, resource):
        self.resource_name = resource
        self.resource = None
        self.resource_manager = None

    def connect(self):
        if pyvisa is None:
            raise RuntimeError("PyVISA is not installed. Install it with: pip install pyvisa pyvisa-py")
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

    def execute(self, command):
        if self.resource is None:
            raise RuntimeError("Instrument is not connected")
        command = command.strip()
        if not command:
            raise ValueError("Command is empty")
        if "?" in command:
            return self.resource.query(command).strip()
        self.resource.write(command)
        return "OK"


class DMMApplication(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("DMM Instrument Controller")
        self.geometry("1050x720")
        self.minsize(900, 620)

        self.events = queue.Queue()
        self.controller = None
        self.models = {}
        self.worker_busy = False

        self.retry_enabled = tk.BooleanVar(value=True)
        self.retry_attempts = tk.IntVar(value=5)
        self.retry_interval = tk.DoubleVar(value=3.0)

        self.load_configuration()
        self.build_ui()
        self.refresh_resources()
        self.after(100, self.process_events)

    def load_configuration(self):
        self.models = {}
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

        if parser.has_section("Models"):
            model_names = []
            if parser.has_option("Models", "Available"):
                model_names = [value.strip() for value in parser.get("Models", "Available").split(",")]
            else:
                model_names = [key.strip() for key, _ in parser.items("Models")]
                if not model_names:
                    model_names = [key.strip() for key in parser.defaults()]
        else:
            model_names = [section for section in parser.sections() if section.lower() != "models"]

        if not model_names:
            model_names = [section for section in parser.sections()]

        for model_name in model_names:
            if model_name and parser.has_section(model_name):
                self.models[model_name] = [
                    (parameter, command.strip())
                    for parameter, command in parser.items(model_name)
                    if command.strip()
                ]

    def build_ui(self):
        self.configure(padx=12, pady=12)
        top = ttk.LabelFrame(self, text="Instrument Selection", padding=10)
        top.pack(fill="x")

        ttk.Label(top, text="DMM Model").grid(row=0, column=0, padx=(0, 8), pady=4, sticky="w")
        self.model_var = tk.StringVar()
        self.model_combo = ttk.Combobox(top, textvariable=self.model_var, state="readonly", width=28)
        self.model_combo["values"] = list(self.models.keys())
        if self.models:
            self.model_combo.current(0)
        self.model_combo.grid(row=0, column=1, padx=(0, 20), pady=4)
        self.model_combo.bind("<<ComboboxSelected>>", lambda _event: self.load_parameters())

        ttk.Label(top, text="VISA Resource").grid(row=0, column=2, padx=(0, 8), pady=4, sticky="w")
        self.resource_var = tk.StringVar()
        self.resource_combo = ttk.Combobox(top, textvariable=self.resource_var, width=38)
        self.resource_combo.grid(row=0, column=3, padx=(0, 8), pady=4)
        ttk.Button(top, text="Refresh", command=self.refresh_resources).grid(row=0, column=4, padx=(0, 8))

        self.connect_button = ttk.Button(top, text="Connect", command=self.connect_instrument)
        self.connect_button.grid(row=0, column=5)

        retry = ttk.LabelFrame(top, text="Automatic Retry", padding=6)
        retry.grid(row=1, column=0, columnspan=6, pady=(10, 0), sticky="ew")
        ttk.Checkbutton(retry, text="Retry if communication fails", variable=self.retry_enabled).grid(row=0, column=0, padx=(0, 15))
        ttk.Label(retry, text="Attempts").grid(row=0, column=1)
        ttk.Spinbox(retry, from_=1, to=20, textvariable=self.retry_attempts, width=6).grid(row=0, column=2, padx=(5, 15))
        ttk.Label(retry, text="Interval (sec)").grid(row=0, column=3)
        ttk.Spinbox(retry, from_=0.5, to=60, increment=0.5, textvariable=self.retry_interval, width=7).grid(row=0, column=4, padx=(5, 0))

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, pady=(10, 0))

        left = ttk.LabelFrame(main, text="Parameters and Configuration", padding=8)
        right = ttk.LabelFrame(main, text="Command Output and Status", padding=8)
        main.add(left, weight=1)
        main.add(right, weight=2)

        columns = ("parameter", "command")
        self.parameter_tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="browse")
        self.parameter_tree.heading("parameter", text="Parameter")
        self.parameter_tree.heading("command", text="Command")
        self.parameter_tree.column("parameter", width=180)
        self.parameter_tree.column("command", width=260)
        self.parameter_tree.pack(fill="both", expand=True)
        self.parameter_tree.bind("<<TreeviewSelect>>", self.select_parameter)

        command_row = ttk.Frame(left)
        command_row.pack(fill="x", pady=(8, 0))
        ttk.Label(command_row, text="Selected command").pack(anchor="w")
        self.command_var = tk.StringVar()
        ttk.Entry(command_row, textvariable=self.command_var).pack(fill="x", pady=(3, 6))
        ttk.Button(command_row, text="Query Selected", command=self.query_selected).pack(side="left")
        ttk.Button(command_row, text="Run All Commands", command=self.run_all).pack(side="left", padx=(8, 0))

        status_row = ttk.Frame(right)
        status_row.pack(fill="x")
        ttk.Label(status_row, text="Connection").pack(side="left")
        self.connection_indicator = tk.Canvas(status_row, width=16, height=16, highlightthickness=0)
        self.connection_indicator.pack(side="left", padx=(6, 12))
        self.connection_indicator.create_oval(2, 2, 14, 14, fill="#9ca3af", outline="")
        ttk.Label(status_row, text="Last command").pack(side="left")
        self.command_indicator = tk.Canvas(status_row, width=16, height=16, highlightthickness=0)
        self.command_indicator.pack(side="left", padx=(6, 12))
        self.command_indicator.create_oval(2, 2, 14, 14, fill="#9ca3af", outline="")
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(status_row, textvariable=self.status_var).pack(side="left")

        output_row = ttk.Frame(right)
        output_row.pack(fill="both", expand=True, pady=(8, 0))
        self.output_text = tk.Text(output_row, wrap="word", height=20, state="disabled")
        scrollbar = ttk.Scrollbar(output_row, orient="vertical", command=self.output_text.yview)
        self.output_text.configure(yscrollcommand=scrollbar.set)
        self.output_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        ttk.Label(right, text="Retry status").pack(anchor="w", pady=(8, 0))
        self.retry_status_var = tk.StringVar(value="Idle")
        ttk.Label(right, textvariable=self.retry_status_var).pack(anchor="w")

        self.load_parameters()

    def set_indicator(self, canvas, color):
        canvas.delete("all")
        canvas.create_oval(2, 2, 14, 14, fill=color, outline="")

    def append_output(self, text):
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text + "\n")
        self.output_text.see("end")
        self.output_text.configure(state="disabled")

    def load_parameters(self):
        for item in self.parameter_tree.get_children():
            self.parameter_tree.delete(item)
        model = self.model_var.get()
        for parameter, command in self.models.get(model, []):
            self.parameter_tree.insert("", "end", values=(parameter, command))
        if self.parameter_tree.get_children():
            first = self.parameter_tree.get_children()[0]
            self.parameter_tree.selection_set(first)
            self.parameter_tree.focus(first)
            self.select_parameter()

    def select_parameter(self, _event=None):
        selection = self.parameter_tree.selection()
        if not selection:
            return
        values = self.parameter_tree.item(selection[0], "values")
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
        if resources:
            self.resource_combo.current(0)

    def connect_instrument(self):
        if self.controller is not None:
            self.controller.disconnect()
            self.controller = None
            self.connect_button.configure(text="Connect")
            self.set_indicator(self.connection_indicator, "#9ca3af")
            self.status_var.set("Disconnected")
            return
        resource = self.resource_var.get().strip()
        if not resource:
            messagebox.showwarning("No Resource", "Select or enter a VISA resource.")
            return
        self.status_var.set("Connecting...")
        self.set_indicator(self.connection_indicator, "#f59e0b")
        self.run_worker("connect", resource)

    def run_worker(self, operation, resource=None, command=None, parameter=None):
        if self.worker_busy:
            messagebox.showinfo("Busy", "Wait for the current instrument operation to finish.")
            return
        self.worker_busy = True
        thread = threading.Thread(
            target=self.worker,
            args=(operation, resource, command, parameter),
            daemon=True,
        )
        thread.start()

    def worker(self, operation, resource, command, parameter):
        if operation == "connect":
            try:
                controller = DMMController(resource)
                identity = controller.connect()
                self.controller = controller
                self.events.put(("connected", identity))
            except Exception as exc:
                self.events.put(("error", f"Connection failed: {exc}"))
            return

        if self.controller is None:
            self.events.put(("error", "Instrument is not connected"))
            return

        if operation == "run_all":
            commands = self.models.get(self.model_var.get(), [])
        else:
            commands = [(parameter or "Selected Command", command)]

        for parameter_name, selected_command in commands:
            self.execute_with_retry(parameter_name, selected_command)
            if operation == "selected":
                break
        self.events.put(("operation_complete", operation))

    def execute_with_retry(self, parameter_name, command):
        attempts = max(1, self.retry_attempts.get()) if self.retry_enabled.get() else 1
        interval = max(0.5, self.retry_interval.get())

        for attempt in range(1, attempts + 1):
            try:
                if self.controller.resource is None:
                    self.controller.connect()
                result = self.controller.execute(command)
                self.events.put(("success", parameter_name, command, result))
                return True
            except Exception as exc:
                self.events.put(("command_error", parameter_name, command, str(exc), attempt, attempts))
                if attempt < attempts:
                    self.events.put(("retrying", parameter_name, attempt, attempts))
                    threading.Event().wait(interval)
                    try:
                        self.controller.disconnect()
                    except Exception:
                        pass

                    if self.retry_enabled.get():
                        try:
                            identity = self.controller.connect()
                            self.events.put(("reconnected", identity))
                        except Exception:
                            pass
        return False

    def query_selected(self):
        command = self.command_var.get().strip()
        if not command:
            messagebox.showwarning("No Command", "Select a parameter or enter a command.")
            return
        selection = self.parameter_tree.selection()
        parameter = "Selected Command"
        if selection:
            values = self.parameter_tree.item(selection[0], "values")
            if values:
                parameter = values[0]
        self.run_worker("selected", command=command, parameter=parameter)

    def run_all(self):
        if not self.models.get(self.model_var.get()):
            messagebox.showwarning("No Commands", "No commands are configured for this model.")
            return
        self.run_worker("run_all")

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "connected":
                    self.connect_button.configure(text="Disconnect")
                    self.set_indicator(self.connection_indicator, "#22c55e")
                    self.status_var.set("Connected")
                    self.retry_status_var.set("Idle")
                    self.append_output(f"Connected: {event[1]}")
                    self.worker_busy = False
                elif kind == "error":
                    self.set_indicator(self.connection_indicator, "#ef4444")
                    self.set_indicator(self.command_indicator, "#ef4444")
                    self.status_var.set("Communication Error")
                    self.retry_status_var.set("Idle")
                    self.append_output(f"ERROR: {event[1]}")
                    self.worker_busy = False
                elif kind == "success":
                    _, parameter, command, result = event
                    self.set_indicator(self.connection_indicator, "#22c55e")
                    self.set_indicator(self.command_indicator, "#22c55e")
                    self.status_var.set("Command Successful")
                    self.retry_status_var.set("Idle")
                    self.append_output(f"[{parameter}] {command} -> {result}")
                elif kind == "command_error":
                    _, parameter, command, error, attempt, attempts = event
                    self.set_indicator(self.connection_indicator, "#ef4444")
                    self.set_indicator(self.command_indicator, "#ef4444")
                    self.status_var.set("Communication Error")
                    self.retry_status_var.set(
                        f"{parameter}: attempt {attempt} of {attempts} failed"
                    )
                    self.append_output(
                        f"ERROR [{parameter}] {command}: {error} "
                        f"(attempt {attempt}/{attempts})"
                    )
                elif kind == "retrying":
                    _, parameter, attempt, attempts = event
                    self.set_indicator(self.command_indicator, "#f59e0b")
                    self.retry_status_var.set(
                        f"Retrying {parameter}: attempt {attempt + 1} of {attempts}"
                    )
                    self.append_output(
                        f"RETRY: {parameter} - waiting "
                        f"{max(0.5, self.retry_interval.get()):.1f} seconds"
                    )
                elif kind == "reconnected":
                    self.set_indicator(self.connection_indicator, "#22c55e")
                    self.append_output(f"Reconnected: {event[1]}")
                elif kind == "operation_complete":
                    self.worker_busy = False
                    if self.status_var.get() != "Communication Error":
                        self.status_var.set("Operation Complete")
        except queue.Empty:
            pass
        self.after(100, self.process_events)


if __name__ == "__main__":
    app = DMMApplication()
    app.mainloop()