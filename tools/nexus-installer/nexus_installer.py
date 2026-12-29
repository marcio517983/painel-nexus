#!/usr/bin/env python3
"""Instalador Nexus com janela (Tkinter, somente biblioteca padrão).

Fluxo em etapas: perfil/porta → gravar firmware → configurar central ou
parear escravo → checklist de validação. Operações longas rodam em thread
e o log nunca mostra segredos (ver nexus_core.scrub).
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import nexus_core as core


class InstallerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Instalador Nexus — firmware ESP32")
        self.geometry("860x760")
        self.minsize(760, 640)

        self.catalog: list[dict] = []
        self.ports: list[core.SerialPortInfo] = []
        self.hub_ports: list[core.SerialPortInfo] = []
        self.package: core.FirmwarePackage | None = None
        self.busy = False
        self.events: queue.Queue = queue.Queue()
        self._buttons: list[ttk.Button] = []

        self.profile_var = tk.StringVar(value="devkit-central")
        self.port_var = tk.StringVar()
        self.hub_port_var = tk.StringVar()
        self.zip_var = tk.StringVar()
        self.provision_var = tk.StringVar()
        self.ssid_var = tk.StringVar()
        self.password_var = tk.StringVar()
        self.pump_var = tk.BooleanVar(value=False)
        self.loads_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Escolha o perfil e a porta para começar.")
        self.relay_vars = [tk.BooleanVar() for _ in range(4)]
        self.reed_vars = [tk.BooleanVar() for _ in range(4)]
        self.relay_checks: list[ttk.Checkbutton] = []
        self.reed_checks: list[ttk.Checkbutton] = []

        self._build()
        self.refresh_ports()
        self._load_catalog_async()
        self.after(100, self._drain_events)

    # ------------------------------------------------------------ layout

    def _button(self, parent, text, command, **kwargs):
        button = ttk.Button(parent, text=text, command=command, **kwargs)
        self._buttons.append(button)
        return button

    def _build(self):
        root = ttk.Frame(self, padding=12)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)

        ttk.Label(root, text="Instalador Nexus", font=("TkDefaultFont", 16, "bold")).grid(
            row=0, column=0, sticky="w")
        ttk.Label(root, text="Grava o firmware, configura a central ou pareia o escravo. "
                             "Nenhum relé é pulsado pelo instalador.").grid(row=1, column=0, sticky="w", pady=(0, 8))

        # Etapa 1 ------------------------------------------------------
        step1 = ttk.LabelFrame(root, text="Etapa 1 — Perfil e porta serial", padding=10)
        step1.grid(row=2, column=0, sticky="ew", pady=4)
        step1.columnconfigure(1, weight=1)
        ttk.Label(step1, text="Perfil da placa:").grid(row=0, column=0, sticky="w")
        self.profile_box = ttk.Combobox(step1, textvariable=self.profile_var, state="readonly")
        self.profile_box.grid(row=0, column=1, sticky="ew", padx=6)
        self.profile_box.bind("<<ComboboxSelected>>", lambda _e: self._profile_changed())
        self._refresh_profile_labels()

        ttk.Label(step1, text="Porta da placa:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.port_box = ttk.Combobox(step1, textvariable=self.port_var, state="readonly")
        self.port_box.grid(row=1, column=1, sticky="ew", padx=6, pady=(6, 0))
        self._button(step1, "Atualizar portas", self.refresh_ports).grid(row=1, column=2, pady=(6, 0))
        self._button(step1, "Identificar placa", self.identify).grid(row=2, column=1, sticky="w", padx=6, pady=(8, 0))
        ttk.Label(step1, text="Se a placa ainda não tem firmware Nexus, a identificação falha — "
                              "nesse caso siga direto para a gravação.").grid(
            row=3, column=1, sticky="w", padx=6)

        # Etapa 2 ------------------------------------------------------
        step2 = ttk.LabelFrame(root, text="Etapa 2 — Gravar firmware (preserva a NVS)", padding=10)
        step2.grid(row=3, column=0, sticky="ew", pady=4)
        step2.columnconfigure(1, weight=1)
        ttk.Label(step2, text="ZIP local (opcional):").grid(row=0, column=0, sticky="w")
        ttk.Entry(step2, textvariable=self.zip_var).grid(row=0, column=1, sticky="ew", padx=6)
        self._button(step2, "Escolher ZIP…", self._choose_zip).grid(row=0, column=2)
        ttk.Label(step2, text="Sem ZIP local, o pacote é baixado do catálogo oficial e conferido por checksum.").grid(
            row=1, column=1, sticky="w", padx=6)
        ttk.Checkbutton(
            step2,
            text="Confirmo que as cargas (portões, fechaduras, bomba) estão desconectadas durante a gravação.",
            variable=self.loads_var,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self._button(step2, "Gravar firmware", self.flash).grid(row=3, column=1, sticky="w", padx=6, pady=(8, 0))

        # Etapa 3 ------------------------------------------------------
        self.step3 = ttk.LabelFrame(root, text="Etapa 3 — Configurar", padding=10)
        self.step3.grid(row=4, column=0, sticky="ew", pady=4)
        self.step3.columnconfigure(1, weight=1)
        self._build_step3()

        # Etapa final --------------------------------------------------
        step4 = ttk.LabelFrame(root, text="Etapa final — Validação", padding=10)
        step4.grid(row=5, column=0, sticky="ew", pady=4)
        ttk.Label(step4, text="Confira: placa sincronizou no painel (saúde/RSSI aparecendo), "
                              "canais e reeds fisicamente, bomba se houver. "
                              "Compilação não substitui o teste físico.").grid(row=0, column=0, sticky="w")
        self._button(step4, "Ouvir monitor serial (10 s)", self.monitor).grid(row=1, column=0, sticky="w", pady=(8, 0))

        # Log ----------------------------------------------------------
        log_frame = ttk.LabelFrame(root, text="Registro da operação (sem segredos)", padding=8)
        log_frame.grid(row=6, column=0, sticky="nsew", pady=4)
        root.rowconfigure(6, weight=1)
        self.log_text = tk.Text(log_frame, height=10, wrap="word", state="disabled")
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scroll.set)

        bottom = ttk.Frame(root)
        bottom.grid(row=7, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left", fill="x", expand=True)
        self._button(bottom, "Salvar log…", self.save_log).pack(side="right")

    def _build_step3(self):
        for child in self.step3.winfo_children():
            child.destroy()
        self.relay_checks, self.reed_checks = [], []
        profile = self._selected_profile()
        _label, channels, has_pump = core.PROFILES[profile]
        is_slave = profile in core.SLAVE_PROFILES
        self.step3.configure(
            text="Etapa 3 — Parear escravo com a central hub" if is_slave
            else "Etapa 3 — Configurar a central")

        row = 0
        if is_slave:
            ttk.Label(self.step3, text="Porta da central hub (já no Wi-Fi):").grid(row=row, column=0, sticky="w")
            self.hub_box = ttk.Combobox(self.step3, textvariable=self.hub_port_var, state="readonly")
            self.hub_box.grid(row=row, column=1, sticky="ew", padx=6)
            self._sync_hub_ports()
            row += 1
            ttk.Label(self.step3, text="A porta da Etapa 1 é a do escravo. As chaves de rádio "
                                       "passam só pelos dois cabos USB.").grid(
                row=row, column=1, sticky="w", padx=6)
            row += 1
        else:
            ttk.Label(self.step3, text="provision.json do Master:").grid(row=row, column=0, sticky="w")
            ttk.Entry(self.step3, textvariable=self.provision_var).grid(row=row, column=1, sticky="ew", padx=6)
            self._button(self.step3, "Escolher…", self._choose_provision).grid(row=row, column=2)
            row += 1
            ttk.Label(self.step3, text="Wi-Fi 2,4 GHz (nome):").grid(row=row, column=0, sticky="w", pady=(6, 0))
            ttk.Entry(self.step3, textvariable=self.ssid_var).grid(row=row, column=1, sticky="ew", padx=6, pady=(6, 0))
            row += 1
            ttk.Label(self.step3, text="Senha do Wi-Fi:").grid(row=row, column=0, sticky="w", pady=(6, 0))
            ttk.Entry(self.step3, textvariable=self.password_var, show="•").grid(
                row=row, column=1, sticky="ew", padx=6, pady=(6, 0))
            row += 1

        ttk.Label(self.step3, text="Relés conectados e conferidos:").grid(row=row, column=0, sticky="w", pady=(8, 0))
        relay_frame = ttk.Frame(self.step3)
        relay_frame.grid(row=row, column=1, sticky="w", padx=6, pady=(8, 0))
        for index in range(4):
            check = ttk.Checkbutton(relay_frame, text=f"Canal {index + 1}", variable=self.relay_vars[index])
            check.pack(side="left", padx=(0, 8))
            if index >= channels:
                check.configure(state="disabled")
                self.relay_vars[index].set(False)
            self.relay_checks.append(check)
        row += 1
        ttk.Label(self.step3, text="Reeds conectados:").grid(row=row, column=0, sticky="w", pady=(6, 0))
        reed_frame = ttk.Frame(self.step3)
        reed_frame.grid(row=row, column=1, sticky="w", padx=6, pady=(6, 0))
        for index in range(4):
            check = ttk.Checkbutton(reed_frame, text=f"Canal {index + 1}", variable=self.reed_vars[index])
            check.pack(side="left", padx=(0, 8))
            if index >= channels:
                check.configure(state="disabled")
                self.reed_vars[index].set(False)
            self.reed_checks.append(check)
        row += 1

        self.pump_check = ttk.Checkbutton(
            self.step3, text="Entrada isolada da bomba conectada", variable=self.pump_var)
        self.pump_check.grid(row=row, column=1, sticky="w", padx=6, pady=(6, 0))
        if not has_pump:
            self.pump_check.configure(state="disabled")
            self.pump_var.set(False)
        row += 1
        label = "Parear escravo" if is_slave else "Enviar configuração para a central"
        self._button(self.step3, label, self.configure_or_pair).grid(
            row=row, column=1, sticky="w", padx=6, pady=(8, 0))
        self._apply_busy()

    # ------------------------------------------------------------ helpers

    def _refresh_profile_labels(self):
        versions = {e["profile"]: e["version"] for e in self.catalog}
        labels = []
        for profile, (label, _ch, _pump) in core.PROFILES.items():
            version = versions.get(profile)
            labels.append(f"{profile} — {label}" + (f" (v{version})" if version else ""))
        self.profile_box.configure(values=labels)
        current = self.profile_var.get()
        for label in labels:
            if label.startswith(current + " "):
                self.profile_box.set(label)
                break

    def _selected_profile(self) -> str:
        return self.profile_box.get().split(" — ")[0].strip() or self.profile_var.get()

    def _profile_changed(self):
        self.profile_var.set(self._selected_profile())
        self.package = None
        self._build_step3()

    def _selected_port(self, var: tk.StringVar, ports) -> str:
        label = var.get()
        for port in ports:
            if port.label == label:
                return port.device
        return label.split(" — ")[0].strip()

    def log(self, message):
        self.events.put(("log", core.scrub(message)))

    def _set_status(self, message):
        self.events.put(("status", message))

    def _apply_busy(self):
        state = "disabled" if self.busy else "normal"
        for button in self._buttons:
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _run_async(self, title, work, done_message):
        if self.busy:
            return
        self.busy = True
        self._apply_busy()
        self._set_status(title + "…")
        self.log(title + "…")

        def target():
            try:
                result = work()
            except core.InstallerError as exc:
                self.events.put(("error", str(exc)))
            except Exception as exc:  # nunca mostrar segredo de exceção crua
                self.events.put(("error", f"Falha inesperada ({type(exc).__name__}). "
                                          "Confira porta/cabo e tente de novo; detalhes no log."))
                self.log(f"Erro inesperado: {type(exc).__name__}: {exc}")
            else:
                self.events.put(("done", (done_message, result)))

        threading.Thread(target=target, daemon=True).start()

    def _drain_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self.log_text.configure(state="normal")
                    self.log_text.insert("end", str(payload) + "\n")
                    self.log_text.see("end")
                    self.log_text.configure(state="disabled")
                elif kind == "status":
                    self.status_var.set(str(payload))
                elif kind == "catalog":
                    self.catalog = payload
                    self._refresh_profile_labels()
                    self.log("Catálogo de firmwares carregado.")
                elif kind == "catalog_error":
                    self.log(str(payload))
                elif kind == "error":
                    self.busy = False
                    self._apply_busy()
                    self.status_var.set("Não concluído — veja a mensagem e o log.")
                    self.log("ERRO: " + str(payload))
                    messagebox.showerror("Instalador Nexus", str(payload))
                elif kind == "done":
                    message, _result = payload
                    self.busy = False
                    self._apply_busy()
                    self.status_var.set(message)
                    self.log(message)
        except queue.Empty:
            pass
        self.after(100, self._drain_events)

    def _load_catalog_async(self):
        def target():
            try:
                entries = core.fetch_catalog()
            except core.InstallerError as exc:
                self.events.put(("catalog_error", str(exc)))
            else:
                self.events.put(("catalog", entries))

        threading.Thread(target=target, daemon=True).start()

    def _sync_hub_ports(self):
        if hasattr(self, "hub_box"):
            self.hub_box.configure(values=[p.label for p in self.ports])

    # ------------------------------------------------------------ ações

    def refresh_ports(self):
        try:
            self.ports = core.list_serial_ports()
        except core.InstallerError as exc:
            messagebox.showerror("Instalador Nexus", str(exc))
            return
        labels = [p.label for p in self.ports]
        self.port_box.configure(values=labels)
        if labels and self.port_var.get() not in labels:
            self.port_box.set(labels[0])
        self._sync_hub_ports()
        if not labels:
            self.log("Nenhuma porta serial encontrada. Conecte a placa por USB e atualize.")
        else:
            self.log(f"Portas seriais: {', '.join(p.device for p in self.ports)}")

    def _require_port(self) -> str:
        port = self._selected_port(self.port_var, self.ports)
        if not port:
            raise core.InstallerError("Selecione a porta serial da placa na Etapa 1.")
        return port

    def identify(self):
        try:
            port = self._require_port()
        except core.InstallerError as exc:
            messagebox.showerror("Instalador Nexus", str(exc))
            return
        profile = self._selected_profile()

        def work():
            info = core.identify_board(port, log=self.log)
            if info["profile"] != profile:
                self.log(f"Aviso: a placa é {info['profile']}, diferente do perfil selecionado ({profile}).")
            return info

        self._run_async(f"Identificando placa em {port}", work, "Placa identificada.")

    def _choose_zip(self):
        path = filedialog.askopenfilename(title="Pacote de firmware (ZIP)",
                                          filetypes=[("ZIP", "*.zip"), ("Todos", "*.*")])
        if path:
            self.zip_var.set(path)

    def _choose_provision(self):
        path = filedialog.askopenfilename(title="provision.json do Master",
                                          filetypes=[("JSON", "*.json"), ("Todos", "*.*")])
        if path:
            self.provision_var.set(path)

    def flash(self):
        if not self.loads_var.get():
            messagebox.showwarning(
                "Instalador Nexus",
                "Confirme que as cargas estão desconectadas antes de gravar.")
            return
        try:
            port = self._require_port()
        except core.InstallerError as exc:
            messagebox.showerror("Instalador Nexus", str(exc))
            return
        profile = self._selected_profile()
        zip_path = self.zip_var.get().strip()
        if not messagebox.askyesno(
                "Gravar firmware",
                f"Gravar {profile} na placa da porta {port}?\n\n"
                "A NVS (Wi-Fi, chaves e máscaras) é preservada. "
                "Chip e tamanho da flash são conferidos antes; se não corresponderem, nada é gravado."):
            return

        def work():
            entry = None
            if self.catalog:
                try:
                    entry = core.catalog_entry(self.catalog, profile)
                except core.InstallerError:
                    entry = None
            if zip_path:
                package = core.load_local_package(zip_path, expected_profile=profile, entry=entry)
                self.log(f"ZIP local conferido: {package.profile} {package.version}.")
            else:
                if entry is None:
                    entries = core.fetch_catalog()
                    entry = core.catalog_entry(entries, profile)
                package = core.download_package(entry, log=self.log)
            core.flash_firmware(port, package, log=self.log)
            self.package = package
            return package

        self._run_async(f"Gravando firmware {profile}", work,
                        "Firmware gravado. Siga para a Etapa 3.")

    def _channels(self, variables):
        return [i + 1 for i, var in enumerate(variables) if var.get()]

    def configure_or_pair(self):
        profile = self._selected_profile()
        try:
            port = self._require_port()
        except core.InstallerError as exc:
            messagebox.showerror("Instalador Nexus", str(exc))
            return
        relays = self._channels(self.relay_vars)
        reeds = self._channels(self.reed_vars)
        pump = self.pump_var.get()

        if profile in core.SLAVE_PROFILES:
            hub_port = self._selected_port(self.hub_port_var, self.ports)
            if not hub_port:
                messagebox.showerror("Instalador Nexus",
                                     "Selecione a porta da central hub na Etapa 3.")
                return

            def work():
                result = core.pair_slave(
                    hub_port, port, relays, reeds, pump,
                    expected_slave_profile=profile, log=self.log)
                self.log(f"Cadastre no Master o escravo {result['slaveMac']} "
                         f"({result['slaveProfile']}) e os canais usados.")
                return result

            self._run_async("Pareando escravo", work,
                            "Escravo pareado. Cadastre o MAC no Master e valide fisicamente.")
        else:
            provision_path = self.provision_var.get().strip()
            if not provision_path:
                messagebox.showerror("Instalador Nexus",
                                     "Selecione o provision.json gerado no Master.")
                return
            ssid, password = self.ssid_var.get(), self.password_var.get()

            def work():
                provision = core.load_provision(provision_path, expected_profile=profile)
                return core.configure_central(
                    port, provision, ssid, password, relays, reeds, pump,
                    expected_profile=profile, log=self.log)

            self._run_async("Configurando a central", work,
                            "Central configurada. Confira a sincronização e a saúde no painel.")

    def monitor(self):
        try:
            port = self._require_port()
        except core.InstallerError as exc:
            messagebox.showerror("Instalador Nexus", str(exc))
            return

        def work():
            lines = core.monitor_board(port, seconds=10, log=self.log)
            if not lines:
                self.log("Nenhuma linha relevante no monitor serial. Confira alimentação, "
                         "Wi-Fi e se a central já foi configurada.")
            return lines

        self._run_async(f"Monitor serial em {port}", work, "Monitor serial concluído.")

    def save_log(self):
        path = filedialog.asksaveasfilename(
            title="Salvar log da operação", defaultextension=".log",
            initialfile="nexus-instalador.log",
            filetypes=[("Log", "*.log"), ("Texto", "*.txt")])
        if not path:
            return
        content = core.scrub(self.log_text.get("1.0", "end"))
        try:
            Path(path).write_text(content, encoding="utf-8")
        except OSError:
            messagebox.showerror("Instalador Nexus", "Não foi possível salvar o log nesse caminho.")
            return
        self.status_var.set(f"Log salvo em {path} (sem segredos).")


def main():
    app = InstallerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
