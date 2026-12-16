from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, simpledialog
import ttkbootstrap as ttk


PROTECTED_DEVICES = {"/dev/sda"}
PROTECTED_MOUNTS = {"/", "/home", "/boot", "/boot/efi", "[SWAP]"}


def run_cmd(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"Missing required command: {args[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out after {timeout}s: {' '.join(args)}"


class AcrDiskFixApp:
    def __init__(self, root: ttk.Window) -> None:
        self.root = root
        self.root.title("AcrDiskFix — Full Linux Disk Suite")
        self.root.geometry("1120x700")
        self.devices: dict[str, dict] = {}
        self.selected_dev: str | None = None
        self.busy = False

        self._build_ui()
        self.refresh_devices()

    def _build_ui(self) -> None:
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill=tk.X)

        ttk.Label(
            top, text="AcrDiskFix", font=("Sans", 16, "bold"), bootstyle="info"
        ).pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(
            top, textvariable=self.status_var, font=("Sans", 10), bootstyle="secondary"
        ).pack(side=tk.LEFT, padx=(16, 0))

        ttk.Button(
            top, text="Export Report", command=self.export_log, bootstyle="secondary"
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            top, text="Clear Log", command=self.clear_log, bootstyle="secondary"
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            top, text="Refresh Devices", command=self.refresh_devices, bootstyle="info"
        ).pack(side=tk.RIGHT)

        body = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        body.pack(fill=tk.BOTH, expand=True)

        left = ttk.Labelframe(body, text="Block Devices", padding=8)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))

        self.listbox = tk.Listbox(left, width=32, height=24, font=("Monospace", 10))
        self.listbox.pack(fill=tk.BOTH, expand=True)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        right = ttk.Frame(body)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.info_var = tk.StringVar(value="Select a device or partition on the left.")
        info_box = ttk.Labelframe(right, text="Target Details", padding=8)
        info_box.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(info_box, textvariable=self.info_var, justify=tk.LEFT).pack(anchor=tk.W)

        tabs = ttk.Notebook(right)
        tabs.pack(fill=tk.X, pady=(0, 8))

        diag_tab = ttk.Frame(tabs, padding=8)
        mount_tab = ttk.Frame(tabs, padding=8)
        format_tab = ttk.Frame(tabs, padding=8)
        tabs.add(diag_tab, text="1. Diagnostics & Health")
        tabs.add(mount_tab, text="2. Mount & Repair")
        tabs.add(format_tab, text="3. Partition & Format")

        # Diagnostics tab
        ttk.Button(
            diag_tab, text="SMART Full Info", command=self.smart_full, bootstyle="info"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            diag_tab, text="Start SMART Short Test", command=self.smart_short_test, bootstyle="secondary"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            diag_tab, text="SMART Test Log", command=self.smart_test_log, bootstyle="secondary"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            diag_tab, text="Kernel Link & I/O Errors", command=self.check_dmesg, bootstyle="secondary"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            diag_tab, text="Read-Only Badblocks Scan", command=self.scan_badblocks, bootstyle="warning"
        ).pack(side=tk.LEFT)

        # Mount & Repair tab
        ttk.Button(
            mount_tab, text="Mount as Current User", command=self.mount_user, bootstyle="success"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            mount_tab, text="Unmount Partition", command=self.unmount_dev, bootstyle="secondary"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            mount_tab, text="Auto Repair Filesystem (fsck)", command=self.repair_fs, bootstyle="warning"
        ).pack(side=tk.LEFT)

        # Partition & Format tab
        ttk.Label(format_tab, text="Table:").pack(side=tk.LEFT, padx=(0, 4))
        self.table_combo = ttk.Combobox(
            format_tab, values=["msdos", "gpt"], width=7, state="readonly"
        )
        self.table_combo.set("msdos")
        self.table_combo.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            format_tab,
            text="Rebuild Disk Partition",
            command=self.rebuild_partition,
            bootstyle="warning",
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(format_tab, text="FS:").pack(side=tk.LEFT, padx=(0, 4))
        self.fs_combo = ttk.Combobox(
            format_tab, values=["exfat", "ext4", "vfat"], width=7, state="readonly"
        )
        self.fs_combo.set("exfat")
        self.fs_combo.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Label(format_tab, text="Label:").pack(side=tk.LEFT, padx=(0, 4))
        self.label_entry = ttk.Entry(format_tab, width=12)
        self.label_entry.insert(0, "FreshDrive")
        self.label_entry.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            format_tab,
            text="Wipe & Format Partition",
            command=self.format_partition,
            bootstyle="danger",
        ).pack(side=tk.LEFT)

        log_box = ttk.Labelframe(right, text="Live Diagnostic Console", padding=8)
        log_box.pack(fill=tk.BOTH, expand=True)

        self.log = scrolledtext.ScrolledText(
            log_box, height=18, font=("Monospace", 9), state=tk.DISABLED
        )
        self.log.pack(fill=tk.BOTH, expand=True)

    def _log_msg(self, title: str, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.configure(state=tk.NORMAL)
        self.log.insert(
            tk.END, f"[{stamp}] === {title} ===\n{text.strip() or '(no output)'}\n\n"
        )
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def clear_log(self) -> None:
        self.log.configure(state=tk.NORMAL)
        self.log.delete("1.0", tk.END)
        self.log.configure(state=tk.DISABLED)

    def export_log(self) -> None:
        default_name = f"acrdiskfix_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            initialfile=default_name,
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not path:
            return
        content = self.log.get("1.0", tk.END)
        Path(path).write_text(content, encoding="utf-8")
        self._log_msg("Report Saved", f"Saved diagnostic report to {path}")

    def _run_bg(self, label: str, fn, refresh_after: bool = False) -> None:
        if self.busy:
            messagebox.showinfo("Busy", "Another disk operation is already running.")
            return
        self.busy = True
        self.status_var.set(f"Running: {label}...")

        def worker() -> None:
            try:
                title, output = fn()
            finally:
                self.root.after(0, lambda: self._finish_bg(title, output, refresh_after))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_bg(self, title: str, output: str, refresh_after: bool) -> None:
        self.busy = False
        self.status_var.set("Ready")
        self._log_msg(title, output)
        if refresh_after:
            self.refresh_devices()

    def refresh_devices(self) -> None:
        code, out, err = run_cmd(
            ["lsblk", "-J", "-o", "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MODEL,MOUNTPOINTS"]
        )
        self.listbox.delete(0, tk.END)
        self.devices.clear()

        if code != 0:
            self._log_msg("lsblk error", err or out)
            return

        data = json.loads(out)
        for dev in data.get("blockdevices", []):
            path = dev["path"]
            self.devices[path] = dev
            model = (dev.get("model") or "").strip()
            line = f"{path} ({dev.get('size', '?')}) {model}".strip()
            self.listbox.insert(tk.END, line)

            for child in dev.get("children", []):
                cpath = child["path"]
                self.devices[cpath] = child
                fstype = child.get("fstype") or "raw"
                lbl = child.get("label") or ""
                cline = f"  └─ {cpath} ({child.get('size', '?')}) [{fstype}] {lbl}".strip()
                self.listbox.insert(tk.END, cline)

        if self.listbox.size() > 0:
            self.listbox.select_set(0)
            self._on_select(None)

    def _on_select(self, _event: object) -> None:
        sel = self.listbox.curselection()
        if not sel:
            return
        line = self.listbox.get(sel[0]).strip().lstrip("└─ ").strip()
        dev_path = line.split()[0]
        self.selected_dev = dev_path
        item = self.devices.get(dev_path, {})
        mounts = [m for m in (item.get("mountpoints") or []) if m]
        status = "PROTECTED" if self._is_protected(dev_path) else "UNLOCKED"
        self.info_var.set(
            f"Target: {dev_path} ({item.get('type', '?')})   |   "
            f"Size: {item.get('size', '?')}   |   FS: {item.get('fstype') or 'none'}   |   "
            f"Status: {status}\nMounts: {', '.join(mounts) or 'not mounted'}"
        )

    def _base_disk(self, target: str) -> str:
        if "nvme" in target:
            return target.split("p")[0]
        return target.rstrip("0123456789")

    def _is_protected(self, target: str) -> bool:
        item = self.devices.get(target, {})
        mounts = {m for m in (item.get("mountpoints") or []) if m}
        base = self._base_disk(target)
        if base in PROTECTED_DEVICES or target in PROTECTED_DEVICES:
            return True
        if mounts & PROTECTED_MOUNTS:
            return True
        for path, dev in self.devices.items():
            if self._base_disk(path) == base:
                child_mounts = {m for m in (dev.get("mountpoints") or []) if m}
                if child_mounts & PROTECTED_MOUNTS:
                    return True
        return False

    def _confirm_destructive(self, target: str, action_desc: str) -> bool:
        if self._is_protected(target):
            messagebox.showerror("Blocked", f"{target} belongs to a protected system disk.")
            return False
        typed = simpledialog.askstring(
            "Type Device Path to Confirm",
            f"You are about to {action_desc} on {target}.\n"
            f"All data on {target} will be permanently lost.\n\n"
            f"Type {target} exactly to continue:",
        )
        return typed == target

    def smart_full(self) -> None:
        if not self.selected_dev:
            return
        disk = self._base_disk(self.selected_dev)

        def task() -> tuple[str, str]:
            code, out, err = run_cmd(["pkexec", "smartctl", "-a", disk], timeout=30)
            return f"SMART Full Report ({disk})", out if code in (0, 4) else (err or out)

        self._run_bg(f"SMART info on {disk}", task)

    def smart_short_test(self) -> None:
        if not self.selected_dev:
            return
        disk = self._base_disk(self.selected_dev)

        def task() -> tuple[str, str]:
            code, out, err = run_cmd(["pkexec", "smartctl", "-t", "short", disk], timeout=30)
            return f"SMART Short Test ({disk})", out if code == 0 else (err or out)

        self._run_bg(f"SMART short test on {disk}", task)

    def smart_test_log(self) -> None:
        if not self.selected_dev:
            return
        disk = self._base_disk(self.selected_dev)

        def task() -> tuple[str, str]:
            code, out, err = run_cmd(["pkexec", "smartctl", "-l", "selftest", disk], timeout=30)
            return f"SMART Self-Test Log ({disk})", out if code == 0 else (err or out)

        self._run_bg(f"SMART test log on {disk}", task)

    def check_dmesg(self) -> None:
        def task() -> tuple[str, str]:
            code, out, err = run_cmd(["pkexec", "dmesg", "-T"], timeout=20)
            if code != 0:
                return "dmesg Error", err or out
            keys = ("sd", "ata", "usb", "exfat", "nvme", "i/o", "superblock", "reset")
            lines = [ln for ln in out.splitlines() if any(k in ln.lower() for k in keys)]
            return "Kernel Storage & Error Log", "\n".join(lines[-45:]) or "No matching events."

        self._run_bg("Kernel dmesg scan", task)

    def scan_badblocks(self) -> None:
        if not self.selected_dev:
            return
        target = self.selected_dev
        if not messagebox.askyesno(
            "Badblocks Read Scan",
            f"Run a non-destructive read-only bad sector scan on {target}?\n"
            "This can take several minutes on a large drive.",
        ):
            return

        def task() -> tuple[str, str]:
            code, out, err = run_cmd(
                ["pkexec", "badblocks", "-s", "-v", target], timeout=1800
            )
            combined = "\n".join(part for part in (out, err) if part)
            return f"Badblocks Read Scan ({target})", combined or f"Exit code: {code}"

        self._run_bg(f"Badblocks scan on {target}", task)

    def mount_user(self) -> None:
        target = self.selected_dev
        if not target or self.devices.get(target, {}).get("type") != "part":
            messagebox.showwarning("Select Partition", "Select a partition (such as /dev/sdb1) to mount.")
            return
        if self._is_protected(target):
            messagebox.showwarning("Blocked", "System partition is already managed by the OS.")
            return

        name = Path(target).name
        mount_dir = f"/mnt/acrdiskfix_{name}"
        fstype = (self.devices.get(target, {}).get("fstype") or "").lower()
        uid = os.getuid()
        gid = os.getgid()

        def task() -> tuple[str, str]:
            c1, o1, e1 = run_cmd(["pkexec", "mkdir", "-p", mount_dir], timeout=15)
            if c1 != 0:
                return f"Mount Failed ({target})", e1 or o1
            cmd = ["pkexec", "mount"]
            if fstype in ("exfat", "vfat", "ntfs"):
                cmd += ["-o", f"uid={uid},gid={gid}"]
            cmd += [target, mount_dir]
            c2, o2, e2 = run_cmd(cmd, timeout=20)
            if c2 != 0:
                return f"Mount Failed ({target})", e2 or o2
            return f"Mounted {target}", f"Mounted {target} at {mount_dir} with user write access."

        self._run_bg(f"Mount {target}", task, refresh_after=True)

    def unmount_dev(self) -> None:
        target = self.selected_dev
        if not target or self._is_protected(target):
            messagebox.showwarning("Blocked", "Cannot unmount a protected system device.")
            return

        def task() -> tuple[str, str]:
            code, out, err = run_cmd(["pkexec", "umount", target], timeout=20)
            if code != 0:
                return f"Unmount Failed ({target})", err or out
            return f"Unmounted {target}", f"{target} unmounted cleanly."

        self._run_bg(f"Unmount {target}", task, refresh_after=True)

    def repair_fs(self) -> None:
        target = self.selected_dev
        if not target or self.devices.get(target, {}).get("type") != "part":
            messagebox.showwarning("Select Partition", "Select a partition to repair.")
            return
        if self._is_protected(target):
            messagebox.showwarning("Blocked", "Cannot repair a protected system partition.")
            return

        fstype = (self.devices.get(target, {}).get("fstype") or "").lower()
        tool_map = {
            "exfat": ["pkexec", "fsck.exfat", "-a", target],
            "ext4": ["pkexec", "fsck.ext4", "-p", target],
            "ext3": ["pkexec", "fsck.ext3", "-p", target],
            "vfat": ["pkexec", "fsck.vfat", "-a", target],
        }
        cmd = tool_map.get(fstype, ["pkexec", "fsck", "-a", target])

        def task() -> tuple[str, str]:
            code, out, err = run_cmd(cmd, timeout=120)
            combined = "\n".join(part for part in (out, err) if part)
            return f"Filesystem Check ({target})", combined or f"Exit code: {code}"

        self._run_bg(f"Filesystem check on {target}", task, refresh_after=True)

    def rebuild_partition(self) -> None:
        target = self.selected_dev
        if not target or self.devices.get(target, {}).get("type") != "disk":
            messagebox.showwarning("Select Whole Disk", "Select a whole disk (such as /dev/sdb) to rebuild its partition table.")
            return
        table = self.table_combo.get()
        if not self._confirm_destructive(target, f"rebuild the {table} partition table"):
            return

        def task() -> tuple[str, str]:
            c1, o1, e1 = run_cmd(["pkexec", "wipefs", "-a", target], timeout=30)
            if c1 != 0:
                return f"Wipe Failed ({target})", e1 or o1
            c2, o2, e2 = run_cmd(
                ["pkexec", "parted", "-s", target, "mklabel", table, "mkpart", "primary", "1MiB", "100%"],
                timeout=30,
            )
            if c2 != 0:
                return f"Partition Failed ({target})", e2 or o2
            return f"Partition Rebuilt ({target})", f"Created {table} partition table and primary partition on {target}."

        self._run_bg(f"Rebuild partition table on {target}", task, refresh_after=True)

    def format_partition(self) -> None:
        target = self.selected_dev
        if not target or self.devices.get(target, {}).get("type") != "part":
            messagebox.showwarning("Select Partition", "Select a partition (such as /dev/sdb1) to format.")
            return

        fs = self.fs_combo.get()
        label = self.label_entry.get().strip()
        if fs in ("exfat", "vfat") and len(label.encode("utf-8")) > 11:
            messagebox.showerror("Invalid Label", f"{fs.upper()} volume labels must be 11 characters or fewer.")
            return

        if not self._confirm_destructive(target, f"wipe and format as {fs}"):
            return

        def task() -> tuple[str, str]:
            c1, o1, e1 = run_cmd(["pkexec", "wipefs", "-a", target], timeout=30)
            if c1 != 0:
                return f"Wipe Failed ({target})", e1 or o1

            if fs == "exfat":
                cmd = ["pkexec", "mkfs.exfat"] + (["-n", label] if label else []) + [target]
            elif fs == "ext4":
                cmd = ["pkexec", "mkfs.ext4", "-F"] + (["-L", label] if label else []) + [target]
            else:
                cmd = ["pkexec", "mkfs.vfat", "-F", "32"] + (["-n", label] if label else []) + [target]

            c2, o2, e2 = run_cmd(cmd, timeout=120)
            combined = "\n".join(part for part in (o2, e2) if part)
            return f"Format {target} ({fs})", combined or f"Formatted {target} as {fs}."

        self._run_bg(f"Format {target} as {fs}", task, refresh_after=True)


def main() -> None:
    app = ttk.Window(themename="darkly")
    AcrDiskFixApp(app)
    app.mainloop()


if __name__ == "__main__":
    main()